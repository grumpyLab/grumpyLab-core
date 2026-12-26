"""An agent host's session status: written by the account's timer, read as agent-ro
(roles/agent_host/files/grumpylab-agent-host-status, tasks/host-status.yml,
scripts/agent-host-status; grumpyLab-core#174)."""

import importlib.util
from importlib.machinery import SourceFileLoader
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "orchestration/ansible/roles/agent_host"
sys.path.insert(0, str(ROOT / "scripts"))


def load(name, path):
    loader = SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


WRITER = load("agent_host_status_writer", ROLE / "files/grumpylab-agent-host-status")
READER = load("agent_host_status_reader", ROOT / "scripts/agent-host-status")


def render(template, **values):
    environment = jinja2.Environment(undefined=jinja2.StrictUndefined, keep_trailing_newline=True)
    return environment.from_string((ROLE / "templates" / f"{template}.j2").read_text()).render(
        ansible_managed="x", **values)


class FakeHost:
    """Answers the commands the writer runs, and records them."""

    def __init__(self, active="active", sub="running", journal="", git_status="", worktrees=1, tmux=None):
        self.calls = []
        self.active, self.sub, self.journal = active, sub, journal
        self.git_status, self.worktrees, self.tmux = git_status, worktrees, tmux

    def __call__(self, argv, **_):
        self.calls.append(argv)
        out, code = "", 0
        if argv[:3] == ["systemctl", "--user", "show"]:
            out = (f"ActiveState={self.active}\nSubState={self.sub}\nNRestarts=3\n"
                   "WorkingDirectory=!/home/agent/src/osprey\nResult=success\nLoadState=loaded\n")
        elif argv[0] == "journalctl":
            out = self.journal
        elif argv[0] == "git":
            rest = argv[4:]
            if rest[:2] == ["rev-parse", "--abbrev-ref"]:
                out = "main\n"
            elif rest[:1] == ["rev-parse"]:
                out = "0123456789ab\n"
            elif rest[:1] == ["status"]:
                out = self.git_status
            elif rest[:1] == ["worktree"]:
                out = "".join(f"worktree /w{i}\nHEAD x\n\n" for i in range(self.worktrees))
        elif argv[0] == "tmux":
            if self.tmux is None:
                out, code = "", 1
            else:
                out = "".join(f"{name}\t{windows}\t{attached}\n" for name, windows, attached in self.tmux)
        return SimpleNamespace(returncode=code, stdout=out)


CONFIG = {"output": "/x/status.json", "claude": "/nonexistent/claude",
          "units": ["grumpylab-toolbox.service", "grumpylab-remote-control.service"],
          "files": {}, "checkouts": ["/home/agent/src/osprey/osprey-core"]}


class WriterTests(unittest.TestCase):
    def test_services_drop_systemds_mark_and_count_restarts(self):
        state = WRITER.services(["grumpylab-toolbox.service"], FakeHost())["grumpylab-toolbox.service"]
        self.assertEqual(state, {"loaded": "loaded", "active": "active", "sub": "running", "result": "success",
                                 "restarts": 3, "working_directory": "/home/agent/src/osprey"})

    def test_the_first_use_question_needs_a_failing_service_and_the_question(self):
        question = "Enable Remote Control? (y/n)\n"
        for active, journal, expected in (("activating", question, True), ("failed", question, True),
                                          ("active", question, False), ("activating", "other\n", False)):
            with self.subTest(active=active, journal=journal):
                host = FakeHost(active=active, journal=journal)
                found = WRITER.status(CONFIG, host, now=lambda: 100)
                self.assertIs(found["remote_control_question"], expected)

    def test_the_journal_is_this_boots_and_the_accounts_own(self):
        host = FakeHost(active="activating", journal="")
        WRITER.status(CONFIG, host)
        [journal] = [call for call in host.calls if call[0] == "journalctl"]
        self.assertIn("--user", journal)
        self.assertIn("--boot", journal)
        self.assertIn("--unit=grumpylab-remote-control.service", journal)

    def test_a_checkout_counts_changes_untracked_files_and_worktrees(self):
        host = FakeHost(git_status=" M a\n?? .claude/worktrees/\nA  b\n", worktrees=3)
        [entry] = WRITER.status(CONFIG, host)["checkouts"]
        self.assertEqual(entry, {"path": "/home/agent/src/osprey/osprey-core", "branch": "main",
                                 "commit": "0123456789ab", "changed": 2, "untracked": 1, "worktrees": 2})

    def test_git_never_takes_a_lock_a_session_needs(self):
        host = FakeHost()
        WRITER.status(CONFIG, host)
        git = [call for call in host.calls if call[0] == "git"]
        self.assertTrue(git)
        for call in git:
            self.assertEqual(call[1], "--no-optional-locks", call)

    def test_only_reads(self):
        host = FakeHost(active="failed", journal="")
        WRITER.status(CONFIG, host)
        for call in host.calls:
            self.assertIn(call[0], ("systemctl", "journalctl", "git", "tmux", "/nonexistent/claude"), call)
            if call[0] == "systemctl":
                self.assertEqual(call[2], "show", call)
            if call[0] == "git":
                self.assertIn(call[4], ("rev-parse", "status", "worktree"), call)
                if call[4] == "worktree":
                    self.assertEqual(call[5], "list", call)

    def test_no_tmux_server_is_no_sessions(self):
        self.assertEqual(WRITER.status(CONFIG, FakeHost())["tmux"], [])
        sessions = WRITER.status(CONFIG, FakeHost(tmux=[("main", 2, 1), ("x", 1, 0)]))["tmux"]
        self.assertEqual(sessions, [{"name": "main", "windows": 2, "attached": True},
                                    {"name": "x", "windows": 1, "attached": False}])

    def test_the_version_comes_from_the_installers_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            link = Path(tmp) / "claude"
            link.symlink_to(Path(tmp) / "versions/2.1.345")
            host = FakeHost()
            self.assertEqual(WRITER.claude_version(link, host), "2.1.345")
            self.assertEqual(host.calls, [])  # nothing was run

    def test_the_last_fetch_of_the_secrets_without_anything_else_from_its_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings, note = Path(tmp) / "config.json", Path(tmp) / "note.json"
            config = {"settings": str(settings), "status": str(note)}
            self.assertIsNone(WRITER.secrets_fetch(None))
            self.assertIsNone(WRITER.secrets_fetch(config))  # not set up on this host
            settings.write_text("{}")
            # Without a note, systemd says why: the service skips its run without a token.
            for result, at, why in (("no", "812345", "no token"), ("yes", "812345", "no note"), ("no", "0", "not tried")):
                shown = SimpleNamespace(returncode=0, stdout=f"ConditionResult={result}\nConditionTimestampMonotonic={at}\n")
                self.assertEqual(WRITER.secrets_fetch(config, lambda argv, shown=shown, **_: shown), {"none": why})
            self.assertEqual(WRITER.secrets_fetch(config, lambda argv, **_: SimpleNamespace(returncode=1, stdout="")), {"none": "no note"})
            for text in ("", "[]", "{", '{"last_success": "20'):
                note.write_text(text)
                self.assertEqual(WRITER.secrets_fetch(config), {"damaged": str(note)})
            note.write_text(json.dumps({"last_success": "2026-12-26T00:00:00Z", "last_error": "", "token_expires": "2099-01-01", "keys": ["A"], "else": "x"}))
            self.assertEqual(WRITER.secrets_fetch(config), {"last_success": "2026-12-26T00:00:00Z", "token_expires": "2099-01-01"})

    def test_checksums_and_a_missing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "guard").write_bytes(b"abc")
            config = dict(CONFIG, files={"agent-guard": f"{tmp}/guard", "folder CLAUDE.md": f"{tmp}/none"})
            files = WRITER.status(config, FakeHost())["files"]
        self.assertEqual(files["agent-guard"],
                         "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
        self.assertIsNone(files["folder CLAUDE.md"])

    def test_the_file_is_rewritten_in_place_never_replaced(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "status.json"
            path.write_text("x" * 500)
            inode = path.stat().st_ino
            WRITER.write(path, {"a": 1})
            self.assertEqual(path.stat().st_ino, inode)
            self.assertEqual(json.loads(path.read_text()), {"a": 1})
            path.unlink()
            with self.assertRaises(OSError):  # it creates nothing
                WRITER.write(path, {"a": 1})
            self.assertFalse(path.exists())

    def test_the_status_says_how_often_it_is_written(self):
        """grumpyLab-core#181: the reader judges the age by the interval."""
        for every, expected in (("30s", 30), ("2min", 120), ("1h", 3600), (None, None), ("2 min", None), ("0s", None)):
            with self.subTest(every=every):
                self.assertEqual(WRITER.seconds(every), expected)
        self.assertEqual(WRITER.status(dict(CONFIG, every="5min"), FakeHost())["interval_seconds"], 300)

    def test_an_unreadable_configuration_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(WRITER, "CONFIG", Path(tmp) / "none.json"), mock.patch("builtins.print"):
            self.assertEqual(WRITER.main(), 2)


class UnitTests(unittest.TestCase):
    def test_the_service_runs_the_installed_script(self):
        unit = render("grumpylab-agent-host-status.service", agent_host_libexec_dir="/usr/local/libexec/grumpylab",
                      agent_host_status_file="/var/lib/grumpylab/agent-host-status.json")
        self.assertIn("\nType=oneshot\n", unit)
        self.assertIn("\nExecStart=/usr/local/libexec/grumpylab/grumpylab-agent-host-status\n", unit)

    def test_the_timer_runs_at_boot_and_every_interval(self):
        timer = render("grumpylab-agent-host-status.timer", agent_host_status_every="2min")
        self.assertIn("\nOnStartupSec=30s\n", timer)
        self.assertIn("\nOnUnitActiveSec=2min\n", timer)
        self.assertIn("\nWantedBy=timers.target\n", timer)


class TaskTests(unittest.TestCase):
    def tasks(self):
        return yaml.safe_load((ROLE / "tasks/host-status.yml").read_text())

    def task(self, name):
        return next(task for task in self.tasks() if task["name"] == name)

    def test_it_comes_after_autostart_and_before_the_credentials(self):
        names = [t.get("ansible.builtin.import_tasks") for t in yaml.safe_load((ROLE / "tasks/main.yml").read_text())]
        self.assertEqual(names.index("host-status.yml"), names.index("autostart.yml") + 1)
        self.assertLess(names.index("host-status.yml"), names.index("credentials.yml"))

    def test_root_owns_the_folder_and_the_account_only_the_file(self):
        folders = self.task("Create the folders the status needs")["ansible.builtin.file"]
        self.assertEqual((folders["owner"], folders["mode"]), ("root", "0755"))
        self.assertIn("{{ agent_host_status_file | dirname }}", self.task("Create the folders the status needs")["loop"])
        task = self.task("Create the status file and the prompts file, the account's")
        status = task["ansible.builtin.file"]
        self.assertEqual((status["owner"], status["mode"], status["group"], status["state"]),
                         ("{{ agent_host_user }}", "{{ item.mode }}", "{{ item.group }}", "touch"))
        # The prompts file is readable by the status reader's own group alone (core#191).
        self.assertEqual(task["loop"], [
            {"path": "{{ agent_host_status_file }}", "group": "{{ agent_host_user }}", "mode": "0644"},
            {"path": "{{ agent_host_prompts_file }}", "group": "{{ agent_host_status_reader }}", "mode": "0640"}])
        defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
        self.assertEqual(defaults["agent_host_status_reader"], READER.USER)

    def test_no_sudo_and_the_home_is_not_opened(self):
        for task in self.tasks():
            with self.subTest(task=task["name"]):
                self.assertNotIn("become_user", task)
                body = json.dumps(task)
                self.assertNotIn("sudo", body)
                self.assertNotIn("/etc/sudoers", body)
                module = next((value for key, value in task.items() if key.startswith("ansible.builtin.")), {})
                if isinstance(module, dict):
                    self.assertNotEqual(module.get("path"), "{{ agent_host_home }}")

    def test_the_status_file_is_outside_the_home_and_the_reader_agrees(self):
        defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
        self.assertEqual(defaults["agent_host_status_file"], READER.STATUS_FILE)
        self.assertFalse(READER.STATUS_FILE.startswith(defaults["agent_host_home"] + "/"))
        self.assertEqual(defaults["agent_host_status_every"], "2min")
        self.assertEqual(READER.DEFAULT_INTERVAL, 120)  # the default above, 2min
        environment = jinja2.Environment(undefined=jinja2.StrictUndefined)
        environment.filters["dirname"] = os.path.dirname
        prompts = environment.from_string(defaults["agent_host_prompts_file"]).render(defaults)
        self.assertEqual(prompts, READER.PROMPTS_FILE)

    def test_the_configuration_names_the_interval_and_the_prompts_file(self):
        task = self.task("Name what the status reads")
        content = task["ansible.builtin.copy"]["content"]
        self.assertIn("'every': agent_host_status_every", content)
        self.assertIn("'prompts': agent_host_prompts_file", content)
        self.assertIn("'pending-prompt': agent_host_guard_dir ~ '/pending-prompt'", task["vars"]["_agent_host_status_files"])

    def test_the_prompts_file_must_sit_beside_the_status(self):
        that = self.task("Validate the status file's place")["ansible.builtin.assert"]["that"]
        self.assertIn("agent_host_prompts_file | dirname == agent_host_status_file | dirname", that)
        self.assertIn("agent_host_prompts_file != agent_host_status_file", that)

    def test_the_place_check_refuses_the_home_and_shared_folders(self):
        that = self.task("Validate the status file's place")["ansible.builtin.assert"]["that"]
        pattern = that[0].split("is match('", 1)[1].rsplit("')", 1)[0]
        self.assertIsNotNone(re.match(pattern, "/var/lib/grumpylab/agent-host-status.json"))
        for bad in ("var/lib/x.json", "/var/lib/x status.json", "/var/lib/x.txt"):
            with self.subTest(bad=bad):
                self.assertIsNone(re.match(pattern, bad))
        self.assertIn("'/tmp'", that[2])

    def test_the_timer_starts_now_only_in_a_real_run(self):
        start = self.task("Start the timer now")
        self.assertIn("not ansible_check_mode", start["when"])
        self.assertEqual(start["loop"], [["daemon-reload"], ["start", "grumpylab-agent-host-status.timer"]])


class ReaderTests(unittest.TestCase):
    def status(self, **changes):
        base = {"generated_at": 1000, "uptime_seconds": 7300, "claude_version": "2.1.345",
                "services": {"grumpylab-remote-control.service": {"loaded": "loaded", "active": "active",
                                                                  "sub": "running", "restarts": 0,
                                                                  "working_directory": "/home/agent/src/osprey"}},
                "remote_control_question": False, "files": {"agent-guard": "a" * 64},
                "checkouts": [{"path": "/home/agent/src/osprey/osprey-core", "branch": "main",
                               "commit": "0123456789ab", "changed": 0, "untracked": 1, "worktrees": 2}],
                "tmux": []}
        base.update(changes)
        return base

    def test_a_short_name_finds_the_pinned_fqdn(self):
        with tempfile.TemporaryDirectory() as tmp:
            known = Path(tmp) / "known_hosts"
            known.write_text("# x\nworkbench01.lab.example.net,workbench01,192.0.2.61 ssh-ed25519 AAAA\n")
            self.assertEqual(READER.pinned_name("workbench01", known), "workbench01.lab.example.net")
            self.assertIsNone(READER.pinned_name("workbench02", known))

    def test_it_reads_one_file_as_agent_ro(self):
        calls = []

        def run(argv, **_):
            calls.append(argv)
            return SimpleNamespace(returncode=0, stdout="1060\n" + json.dumps(self.status()), stderr="")

        now, status = READER.read("workbench01.lab.example.net", Path("/core/scripts/agent-ssh"), run)
        self.assertEqual((now, status["claude_version"]), (1060, "2.1.345"))
        self.assertEqual(calls, [["/core/scripts/agent-ssh", "-o", "ConnectTimeout=15",
                                  "agent-ro@workbench01.lab.example.net",
                                  "date +%s; cat /var/lib/grumpylab/agent-host-status.json || exit; "
                                  "printf '\\n\\036\\n'; cat /var/lib/grumpylab/agent-host-prompts.json 2>/dev/null; "
                                  "exit 0"]])
        self.assertIsNone(status["waiting"])  # no separator: a host from before #184

    def prompts(self, *entries, session="1a2b3c4d5e6f"):
        return json.dumps({"sessions": {session: list(entries)}, "updated_at": 1000})

    def test_a_waiting_prompt_is_shown_not_warned_about(self):
        entry = {"id": "x", "tool": "Bash", "what": "make template-test", "since": 1000, "subagent": False,
                 "cwd": "/home/agent/src/osprey/osprey-core"}
        output = "1060\n" + json.dumps(self.status()) + READER.SEPARATOR + self.prompts(entry)
        run = lambda argv, **_: SimpleNamespace(returncode=0, stdout=output, stderr="")  # noqa: E731
        now, status = READER.read("h", Path("s"), run)
        self.assertEqual(READER.warnings(now, status), [])
        self.assertIn("  waiting on  Bash: make template-test (60 s, session 1a2b3c4d in "
                      "/home/agent/src/osprey/osprey-core)", READER.report("workbench01", now, status))

    def test_nothing_waiting_and_an_empty_new_file(self):
        for prompts in ("", "{}\n", json.dumps({"sessions": {}})):
            with self.subTest(prompts=prompts):
                output = "1060\n" + json.dumps(self.status()) + READER.SEPARATOR + prompts
                run = lambda argv, **_: SimpleNamespace(returncode=0, stdout=output, stderr="")  # noqa: E731
                now, status = READER.read("h", Path("s"), run)
                self.assertIn("  waiting on  nothing", READER.report("workbench01", now, status))
        self.assertEqual(READER.waiting_lines(1060, None), ["  waiting on  ? (no prompts file: converge the host)"])

    def test_a_bad_prompts_file_keeps_the_rest_of_the_status(self):
        """core#191: caught mid-rewrite, or cut short on a full disk."""
        for bad in ('{"sess', "\x00\x00", "[1,"):
            with self.subTest(bad=bad):
                output = "1060\n" + json.dumps(self.status()) + READER.SEPARATOR + bad
                run = lambda argv, **_: SimpleNamespace(returncode=0, stdout=output, stderr="")  # noqa: E731
                now, status = READER.read("h", Path("s"), run, sleep=lambda _: None)
                lines = READER.report("workbench01", now, status)
                self.assertIn("  waiting on  ? (unreadable)", lines)
                self.assertIn("  claude      2.1.345", lines)
                self.assertEqual(READER.warnings(now, status), [])

    def test_what_a_prompt_says_is_printed_without_control_characters(self):
        entry = {"tool": "Bash\x1b[2J", "what": "rm x\r\x1b[1A\x07", "since": 1000, "cwd": "/x\x9b31m"}
        output = "1060\n" + json.dumps(self.status()) + READER.SEPARATOR + self.prompts(entry, session="s\x1b]0;x")
        run = lambda argv, **_: SimpleNamespace(returncode=0, stdout=output, stderr="")  # noqa: E731
        now, status = READER.read("h", Path("s"), run)
        shown = "\n".join(READER.report("workbench01", now, status))
        self.assertNotRegex(shown, r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
        self.assertIn("waiting on  Bash?[2J: rm x??[1A?", shown)

    def test_odd_prompt_entries_are_skipped_or_shown_with_a_question_mark(self):
        self.assertEqual(READER.waiting('{"sessions": [1]}'), [])
        self.assertEqual(READER.waiting('[1]'), [])
        entries = READER.waiting(json.dumps({"sessions": {"a": [1, {"since": "soon"}], "b": "x"}}))
        self.assertEqual(entries, [{"since": "soon", "session": "a"}])
        self.assertEqual(READER.waiting_lines(1060, entries), ["  waiting on  ? (?, session a)"])

    def test_a_half_written_file_is_read_again_once(self):
        answers = iter(["1060\n{\"generated", "1061\n" + json.dumps(self.status())])
        run = lambda argv, **_: SimpleNamespace(returncode=0, stdout=next(answers), stderr="")  # noqa: E731
        now, _ = READER.read("h", Path("s"), run, sleep=lambda _: None)
        self.assertEqual(now, 1061)
        run = lambda argv, **_: SimpleNamespace(returncode=0, stdout="1060\n", stderr="")  # noqa: E731
        with self.assertRaisesRegex(RuntimeError, "has the timer run"):
            READER.read("h", Path("s"), run, sleep=lambda _: None)

    def test_a_failed_login_says_why(self):
        run = lambda argv, **_: SimpleNamespace(returncode=255, stdout="", stderr="x\nHost key verification failed.\n")  # noqa: E731
        with self.assertRaisesRegex(RuntimeError, "Host key verification failed"):
            READER.read("h", Path("s"), run)

    def test_a_well_host_has_no_warning(self):
        self.assertEqual(READER.warnings(1060, self.status()), [])
        lines = READER.report("workbench01", 1060, self.status())
        self.assertEqual(lines[0], "workbench01: status 60 s old, up 2 h 1 min")
        self.assertIn("  remote-control active/running, restarts 0, in /home/agent/src/osprey", lines)
        self.assertIn("  checkout    /home/agent/src/osprey/osprey-core: main 0123456789ab, clean, 1 untracked, "
                      "2 worktrees", lines)
        self.assertIn("  tmux        none", lines)

    def test_warnings(self):
        cases = {
            "is 10 min old": self.status(generated_at=460),
            "first-use question": self.status(remote_control_question=True),
            "grumpylab-remote-control.service is activating/auto-restart": self.status(services={
                "grumpylab-remote-control.service": {"loaded": "loaded", "active": "activating",
                                                     "sub": "auto-restart"}}),
            "agent-guard is missing": self.status(files={"agent-guard": None}),
            "osprey-core: missing": self.status(checkouts=[{"path": "/home/agent/src/osprey/osprey-core",
                                                            "error": "missing"}]),
        }
        for expected, status in cases.items():
            with self.subTest(expected=expected):
                [warning] = READER.warnings(1060, status)
                self.assertIn(expected, warning)

    def test_the_last_fetch_of_the_secrets(self):
        good, day = {"last_success": "1970-01-10T00:00:00Z", "token_expires": "2099-01-01"}, 86400
        at = 9 * day  # that moment
        for now, noted, line, warning in (
                (at + 3600, good, "fetched 1970-01-10 (60 min ago), token expires 2099-01-01", None),
                (at + 2 * day, good, "fetched 1970-01-10 (2 d 0 h 0 min ago), token expires 2099-01-01", None),
                (at + 2 * day + 1, good, "fetched 1970-01-10", "no fetch of the secrets has worked for more than 2 days"),
                (at + 60, {**good, "last_error": "the source failed (exit 4)"}, "fetched 1970-01-10", "the last fetch of the secrets failed: the source failed (exit 4)"),
                (at, {"none": "no note"}, "no good fetch since the last start, token expires ? (not noted)", "has worked since the last start"),
                (at, {"none": "no token"}, "no token yet, so nothing is fetched", None),
                (at, {"damaged": "/x/secrets-status.json"}, "? (its note is damaged)", "/x/secrets-status.json is damaged; as root there: systemctl start grumpylab-agent-secrets"),
                (at, {}, "no good fetch since the last start, token expires ? (not noted)", "has worked since the last start"),
                (at, {"last_success": "x"}, "no good fetch since", "has worked since the last start"),
                (at, None, "not set up", None), (at, "x", "? (unreadable)", None)):
            with self.subTest(noted=noted, now=now):
                status = self.status(generated_at=now, secrets=noted)
                self.assertTrue(any(shown.startswith(f"  secrets     {line}") for shown in READER.report("workbench01", now, status)))
                found = [text for text in READER.warnings(now, status) if "secrets" in text]
                self.assertEqual(len(found), 1 if warning else 0, found)
                self.assertIn(warning or "", "".join(found))
        self.assertIn("  secrets     ? (not in the status: converge the host)", READER.report("workbench01", 1060, self.status()))

    def test_a_fetch_that_was_never_tried_is_a_fault_after_an_hour(self):
        for up, warning in ((60, None), (3600, None), (3601, "was tried in the 60 min since the last start"), (90000, "in the 1 d 1 h 0 min"), (None, None)):
            with self.subTest(up=up):
                status = self.status(uptime_seconds=up, secrets={"none": "not tried"})
                found = [text for text in READER.warnings(1060, status) if "secrets" in text]
                self.assertEqual(len(found), 1 if warning else 0, found)
                self.assertIn(warning or "", "".join(found))

    def test_both_judge_the_secrets_by_the_same_days(self):
        defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
        self.assertEqual(defaults["agent_host_secrets_max_age_days"], READER.SECRETS_MAX_AGE_DAYS)
        validate = yaml.safe_load((ROOT / "orchestration/ansible/playbooks/validate-agent-host.yml").read_text())
        self.assertIn({"name": "agent_host", "tasks_from": "secrets-check"}, [task.get("ansible.builtin.include_role") for task in validate[0]["tasks"]])

    def test_main_reads_every_agent_host_and_fails_on_a_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp)
            (config / "metadata/config/private/ssh").mkdir(parents=True)
            (config / "metadata/inventory/private").mkdir(parents=True)
            (config / "metadata/config/private/ssh/known_hosts").write_text(
                "workbench01.lab.example.net,workbench01,192.0.2.61 ssh-ed25519 AAAA\n")
            (config / "metadata/inventory/private/hosts.yml").write_text(yaml.safe_dump(
                {"all": {"children": {"agent_hosts": {"hosts": {"workbench01": None, "workbench02": None}}}}}))
            paths = READER.tree(core=ROOT, config=config)
            statuses = {"workbench01.lab.example.net": self.status()}

            def run(argv, **_):
                host = argv[3].split("@", 1)[1]
                return SimpleNamespace(returncode=0, stdout="1060\n" + json.dumps(statuses[host]), stderr="")

            with mock.patch.object(READER, "tree", return_value=paths), \
                 mock.patch.object(READER, "require_live"), mock.patch("builtins.print") as printed:
                code = READER.main([], run)
            shown = "\n".join(call.args[0] for call in printed.call_args_list)
            self.assertEqual(code, 1)  # workbench02 has no pinned key
            self.assertIn("workbench01: status 60 s old", shown)
            self.assertIn("workbench02: no pinned host key", shown)

            with mock.patch.object(READER, "tree", return_value=paths), \
                 mock.patch.object(READER, "require_live"), mock.patch("builtins.print") as printed:
                self.assertEqual(READER.main(["workbench01", "--json"], run), 0)
            shown = json.loads(printed.call_args_list[-1].args[0])
            self.assertEqual(shown["workbench01"]["age_seconds"], 60)

    def test_the_stale_limit_follows_the_interval(self):
        """grumpyLab-core#181: three runs of the timer, whatever its interval."""
        for interval, limit in ((600, 1800), (30, 90), (None, 360), (True, 360), (-5, 360), ("2min", 360),
                                (10 ** 9, 3 * 86400)):
            with self.subTest(interval=interval):
                status = self.status(interval_seconds=interval)
                self.assertEqual(READER.stale_after(status), limit)
                self.assertEqual(READER.warnings(1000 + limit, status), [])
                [warning] = READER.warnings(1000 + limit + 1, status)
                self.assertIn("more than 3 runs of its timer", warning)

    def test_what_the_host_wrote_is_printed_without_control_characters(self):
        """grumpyLab-core#181: the account writes the status; agent-ro's terminal must not obey it."""
        hostile = self.status(claude_version="2.1\x1b]0;owned\x07\x1b[2J",
                              files={"agent-guard‮": "a" * 64},
                              tmux=[{"name": "main\r\x1b[1A", "windows": 1, "attached": False}],
                              checkouts=[{"path": "/x\x9b31m", "error": "missing\x00"}])
        output = "1060\n" + json.dumps(hostile)
        run = lambda argv, **_: SimpleNamespace(returncode=0, stdout=output, stderr="")  # noqa: E731
        now, status = READER.read("h", Path("s"), run)
        shown = "\n".join(READER.report("workbench01", now, status))
        self.assertNotRegex(shown, r"[\x00-\x08\x0b-\x1f\x7f-\x9f‮]")
        self.assertIn("2.1?]0;owned??[2J", shown)
        self.assertIn("main??[1A", shown)

    def test_ssh_errors_are_cleaned_too(self):
        run = lambda argv, **_: SimpleNamespace(returncode=255, stdout="", stderr="banner\n\x1b[31mdenied\n")  # noqa: E731
        with self.assertRaises(RuntimeError) as caught:
            READER.read("h", Path("s"), run)
        self.assertEqual(str(caught.exception), "?[31mdenied")

    def test_a_value_of_the_wrong_kind_is_reported_not_followed(self):
        self.assertEqual(READER.duration("x"), "?")
        self.assertEqual(READER.age(1060, self.status(generated_at="soon")), 1060)
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp)
            (config / "metadata/config/private/ssh").mkdir(parents=True)
            (config / "metadata/config/private/ssh/known_hosts").write_text(
                "workbench01.lab.example.net,workbench01 ssh-ed25519 AAAA\n")
            paths = READER.tree(core=ROOT, config=config)
            for odd in (self.status(files={"agent-guard": 7}), self.status(services=["x"]), [1, 2]):
                output = "1060\n" + json.dumps(odd)
                run = lambda argv, **_: SimpleNamespace(returncode=0, stdout=output, stderr="")  # noqa: E731
                with self.subTest(odd=odd), mock.patch.object(READER, "tree", return_value=paths), \
                     mock.patch.object(READER, "require_live"), mock.patch("builtins.print") as printed:
                    self.assertEqual(READER.main(["workbench01"], run), 1)
                    self.assertIn("workbench01: not read:", printed.call_args.args[0])

    def test_wrong_use(self):
        with mock.patch("builtins.print"):
            self.assertEqual(READER.main(["-x"]), 2)


class MakeTargetTests(unittest.TestCase):
    def test_the_target_reads_through_the_script_and_takes_the_limit(self):
        makefile = (ROOT / "Makefile").read_text()
        recipe = makefile.split("\nagent-host-status: venv\n", 1)[1].split("\n\n", 1)[0]
        self.assertEqual(recipe.strip(), "$(PYTHON) scripts/agent-host-status $(AGENT_HOST_LIMIT)")

    def test_the_runbook_uses_it_after_a_reboot(self):
        runbook = (ROOT / "docs/runbooks/converge-agent-host.md").read_text()
        self.assertIn("make agent-host-status AGENT_HOST_LIMIT=workbench01", runbook)


if __name__ == "__main__":
    unittest.main()
