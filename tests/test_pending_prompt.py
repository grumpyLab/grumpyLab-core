"""The managed hook that publishes the permission prompt a session waits on
(scripts/pending-prompt, grumpyLab-core#184)."""

import importlib.util
from importlib.machinery import SourceFileLoader
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/pending-prompt"
_loader = SourceFileLoader("pending_prompt", str(SCRIPT))
HOOK = importlib.util.module_from_spec(importlib.util.spec_from_loader("pending_prompt", _loader))
_loader.exec_module(HOOK)

SESSION = "0e7c1a2b-3c4d-4e5f-8a9b-0c1d2e3f4a5b"


def event(name, **fields):
    return {"hook_event_name": name, "session_id": SESSION, "cwd": "/home/agent/src/osprey", **fields}


def bash(command):
    return {"tool_name": "Bash", "tool_input": {"command": command, "description": "x"}}


class WhatTests(unittest.TestCase):
    def test_the_program_and_its_subcommand_are_shown(self):
        cases = {
            "make certificates-put": "make certificates-put",
            "git push origin agent-a/x": "git push origin",
            "gh pr create --draft --title x": "gh pr create",
            "scripts/toolbox make check": "scripts/toolbox make check",
            "sudo systemctl restart ssh": "sudo systemctl restart ssh",
            "FOO=bar make x": "make x",
            "env A=1 B=2 make sandbox-up": "env make sandbox-up",
            "ls -la /home": "ls",
            "git -C /a/b push": "git",
            "/home/agent/.local/bin/claude --version": "/home/agent/.local/bin/claude",
            "cat > f <<'EOF'\nline\nEOF": "cat",
            "a\nb\r\x1b[2J\tc": "",  # a control character: nothing is shown
            "'quoted' x": "",
            "-x": "",
        }
        for command, expected in cases.items():
            with self.subTest(command=command):
                self.assertEqual(HOOK.what("Bash", {"command": command}), expected)

    def test_no_argument_reaches_the_file(self):
        """The review's leak cases (core#191): none of them may show the secret."""
        secret = "zebrafish"  # lowercase letters only: no pattern could tell it is one
        made = "".join  # pieces, so that the repository's secret scan sees nothing secret-shaped
        cases = [
            f"mysql -p{secret} db", f"mysql -p {secret} db", f"sshpass -p {secret} ssh host",
            f"docker login -p {secret} registry", made(["curl -", "u adm", "in:", secret, " https://x.example.net"]),
            made(['curl -H "X-Auth-Token:', secret, '" https://x.example.net']),
            made(["openssl rsa -passin pass:", secret, " -in k"]), f"openssl enc -k {secret} -in f",
            f"gh secret set NAME --body {secret}", f"htpasswd -b file user {secret}", f"vault login {secret}",
            f"bw unlock {secret}", f"echo {secret} | sudo -S true", f"curl https://x.example.net/?name={secret}",
            f"printf {secret} > credentials",
            made(['git -c http.extraheader="AUTHORIZATION: basic ', secret, '" clone https://x.example.net/r']),
            f"scripts/toolbox echo {secret}", f"sudo -u {secret} true", f"FOO={secret} make x",
            f"make x PASSWORD={secret}", f"gh secret set {secret}", f"podman secret create name {secret}",
            f"git config user.password {secret}", f"{secret}=1 make x", f"export TOKEN={secret}",
            made(["git clone https://user:", secret, "@github.com/x/y"]),
            # the re-review (core#191): a quoted or escaped value is one word, not the program
            f'PASSWORD="correct {secret} battery" make deploy', f"TOKEN='abc {secret} zz9' git push",
            f"PASS=hunter\\ {secret} make", f"PASS=\"a {secret}",
            f"A=$(x {secret} y) make", f"A=`x {secret} y` make", f"A=${{B:-x {secret} y}} make",
            f"env A='x {secret} y' make",
            # the final check (core#191): a space the shell doesn't split at
            f"PASSWORD=correct {secret} make", f"PASSWORD=correct​{secret} make",
            f"PASSWORD=correct {secret} make", f"PASSWORD=correct\r{secret} make",
        ]
        for command in cases:
            with self.subTest(command=command):
                self.assertNotIn(secret, HOOK.what("Bash", {"command": command}))

    def test_an_assignment_that_may_run_on_shows_nothing(self):
        for command in ('PASSWORD="a b c" make deploy', "TOKEN='a b' git push", "PASS=a\\ b make",
                        "A=$(x y) make", 'A="b" make'):
            with self.subTest(command=command):
                self.assertEqual(HOOK.what("Bash", {"command": command}), "")
        self.assertEqual(HOOK.what("Bash", {"command": "A=b/c:d,e@f%g+h-i=j make x"}), "make x")

    def test_only_the_shells_own_spaces_split_words(self):
        self.assertEqual(HOOK.what("Bash", {"command": " make\tcheck-fast\n"}), "make check-fast")
        for odd in (" ", "​", " ", "\r", "\x1b"):
            with self.subTest(odd=repr(odd)):
                self.assertEqual(HOOK.what("Bash", {"command": f"A=b{odd}c make x"}), "")
                self.assertEqual(HOOK.what("Bash", {"command": f"make{odd}x"}), "")

    def test_it_is_one_short_line(self):
        shown = HOOK.what("Bash", {"command": "make " + "a" * 300})
        self.assertEqual(shown, "make")
        self.assertLessEqual(len(HOOK.what("Bash", {"command": "x" * 300})), HOOK.MAX_SHOWN)

    def test_file_tools_show_the_path_never_the_content(self):
        self.assertEqual(HOOK.what("Write", {"file_path": "/home/agent/x.md", "content": "PRIVATE"}),
                         "/home/agent/x.md")
        self.assertEqual(HOOK.what("Edit", {"file_path": "/a", "old_string": "x", "new_string": "PRIVATE"}), "/a")

    def test_a_web_fetch_shows_only_the_scheme_and_host(self):
        self.assertEqual(HOOK.what("WebFetch", {"url": "https://u:p@docs.example.net/a/T0/B1?t=abc#x", "prompt": "q"}),
                         "https://docs.example.net")
        self.assertEqual(HOOK.what("WebFetch", {"url": "ftp://x"}), "")

    def test_other_tools_show_only_their_name(self):
        self.assertEqual(HOOK.what("mcp__x__send", {"body": "PRIVATE"}), "")
        self.assertEqual(HOOK.what("Bash", "not a dict"), "")
        self.assertEqual(HOOK.what("Bash", {"command": 7}), "")


class ChangeTests(unittest.TestCase):
    def test_a_prompt_is_added_and_taken_off_when_the_call_runs(self):
        prompts = {}
        self.assertTrue(HOOK.change(prompts, event("PermissionRequest", **bash("make template-test")), 1000.5))
        [entry] = prompts["sessions"][SESSION]
        self.assertEqual({k: entry[k] for k in ("tool", "what", "since", "subagent", "cwd")},
                         {"tool": "Bash", "what": "make template-test", "since": 1000, "subagent": False,
                          "cwd": "/home/agent/src/osprey"})
        # Another call that finishes does not take it off.
        self.assertFalse(HOOK.change(prompts, event("PostToolUse", **bash("ls")), 1001))
        self.assertTrue(HOOK.change(prompts, event("PostToolUse", **bash("make template-test")), 1002))
        self.assertEqual(prompts["sessions"], {})

    def test_a_failed_call_is_taken_off_too(self):
        prompts = {}
        HOOK.change(prompts, event("PermissionRequest", **bash("make x")), 1000)
        HOOK.change(prompts, event("PostToolUseFailure", **bash("make x")), 1001)
        self.assertEqual(prompts["sessions"], {})

    def waiting(self, *agents):
        """Prompts for the same command, one of each agent ("" is the main one)."""
        prompts = {}
        for agent in agents:
            HOOK.change(prompts, event("PermissionRequest", **bash("make x"), **({"agent_id": agent} if agent else {})), 1000)
        self.assertEqual(len(prompts["sessions"][SESSION]), len(agents))
        return prompts

    def left(self, prompts):
        return [entry["id"].split("-")[0] for entry in prompts["sessions"].get(SESSION, [])]

    def test_a_refused_call_is_taken_off(self):
        """The orders of events that the real program gave (grumpyLab-core#318)."""
        for how, name, fields in (
            ("automatically: the agent works on", "PostToolBatch", {"tool_calls": [bash("make x")]}),
            ("by a person, No or Esc", "Interrupt", {"source": "user", "reason": "permission_denied"}),
            ("the turn ends", "Stop", {}),
            ("a new message", "UserPromptSubmit", {}),
            ("the session ends", "SessionEnd", {}),
        ):
            with self.subTest(how=how):
                prompts = self.waiting("")
                self.assertTrue(HOOK.change(prompts, event(name, **fields), 1001))
                self.assertEqual(prompts["sessions"], {})

    def test_an_open_prompt_stays_while_another_agent_works(self):
        """A background subagent waits on its prompt; the main agent goes on and ends its turn."""
        subagent = HOOK.owner("sub1")
        running = {"background_tasks": [{"id": "sub1", "type": "subagent", "status": "running"}]}
        for name, fields in (("PostToolBatch", {}), ("PostToolUse", bash("make x")), ("Interrupt", {}), ("Stop", running),
                             ("Stop", {}), ("UserPromptSubmit", {})):
            with self.subTest(event=name, fields=fields):
                prompts = self.waiting("", "sub1")
                HOOK.change(prompts, event(name, **fields), 1001)
                self.assertEqual(self.left(prompts), [subagent])
        prompts = self.waiting("", "sub1", "sub2")
        HOOK.change(prompts, event("PostToolBatch", agent_id="sub1"), 1001)
        self.assertEqual(self.left(prompts), ["main", HOOK.owner("sub2")])

    def test_a_stopped_subagents_prompt_goes_when_nothing_runs_any_more(self):
        for name, fields in (("Stop", {"background_tasks": []}), ("SessionEnd", {})):
            with self.subTest(event=name):
                prompts = self.waiting("", "sub1")
                HOOK.change(prompts, event(name, **fields), 1001)
                self.assertEqual(prompts["sessions"], {})

    def test_the_agents_id_is_not_written(self):
        self.assertNotIn("sub1", json.dumps(self.waiting("sub1")))

    def test_sessions_are_kept_apart(self):
        prompts = {}
        HOOK.change(prompts, event("PermissionRequest", **bash("make x")), 1000)
        HOOK.change(prompts, dict(event("PermissionRequest", **bash("make y")), session_id="other"), 1000)
        HOOK.change(prompts, event("Stop"), 1001)
        self.assertEqual(list(prompts["sessions"]), ["other"])

    def test_old_and_too_many_entries_are_forgotten(self):
        prompts = {}
        HOOK.change(prompts, event("PermissionRequest", **bash("make old")), 1000)
        HOOK.change(prompts, dict(event("PermissionRequest", **bash("make new")), session_id="b"), 1000 + HOOK.FORGET_AFTER)
        self.assertEqual(list(prompts["sessions"]), ["b"])
        for n in range(HOOK.MAX_SESSIONS + 3):
            HOOK.change(prompts, dict(event("PermissionRequest", **bash(f"make {n}")), session_id=f"s{n}"),
                        200_000 + n)
        self.assertEqual(len(prompts["sessions"]), HOOK.MAX_SESSIONS)
        self.assertIn(f"s{HOOK.MAX_SESSIONS + 2}", prompts["sessions"])
        for n in range(HOOK.MAX_PER_SESSION + 2):  # make targets that show, so that each is its own call
            HOOK.change(prompts, event("PermissionRequest", **bash(f"make step-{'abcdefghij'[n]}")), 300_000)
        self.assertEqual(len(prompts["sessions"][SESSION]), HOOK.MAX_PER_SESSION)

    def test_odd_input_changes_nothing(self):
        for data in ({"hook_event_name": "PermissionRequest", **bash("x")},           # no session
                     event("PermissionRequest", session_id="../../etc", **bash("x")),
                     event("PermissionRequest", tool_name=7),
                     event("Notification")):
            with self.subTest(data=data):
                prompts = {}
                self.assertFalse(HOOK.change(prompts, data, 1000))
                self.assertFalse(prompts.get("sessions"))

    def test_the_id_comes_from_what_is_shown_not_the_whole_input(self):
        one = HOOK.fingerprint("Bash", {"command": "mysql --password hunter2"})
        two = HOOK.fingerprint("Bash", {"command": "mysql --password other99"})
        self.assertEqual(one, two)


class FileTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = Path(self.folder.name) / "prompts.json"
        self.path.write_text("")

    def tearDown(self):
        self.folder.cleanup()

    def test_the_file_is_rewritten_in_place(self):
        inode = self.path.stat().st_ino
        HOOK.update(str(self.path), event("PermissionRequest", **bash("make x")), 1000)
        self.assertEqual(self.path.stat().st_ino, inode)
        written = json.loads(self.path.read_text())
        self.assertEqual(written["sessions"][SESSION][0]["what"], "make x")
        self.assertEqual(written["updated_at"], 1000)
        HOOK.update(str(self.path), event("Stop"), 1001)
        self.assertEqual(json.loads(self.path.read_text())["sessions"], {})

    def test_a_link_or_a_missing_file_is_never_written(self):
        target = Path(self.folder.name) / "target"
        target.write_text("keep")
        link = Path(self.folder.name) / "link.json"
        link.symlink_to(target)
        with self.assertRaises(OSError):
            HOOK.update(str(link), event("PermissionRequest", **bash("make x")), 1000)
        self.assertEqual(target.read_text(), "keep")
        missing = Path(self.folder.name) / "missing.json"
        with self.assertRaises(OSError):
            HOOK.update(str(missing), event("PermissionRequest", **bash("make x")), 1000)
        self.assertFalse(missing.exists())

    def test_a_short_write_leaves_an_empty_file_not_half_a_one(self):
        HOOK.update(str(self.path), event("PermissionRequest", **bash("make x")), 1000)
        real_write = os.write
        with mock.patch.object(HOOK.os, "write", side_effect=lambda fd, data: real_write(fd, data[:5]) and 0):
            with self.assertRaises(OSError):
                HOOK.update(str(self.path), event("PermissionRequest", **bash("make y")), 1001)
        self.assertEqual(self.path.read_text(), "")

    def test_a_broken_file_is_started_again(self):
        self.path.write_text("{not json")
        HOOK.update(str(self.path), event("PermissionRequest", **bash("make x")), 1000)
        self.assertEqual(len(json.loads(self.path.read_text())["sessions"][SESSION]), 1)

    def test_the_file_is_named_by_roots_configuration(self):
        config = Path(self.folder.name) / "agent-host-status.json"
        for content, expected in (({"prompts": "/var/lib/grumpylab/p.json"}, "/var/lib/grumpylab/p.json"),
                                  ({"output": "/x"}, ""), ({"prompts": "relative.json"}, "")):
            with self.subTest(content=content):
                config.write_text(json.dumps(content))
                self.assertEqual(HOOK.prompts_file(str(config)), expected)


class HookTests(unittest.TestCase):
    def test_it_never_says_anything_or_fails(self):
        # Whatever comes in, it prints nothing: output from a PermissionRequest hook
        # could decide the prompt. The session is one it refuses, so that a run on an
        # agent host itself leaves its prompts file alone.
        odd_session = dict(event("PermissionRequest", **bash("make x")), session_id="../x")
        for stdin in (b"", b"not json", b"[]", json.dumps(odd_session).encode()):
            with self.subTest(stdin=stdin):
                result = subprocess.run([sys.executable, "-I", str(SCRIPT)], input=stdin, capture_output=True,
                                        check=False, env={"PATH": os.environ.get("PATH", "")})
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))

    def test_the_script_never_prints_a_decision(self):
        text = SCRIPT.read_text()
        self.assertNotRegex(text, r"\bprint\(|sys\.stdout|\bdecision\b")


if __name__ == "__main__":
    unittest.main()
