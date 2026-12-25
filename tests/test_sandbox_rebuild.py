"""The rebuild command (scripts/sandbox-rebuild): order, the operator's steps, and going on after a failure."""

import contextlib
import io
import importlib.util
from importlib.machinery import SourceFileLoader
from pathlib import Path
import re
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from typed_terminal import run_in_thread, terminal  # noqa: E402

sys.dont_write_bytecode = True
loader = SourceFileLoader("sandbox_rebuild", str(ROOT / "scripts/sandbox-rebuild"))
REBUILD = importlib.util.module_from_spec(importlib.util.spec_from_loader("sandbox_rebuild", loader))
sys.modules["sandbox_rebuild"] = REBUILD  # dataclasses looks its module up
loader.exec_module(REBUILD)
NAMES = [step.name for step in REBUILD.steps()]


class RebuildTests(unittest.TestCase):
    def converged(self):
        """The converge writes the new token file."""
        return any("sandbox-host-converge" in command for command in self.ran)

    def run_main(self, *argv, terminal=False, answer=None, fail=None, new_token=True):
        self.ran, self.time = [], 0

        def runner(command, **_):
            self.ran.append(REBUILD.shown(command))
            return SimpleNamespace(returncode=1 if fail and fail in self.ran[-1] else 0)

        def sleep(seconds):
            self.time += seconds

        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = REBUILD.main(list(argv), runner=runner, terminal=terminal, worktree=False, sleep=sleep,
                                clock=lambda: self.time, ask=lambda text: answer or re.search("'(.+)'", text)[1],
                                exists=lambda path: new_token and self.converged())
        return code, out.getvalue()

    def test_without_a_terminal_it_stops_at_the_operators_steps(self):
        code, text = self.run_main()
        self.assertEqual(code, 3)
        self.assertFalse([c for c in self.ran if "apply" in c])
        self.assertIn("scripts/toolbox make sandbox-host-apply SANDBOX_HOST_REBUILD=1", text)
        self.assertIn("SANDBOX_REBUILD_FROM=firewall", text)
        code, text = self.run_main("--from", "firewall")
        self.assertEqual(code, 3)
        self.assertFalse([c for c in self.ran if "env-set" in c])
        self.assertIn("ENV_SET_ARGS='push SANDBOX_TOKEN_SECRET --force'", text)

    def test_every_make_runs_in_the_toolbox(self):
        """On the host make refuses these targets, and by then the old host is gone."""
        commands = [command for step in REBUILD.steps() for command in step.commands if "make" in command]
        self.assertGreater(len(commands), 10)
        for command in commands:
            self.assertEqual(command[:2], ["scripts/toolbox", "make"], REBUILD.shown(command))

    def test_the_operator_runs_it_to_the_end(self):
        code, _ = self.run_main(terminal=True)
        self.assertEqual(code, 0)
        self.assertEqual(self.ran, [REBUILD.shown(c) for s in REBUILD.steps() for c in s.commands])
        code, _ = self.run_main(terminal=True, answer="no")
        self.assertEqual(code, 1)
        self.assertFalse([c for c in self.ran if "apply" in c])

    def run_on_terminal(self, early, answer):
        """main with its own terminal detection and question, on a real pty; nothing runs for real."""
        self.ran = []

        def runner(command, **_):
            self.ran.append(REBUILD.shown(command))
            return SimpleNamespace(returncode=0)

        def rebuild():
            with contextlib.redirect_stderr(io.StringIO()):
                return REBUILD.main([], runner=runner, worktree=False, sleep=lambda _: None, clock=lambda: 0,
                                    exists=lambda path: self.converged())

        with terminal() as person:
            if early:
                person.type_early(early)
            thread, result = run_in_thread(rebuild)
            self.assertTrue(person.wait_for("Type 'apply' to run this step: "))
            person.type(answer)
            if answer == "apply\n":
                self.assertTrue(person.wait_for("Type 'token' to run this step: "))
                person.type("no\n")
            thread.join(10)
            self.assertFalse(thread.is_alive())
        return result["value"]

    def test_an_answer_typed_before_the_question_starts_nothing(self):
        self.assertEqual(self.run_on_terminal("apply\n", "no\n"), 1)
        self.assertFalse([c for c in self.ran if "apply" in c])
        self.assertTrue([c for c in self.ran if "sandbox-host-plan" in c])

    def test_an_answer_typed_after_the_question_starts_the_step(self):
        self.assertEqual(self.run_on_terminal(None, "apply\n"), 1)  # then "no" at the token step
        self.assertTrue([c for c in self.ran if "sandbox-host-apply" in c])
        self.assertFalse([c for c in self.ran if "env-set" in c])

    def test_a_piped_answer_starts_no_operators_step(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), \
                mock.patch.object(sys, "stdin", io.StringIO("apply\ntoken\n")):
            code = REBUILD.main([], runner=lambda *a, **k: SimpleNamespace(returncode=0), worktree=False)
        self.assertEqual(code, 3)
        self.assertIn("This step is the operator's:", out.getvalue())
        # Told it has a terminal, the question still needs a real one.
        self.ran = []
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), \
                mock.patch.object(sys, "stdin", io.StringIO("apply\ntoken\n")):
            code = REBUILD.main([], runner=lambda command, **_: self.ran.append(REBUILD.shown(command))
                                or SimpleNamespace(returncode=0), worktree=False, terminal=True)
        self.assertEqual(code, 1)
        self.assertFalse([c for c in self.ran if "sandbox-host-apply" in c])

    def test_a_host_that_kept_the_stored_token_needs_no_token_step(self):
        # The converge wrote no token file: without a terminal it goes on to the end.
        code, text = self.run_main("--from", "firewall", new_token=False)
        self.assertEqual(code, 0, text)
        self.assertIn("skipped: no secrets/runtime/proxmox-tokens/sandbox-agent.json", text)
        self.assertFalse([c for c in self.ran if "env-set" in c])
        self.assertTrue([c for c in self.ran if "--boundary" in c])

    def test_an_old_token_file_stops_it_before_the_converge(self):
        self.ran = []
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = REBUILD.main(["--from", "host-key"], runner=lambda c, **_: self.ran.append(REBUILD.shown(c))
                                or SimpleNamespace(returncode=0), terminal=True, worktree=False,
                                ask=lambda text: "token", exists=lambda path: True)
        self.assertEqual(code, 1)
        self.assertFalse([c for c in self.ran if "sandbox-host-converge" in c or "env-set" in c])
        self.assertIn("is left from an earlier run", out.getvalue())
        self.assertIn("SANDBOX_REBUILD_FROM=converge", out.getvalue())

    def test_the_firewall_is_checked_before_any_login_and_any_guest(self):
        order = [NAMES.index(n) for n in ("apply", "firewall", "host-key", "converge", "boundary", "templates", "guest")]
        self.assertEqual(order, sorted(order))

    def test_the_new_hosts_api_is_asked_only_with_the_new_token(self):
        # These ask the new host's API, so the token has to be stored before.
        asks = ("--boundary", "template-refresh", "sandbox-up", "sandbox-exec", "sandbox-down")
        found = set()
        for step in REBUILD.steps()[NAMES.index("apply"):]:
            for command in step.commands:
                for name in asks:
                    if name in REBUILD.shown(command):
                        found.add(name)
                        self.assertGreater(NAMES.index(step.name), NAMES.index("token"), command)
        self.assertEqual(found, set(asks))
        # Nor does the toolbox pass an old one on from the caller's shell.
        forwarded = re.search(r"(?m)^FORWARD_VARS=\((.*)\)$", (ROOT / "scripts/toolbox").read_text()).group(1).split()
        self.assertNotIn("SANDBOX_TOKEN_SECRET", forwarded)

    def test_after_the_token_it_goes_on_with_the_boundary(self):
        code, text = self.run_main("--from", "firewall")
        self.assertEqual(code, 3)
        self.assertFalse([c for c in self.ran if "--boundary" in c])
        self.assertIn("SANDBOX_REBUILD_FROM=boundary", text)

    def test_a_failure_stops_it_and_says_how_to_go_on(self):
        code, text = self.run_main("--from", "host-key", fail="host-key")
        self.assertEqual(code, 1)
        self.assertGreater(len(self.ran), 10)  # the new VM is still booting
        self.assertEqual(set(self.ran), {self.ran[0]})
        self.assertIn("SANDBOX_REBUILD_FROM=host-key", text)

    def test_every_make_target_exists(self):
        makefile = (ROOT / "Makefile").read_text()
        for step in REBUILD.steps():
            for command in step.commands:
                if "make" in command:
                    target = command[command.index("make") + 1]
                    self.assertRegex(makefile, rf"(?m)^[^\t#\n]*\b{target}\b[^=\n]*:")


if __name__ == "__main__":
    unittest.main()
