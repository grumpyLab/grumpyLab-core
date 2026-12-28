"""A check that is stopped ends everything it has started (scripts/whole_tree.py, scripts/toolbox, tests/run.py)."""

import fcntl
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import whole_tree  # noqa: E402

# A child, one in a session of its own, one that ignores the request to end, and one whose parent has ended.
FAMILY = """
echo $$ > "$1/shell"
sleep 300 & echo $! > "$1/child"
setsid sh -c 'echo $$ > "$1/session"; exec sleep 300' sh "$1" &
sh -c 'trap "" TERM; echo $$ > "$1/deaf"; while :; do sleep 1; done' sh "$1" &
sh -c 'sleep 300 & echo $! > "$1/orphan"' sh "$1"
"""
MEMBERS = ("shell", "child", "session", "deaf", "orphan")


class FamilyCase(unittest.TestCase):
    """Waits until all have begun, and until all are gone."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def there(self):
        """{member: number and start time}, once all of them have begun."""
        end = time.monotonic() + 20
        while time.monotonic() < end:
            numbers = {name: (self.tmp / name).read_text().strip() if (self.tmp / name).is_file() else "" for name in MEMBERS}
            if all(numbers.values()):
                return {name: (int(number), whole_tree.started(int(number))) for name, number in numbers.items()}
            time.sleep(0.05)
        self.fail(f"not all have begun: {numbers}")

    def gone(self, members, limit=15):
        end = time.monotonic() + limit
        while time.monotonic() < end:
            left = [name for name, (number, start) in members.items() if start and whole_tree.started(number) == start]
            if not left:
                return
            time.sleep(0.1)
        self.fail(f"still running: {left}")


@unittest.skipUnless(sys.platform == "linux", "finds what runs below a process in /proc")
class TreeTests(FamilyCase):
    def start(self, lease="-", then="wait", **options):
        (self.tmp / "family.sh").write_text(FAMILY + then + "\n")
        run = subprocess.Popen([sys.executable, str(ROOT / "scripts/whole_tree.py"), str(lease), "sh", str(self.tmp / "family.sh"), str(self.tmp)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True, **options)
        self.addCleanup(run.communicate)
        self.addCleanup(run.kill)
        return run

    def test_a_signal_ends_all_of_it(self):
        for number in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            with self.subTest(number=number):
                for name in MEMBERS:
                    (self.tmp / name).unlink(missing_ok=True)
                run = self.start()
                members = self.there()
                run.send_signal(number)
                self.assertEqual(run.wait(timeout=30), 128 + number)
                self.gone(members)

    def test_the_commands_own_end_leaves_nothing_and_keeps_its_exit_code(self):
        run = self.start(then="exit 7")
        members = self.there()
        out, err = run.communicate(timeout=30)
        self.assertEqual(run.returncode, 7)
        self.assertIn("still running after the command had ended", err)
        self.gone(members)

    def test_the_callers_lock_that_falls_ends_all_of_it(self):
        path = self.tmp / "lease"
        with open(path, "w") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX)
            run = self.start(path)
            members = self.there()
            time.sleep(2.5)
            self.assertIsNone(run.poll())  # as long as the caller is there, the command goes on
        self.assertEqual(run.wait(timeout=30), 128 + signal.SIGHUP)
        self.gone(members)
        self.assertFalse(path.exists())

    def test_a_lock_that_nobody_ever_held_says_nothing(self):
        path = self.tmp / "lease"
        path.touch()
        run = self.start(path)
        self.there()
        time.sleep(2.5)
        self.assertIsNone(run.poll())
        run.terminate()
        run.wait(timeout=30)

    def test_the_test_runner_ends_its_workers_and_what_they_started(self):
        tests = self.tmp / "tests"
        tests.mkdir()
        shutil.copy(ROOT / "tests/run.py", tests)
        (self.tmp / "scripts").mkdir()
        shutil.copy(ROOT / "scripts/whole_tree.py", self.tmp / "scripts")
        (self.tmp / "family.sh").write_text(FAMILY + "wait\n")
        (tests / "test_long.py").write_text(
            "import subprocess, unittest\nclass T(unittest.TestCase):\n    def test_it(self):\n"
            f"        subprocess.run(['sh', {str(self.tmp / 'family.sh')!r}, {str(self.tmp)!r}])\n")
        run = subprocess.Popen([sys.executable, str(tests / "run.py"), "-j", "1"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        self.addCleanup(run.communicate)
        self.addCleanup(run.kill)
        members = self.there()
        run.terminate()  # only the runner itself gets it
        self.assertEqual(run.wait(timeout=30), 128 + signal.SIGTERM)
        self.gone(members)

    def test_leftovers_are_named_and_the_run_that_is_there_is_not(self):
        env = {**os.environ, whole_tree.MARK: "999999999:1"}
        old = subprocess.Popen(["sleep", "300"], env=env)
        own = subprocess.Popen(["sleep", "300"], env={**os.environ, whole_tree.MARK: f"{os.getpid()}:{whole_tree.started(os.getpid())}"})
        for process in (old, own):
            self.addCleanup(process.wait)
            self.addCleanup(process.kill)
        time.sleep(0.3)
        found = dict(whole_tree.leftovers())
        self.assertEqual(found.get(old.pid), "sleep 300")
        self.assertNotIn(own.pid, found)


FAKE_PODMAN = """#!/usr/bin/env bash
case "$1" in
  inspect) case "$3" in *Running*) echo true ;; *.Image*) echo id ;; *) echo "$FAKE_MOUNT" ;; esac ;;
  image) echo id ;;
  exec)
    printf '%s\\n' "$*" >> "$FAKE_LOG"
    while [[ "$1" != grumpylab-bootstrap-toolbox ]]; do shift; done
    shift
    cd "$FAKE_MOUNT" && setsid "$@" &  # as podman's helper: it goes on when this program is gone
    wait $! ;;
esac
"""


@unittest.skipUnless(sys.platform == "linux" and shutil.which("flock"), "the lock is seen in the container on Linux only")
class ToolboxTests(FamilyCase):
    """scripts/toolbox with a podman whose container is this machine."""

    def setUp(self):
        super().setUp()
        for name in ("scripts/toolbox", "scripts/whole_tree.py"):
            (self.tmp / name).parent.mkdir(exist_ok=True)
            shutil.copy2(ROOT / name, self.tmp / name)
        (self.tmp / "bin").mkdir()
        for name, text in (("podman", FAKE_PODMAN), ("make", f'#!/bin/sh\nexec sh {self.tmp}/family.sh {self.tmp}\n')):
            (self.tmp / "bin" / name).write_text(text)
            (self.tmp / "bin" / name).chmod(0o755)
        (self.tmp / "family.sh").write_text(FAMILY + "wait\n")
        self.log = self.tmp / "log"

    def toolbox(self, *words):
        run = subprocess.Popen([str(self.tmp / "scripts/toolbox"), *words], cwd=self.tmp, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, start_new_session=True,
                               env={"PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}", "FAKE_MOUNT": str(self.tmp.resolve()), "FAKE_LOG": str(self.log),
                                    "GRUMPYLAB_TOOLBOX_SKIP_CLOCK": "1", "GRUMPYLAB_AGENT_SECRETS_ROOT": str(self.tmp / "none")})
        self.addCleanup(run.wait)
        self.addCleanup(run.kill)
        return run

    def test_a_check_ends_however_the_outer_command_goes(self):
        for number in (signal.SIGTERM, signal.SIGHUP, signal.SIGKILL):
            with self.subTest(number=number):
                for name in MEMBERS:
                    (self.tmp / name).unlink(missing_ok=True)
                run = self.toolbox("make", "check")
                members = self.there()
                run.send_signal(number)
                run.wait(timeout=30)
                self.gone(members, 20)

    def test_a_command_that_is_no_check_goes_on(self):
        run = self.toolbox("make", "dns-validate", "check")
        members = self.there()
        run.kill()
        run.wait(timeout=30)
        time.sleep(4)
        self.assertEqual(whole_tree.started(members["child"][0]), members["child"][1])
        for number, start in members.values():
            if whole_tree.started(number) == start:
                os.kill(number, signal.SIGKILL)
        self.assertNotIn("whole_tree", self.log.read_text())


if __name__ == "__main__":
    unittest.main()
