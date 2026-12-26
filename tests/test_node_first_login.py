"""scripts/node-first-login: the order of its steps, and what a refusal leaves behind.

ssh and the playbook program are stand-ins that write down how they were called; the
script runs in a pseudo-terminal, because it answers only a person. No host is reached.
"""

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import pty
import select
import signal
import subprocess
import sys
import time
import unittest
import unittest.mock

import configuration

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "node-first-login"
sys.path.insert(0, str(ROOT / "scripts"))
_loader = importlib.machinery.SourceFileLoader("node_first_login", str(SCRIPT))
FIRST_LOGIN = importlib.util.module_from_spec(importlib.util.spec_from_loader(_loader.name, _loader))
_loader.exec_module(FIRST_LOGIN)
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIN0GrumpyLabFirstLoginTestKeyNotReal00000000"

SSH = r'''#!/bin/sh
echo "ssh $*" >> "$HOME/calls"
env | cut -d= -f1 | sort | tr '\n' ' ' >> "$HOME/ssh-environment"
for word in "$@"; do
  case "$word" in
    UserKnownHostsFile=*) known=${word#*=} ;;
    ControlPath=*) socket=${word#*=} ;;
  esac
done
case "$*" in
  *PreferredAuthentications=none*) [ -e "$HOME/no-answer" ] || echo "192.0.2.11 $(cat "$HOME/key")" > "$known"; exit 255 ;;
  *"-O check"*) [ -e "$HOME/names-no-process" ] || echo "Master running (pid=$(cat "$socket"))" >&2 ;;
  *"-O exit"*)
    [ ! -e "$HOME/slow-closing" ] || sleep 2
    [ ! -e "$HOME/hangs" ] || exec sleep 60
    kill "$(cat "$socket")"; rm -f "$socket"; echo closed >> "$HOME/calls" ;;
  *) [ ! -e "$HOME/wrong-password" ] || exit 255
    # The ssh that stays in the background, in a session of its own.
    if [ -e "$HOME/stubborn" ]; then setsid sh -c 'trap "" TERM; while :; do sleep 0.2; done' > /dev/null 2>&1 < /dev/null &
    else setsid sleep 300 > /dev/null 2>&1 < /dev/null & fi
    echo $! > "$socket"; echo $! > "$HOME/process" ;;
esac
'''

PLAYBOOK = r'''#!/bin/sh
for word in "$@"; do last=$word; done
echo "playbook $(basename "$last")" >> "$HOME/calls"
printf '%s\n' "$@" > "$HOME/arguments-$(basename "$last")"
[ ! -e "$HOME/fails-$(basename "$last")" ] || exit 2
[ ! -e "$HOME/slow" ] || exec sleep 30
'''


@unittest.skipIf(configuration.OWN, "writes pins, so it runs only on a copy of the test data")
class NodeFirstLoginTests(unittest.TestCase):
    def setUp(self):
        self.config = configuration.live_copy(self, {"ssh": SSH, "ansible-playbook": PLAYBOOK})
        self.home = self.config.parent / "home"
        self.home.mkdir()
        (self.home / "key").write_text(KEY + "\n")
        self.pins = self.config / "metadata/config/private/ssh/known_hosts"
        # A new node: nothing is pinned for it yet.
        self.others = [line for line in self.pins.read_text().splitlines() if "node01" not in line]
        self.old = next(line for line in self.pins.read_text().splitlines() if "node01" in line)
        self.pins.write_text("\n".join(self.others) + "\n")

    def run_script(self, answer, *arguments, node="node01", stop=None, again=()):
        """The exit code and the output, with `answer` typed once the question is there. `stop` is sent during a playbook,
        `again` while the connection is closing, to every program of the run, as a terminal does."""
        main, side = pty.openpty()
        process = subprocess.Popen(
            [sys.executable, str(SCRIPT), node, "--inventory", "inventory.yml", *arguments],
            stdin=side, stdout=side, stderr=side, start_new_session=True,
            env={**os.environ, "HOME": str(self.home), "TERM": "dumb", "SOME_TOKEN_SECRET_NODE01": "invented"})
        os.close(side)
        output, typed, end = "", False, time.monotonic() + 30
        while time.monotonic() < end:
            if select.select([main], [], [], 0.1)[0]:
                try:
                    chunk = os.read(main, 4096).decode()
                except OSError:
                    break
                if not chunk:
                    break
                output += chunk
            if stop and any(call.startswith("playbook") for call in self.calls()):
                time.sleep(0.5)  # until the script waits for it
                process.send_signal(stop)
                stop = None
            if again and any("-O exit" in call for call in self.calls()):
                for number in again:
                    os.killpg(process.pid, number)
                    time.sleep(0.1)
                again = ()
            if not typed and "Type '" in output:
                os.write(main, (answer + "\n").encode())
                typed = True
        os.close(main)
        return process.wait(timeout=10), output

    def assert_the_connection_is_gone(self):
        number = int((self.home / "process").read_text())
        self.assertEqual(FIRST_LOGIN.started(number), "", "the connection's process still runs")

    def calls(self):
        log = self.home / "calls"
        return log.read_text().splitlines() if log.exists() else []

    def assert_nothing_changed(self):
        self.assertEqual(self.pins.read_text().splitlines(), self.others)
        self.assertEqual([call for call in self.calls() if call.startswith("playbook")], [])

    def test_the_right_answers_give_the_accounts_the_access_model_and_the_pin(self):
        status, output = self.run_script("yes", "--sudo-hours", "3")
        self.assertEqual(status, 0, output)
        self.assertIn("SHA256:", output)
        self.assertIn("ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub", output)
        calls = self.calls()
        self.assertEqual([call for call in calls if call.startswith("playbook")],
                         ["playbook bootstrap-agent-access.yml", "playbook bootstrap-proxmox-access.yml"])
        self.assertIn("-O exit", calls[-2])
        self.assertEqual(calls[-1], "closed")
        self.assertIn(f"node01.lab.example.net,node01,192.0.2.11 {KEY}", self.pins.read_text().splitlines())
        for line in self.others:
            self.assertIn(line, self.pins.read_text().splitlines())
        arguments = (self.home / "arguments-bootstrap-agent-access.yml").read_text().splitlines()
        self.assertEqual(arguments[arguments.index("--limit") + 1], "node01")
        variables = json.loads(arguments[arguments.index("-e") + 1])
        self.assertEqual((variables["ansible_user"], variables["ansible_become"], variables["agent_sudo_hours"]),
                         ("root", False, 3))
        for option in ("ControlPath=", "BatchMode=yes", "StrictHostKeyChecking=yes", f"UserKnownHostsFile={self.pins}"):
            self.assertIn(option, variables["ansible_ssh_common_args"])

    def test_the_login_checks_the_key_that_was_confirmed_and_offers_no_key_of_its_own(self):
        self.run_script("yes")
        login = next(call for call in self.calls() if " -M " in call)
        for option in ("StrictHostKeyChecking=yes", "PubkeyAuthentication=no", "ForwardAgent=no", "-F /dev/null"):
            self.assertIn(option, login)
        self.assertNotIn(str(self.pins), login)

    def test_no_secret_of_make_reaches_ssh(self):
        self.run_script("yes")
        self.assertNotIn("TOKEN", (self.home / "ssh-environment").read_text())

    def test_another_answer_changes_nothing_and_no_password_is_asked(self):
        for answer in ("no", "", "YES!"):
            with self.subTest(answer=answer):
                status, output = self.run_script(answer)
                self.assertEqual(status, 1, output)
                self.assertIn("nothing was changed", output)
                self.assertFalse([call for call in self.calls() if " -M " in call])
                self.assert_nothing_changed()

    def test_a_wrong_password_changes_nothing(self):
        (self.home / "wrong-password").touch()
        status, output = self.run_script("yes")
        self.assertEqual(status, 1, output)
        self.assertIn("no login as root; nothing was changed", output)
        self.assert_nothing_changed()

    def test_a_node_that_was_installed_again_needs_its_own_word(self):
        self.pins.write_text("\n".join([*self.others, self.old]) + "\n")
        status, output = self.run_script("yes")
        self.assertEqual(status, 1, output)
        self.assertIn("Another key is pinned", output)
        self.assertIn(self.old, self.pins.read_text().splitlines())
        status, output = self.run_script("reinstalled")
        self.assertEqual(status, 0, output)
        pinned = [line for line in self.pins.read_text().splitlines() if "node01" in line]
        self.assertEqual(pinned, [f"node01.lab.example.net,node01,192.0.2.11 {KEY}"])

    def test_a_key_pinned_under_some_names_gets_the_others_too(self):
        self.pins.write_text("\n".join([*self.others, f"192.0.2.11 {KEY}"]) + "\n")
        status, output = self.run_script("yes")
        self.assertEqual(status, 0, output)
        self.assertEqual(self.pins.read_text().splitlines(),
                         [*self.others, f"192.0.2.11 {KEY}", f"node01.lab.example.net,node01 {KEY}"])

    def pinned_after(self, *lines, answer):
        self.pins.write_text("\n".join([*self.others, *lines]) + "\n")
        status, output = self.run_script(answer)
        self.assertEqual(status, 0, output)
        now = self.pins.read_text().splitlines()
        self.assertEqual(now[:len(self.others)], self.others)
        return now[len(self.others):], output

    ECDSA, RSA = "ecdsa-sha2-nistp256 AAAAE2VjZHNhb2xk", "ssh-rsa AAAAB3NzaC1yc2Fvb2xk"
    FULL = f"node01.lab.example.net,node01,192.0.2.11 {KEY}"

    def test_after_a_reinstall_every_older_key_goes_of_any_type_and_name(self):
        old = self.old.split()[1:3]
        for lines in ([self.old, f"node01.lab.example.net,node01,192.0.2.11 {self.ECDSA}", f"192.0.2.11 {self.RSA}"],
                      # The new key is there already, but an old one is still under the address.
                      [f"node01.lab.example.net {KEY}", f"192.0.2.11 {' '.join(old)}", f"node01 {self.ECDSA}"],
                      # No ed25519 key was pinned at all: nothing shows that the others are still the node's.
                      [f"node01 {self.ECDSA}", f"192.0.2.11 {self.RSA}"]):
            with self.subTest(lines=lines):
                self.pins.write_text("\n".join([*self.others, *lines]) + "\n")
                status, output = self.run_script("yes")
                self.assertEqual(status, 1, output)
                self.assertIn("Type 'reinstalled'", output)
                self.assertEqual(self.pins.read_text().splitlines(), [*self.others, *lines])
                left, _ = self.pinned_after(*lines, answer="reinstalled")
                self.assertEqual({line.split(" ", 1)[1] for line in left}, {KEY})
                self.assertEqual({name for line in left for name in line.split()[0].split(",")},
                                 {"node01.lab.example.net", "node01", "192.0.2.11"})

    def test_a_line_that_names_another_machine_too_keeps_it(self):
        old = " ".join(self.old.split()[1:3])
        left, _ = self.pinned_after(f"node01,spare01 {old}", answer="reinstalled")
        self.assertEqual(left, [f"spare01 {old}", self.FULL])

    def test_with_the_right_key_pinned_the_other_types_stay(self):
        lines = [self.FULL, f"node01 {self.ECDSA}", f"192.0.2.11 {self.RSA}"]
        left, output = self.pinned_after(*lines, answer="yes")
        self.assertEqual(left, lines)
        self.assertNotIn("Another key", output)

    def test_a_kill_and_a_closed_terminal_close_the_connection_too(self):
        (self.home / "slow").touch()
        folders = self.home / "tmp"
        folders.mkdir()
        for number in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=number), unittest.mock.patch.dict(os.environ, {"TMPDIR": str(folders)}):
                (self.home / "calls").unlink(missing_ok=True)
                status, output = self.run_script("yes", stop=number)
                self.assertEqual(status, 128 + number, output)
                self.assertEqual(self.calls()[-1], "closed")
                self.assertEqual(list(folders.iterdir()), [])

    def test_a_second_signal_does_not_cut_the_closing_short(self):
        (self.home / "slow-closing").touch()
        folders = self.home / "tmp"
        folders.mkdir()
        every = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
        # None: the first signal comes while a run that worked is closing.
        for first, code in ((signal.SIGINT, 130), (signal.SIGTERM, 143), (signal.SIGHUP, 129), (None, 0)):
            with self.subTest(first=first), unittest.mock.patch.dict(os.environ, {"TMPDIR": str(folders)}):
                (self.home / "calls").unlink(missing_ok=True)
                (self.home / "slow").unlink(missing_ok=True)
                if first:
                    (self.home / "slow").touch()
                status, output = self.run_script("yes", stop=first, again=every)
                self.assertEqual(status, code, output)
                self.assertEqual(self.calls()[-1], "closed")
                self.assert_the_connection_is_gone()
                self.assertEqual(list(folders.iterdir()), [])

    def test_a_closing_that_hangs_is_ended_by_stopping_that_ssh(self):
        """Gently first; one that doesn't listen is killed."""
        (self.home / "hangs").touch()
        folders = self.home / "tmp"
        folders.mkdir()
        for stubborn in (False, True):
            with self.subTest(stubborn=stubborn), unittest.mock.patch.dict(os.environ, {"TMPDIR": str(folders)}):
                if stubborn:
                    (self.home / "stubborn").touch()
                status, output = self.run_script("yes")
                self.assertEqual(status, 0, output)
                self.assertRegex(output, r"didn't close by itself; its ssh \(process \d+\)\s+was\s+stopped")
                self.assert_the_connection_is_gone()
                self.assertEqual(list(folders.iterdir()), [])

    def test_without_the_connections_process_nothing_is_changed(self):
        (self.home / "names-no-process").touch()
        status, output = self.run_script("yes")
        self.assertEqual(status, 1, output)
        self.assertIn("ssh doesn't say which process holds the connection", output)
        self.assert_nothing_changed()
        self.assertEqual(self.calls()[-1], "closed")
        self.assert_the_connection_is_gone()

    def closing(self, process, kill):
        """close_connection alone, on a connection that doesn't answer, with `kill` in place of the real one."""
        said = io.StringIO()
        with unittest.mock.patch.multiple(FIRST_LOGIN, ask_connection=lambda *_: "", ENDING_SECONDS=0.2), \
                unittest.mock.patch.object(os, "kill", kill), contextlib.redirect_stderr(said):
            return FIRST_LOGIN.close_connection("192.0.2.11", self.home, process), said.getvalue()

    def test_only_that_ssh_is_stopped_never_another_program_with_its_number(self):
        with subprocess.Popen(["sleep", "60"]) as other:
            self.addCleanup(other.kill)
            sent = []
            closed, said = self.closing(FIRST_LOGIN.Process(other.pid, "1"), lambda *call: sent.append(call))
            self.assertEqual((closed, said, sent), (True, "", []))
            # One that nothing can stop: the run says so, with a command that every shell has.
            this = FIRST_LOGIN.Process(other.pid, FIRST_LOGIN.started(other.pid))
            closed, said = self.closing(this, lambda *call: sent.append(call))
            self.assertEqual((closed, sent), (False, [(other.pid, signal.SIGTERM), (other.pid, signal.SIGKILL)]))
            self.assertIn(f"STILL OPEN: its ssh, process {other.pid}, can't be stopped. In this toolbox: kill -9 {other.pid}.", said)
            other.kill()

    def test_a_connection_that_stays_open_is_never_a_success(self):
        root = self.config
        with unittest.mock.patch.multiple(
                FIRST_LOGIN, tree=lambda: root, read_key=lambda *_: KEY, confirm_key=lambda *_: False, open_connection=lambda *_: None,
                connection_process=lambda *_: FIRST_LOGIN.Process(1, "1"), close_connection=lambda *_: False, ignore_endings=lambda: None), \
                unittest.mock.patch.object(FIRST_LOGIN.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(FIRST_LOGIN.Stop, "the connection is still open"):
            FIRST_LOGIN.first_login("node01", Path("inventory.yml"), 1)

    def test_a_failed_playbook_stops_the_run_and_closes_the_connection(self):
        (self.home / "fails-bootstrap-agent-access.yml").touch()
        status, output = self.run_script("yes")
        self.assertEqual(status, 1, output)
        self.assertIn("bootstrap-agent-access.yml failed (exit 2)", output)
        self.assertNotIn("playbook bootstrap-proxmox-access.yml", self.calls())
        self.assertEqual(self.calls()[-1], "closed")

    def test_a_node_that_does_not_answer_or_is_not_listed(self):
        (self.home / "no-answer").touch()
        status, output = self.run_script("yes")
        self.assertEqual(status, 1, output)
        self.assertIn("no host key from 192.0.2.11", output)
        status, output = self.run_script("yes", node="app01")
        self.assertEqual(status, 1, output)
        self.assertIn("'app01' is not in the inventory's proxmox group", output)
        self.assert_nothing_changed()

    def test_without_a_terminal_it_stops(self):
        result = subprocess.run([sys.executable, str(SCRIPT), "node01", "--inventory", "inventory.yml"],
                                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                env={**os.environ, "HOME": str(self.home)})
        self.assertEqual(result.returncode, 1)
        self.assertIn("run this in a terminal", result.stderr)
        self.assert_nothing_changed()

    def test_an_example_configuration_is_refused(self):
        marker = self.config / "grumpylab-config.yaml"
        marker.write_text(marker.read_text().replace("example: false", "example: true"))
        status, output = self.run_script("yes")
        self.assertNotEqual(status, 0)
        self.assertIn("is an example", output)
        self.assertEqual(self.calls(), [])


if __name__ == "__main__":
    unittest.main()
