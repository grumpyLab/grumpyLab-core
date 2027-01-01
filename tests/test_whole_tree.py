# check-fast: slow (122 s)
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
        # It ends only when all have begun: what hasn't by then is ended before it can write its number.
        run = self.start(then='while [ ! -e "$1/go" ]; do sleep 0.05; done; exit 7')
        members = self.there()
        (self.tmp / "go").touch()
        begun = time.monotonic()
        out, err = run.communicate(timeout=30)
        self.assertLess(time.monotonic() - begun, whole_tree.PATIENCE)  # one of them ignores the request to end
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

    def test_a_normal_end_of_the_test_runner_waits_for_nothing(self):
        """multiprocessing's resource tracker ignores the request to end: with the full patience every run took that much longer."""
        for name in ("tests/run.py", "scripts/whole_tree.py"):
            (self.tmp / name).parent.mkdir()
            shutil.copy(ROOT / name, self.tmp / name)
        (self.tmp / "tests/test_short.py").write_text("import unittest\nclass T(unittest.TestCase):\n    def test_it(self):\n        pass\n")
        begun = time.monotonic()
        done = subprocess.run([sys.executable, str(self.tmp / "tests/run.py"), "-j", "1"], capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertLess(time.monotonic() - begun, whole_tree.PATIENCE)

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


class NumberTests(unittest.TestCase):
    """The caller's sign of life where the container doesn't see its lock. One gone() is one look."""

    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "lease"
        self.path.write_text("1\n")
        self.caller = whole_tree.caller(str(self.path))
        self.assertIsInstance(self.caller, whole_tree.Number)

    def looks(self, count):
        return [self.caller.gone() for _ in range(count)]

    def test_a_number_that_stands_still_long_enough_ends_it(self):
        self.path.write_text("2\n")
        self.assertEqual(self.looks(whole_tree.STILL + 1), [False] * whole_tree.STILL + [True])

    def test_each_new_number_starts_the_count_again(self):
        for number in range(2, 6):
            self.path.write_text(f"{number}\n")
            self.assertNotIn(True, self.looks(whole_tree.STILL))

    def test_the_files_time_says_nothing(self):
        self.path.write_text("2\n")
        self.looks(1)
        for _ in range(whole_tree.STILL - 1):
            self.path.write_text("2\n")
            self.assertEqual(self.looks(1), [False])
        self.path.write_text("2\n")
        self.assertEqual(self.looks(1), [True])

    def test_a_number_that_never_changed_says_nothing(self):
        self.assertNotIn(True, self.looks(3 * whole_tree.STILL))

    def test_an_empty_file_is_no_new_number(self):
        self.path.write_text("2\n")
        self.looks(whole_tree.STILL)
        self.path.write_text("")
        self.assertEqual(self.looks(1), [True])

    def test_a_caller_that_says_so_is_gone_at_once(self):
        self.path.write_text("gone\n")
        self.assertEqual(self.looks(1), [True])


FAKE_PODMAN = """#!/usr/bin/env bash
case "$1" in
  inspect) case "$3" in *Running*) echo true ;; *.Image*) echo id ;; *) echo "$FAKE_MOUNT" ;; esac ;;
  image) echo id ;;
  exec)
    printf '%s\\n' "$*" >> "$FAKE_LOG"
    while [[ "$1" != grumpylab-bootstrap-toolbox ]]; do shift; done
    shift
    cd "$FAKE_MOUNT" || exit
    setsid "$@" <&0 &  # as podman's helper: it goes on when this program is gone
    wait $! ;;
esac
"""


@unittest.skipUnless(sys.platform == "linux" and shutil.which("flock"), "the lock is seen in the container on Linux only")
class ToolboxTests(FamilyCase):
    """scripts/toolbox with a podman whose container is this machine."""

    BEFORE = 0.5  # seconds until a check can learn that the caller is gone
    SHORTER = {"PATIENCE": (5, 1)}  # {name: (in the script, here)}
    STOPS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGKILL)

    def setUp(self):
        super().setUp()
        for name in ("scripts/toolbox", "scripts/whole_tree.py"):
            (self.tmp / name).parent.mkdir(exist_ok=True)
            shutil.copy2(ROOT / name, self.tmp / name)
        script = self.tmp / "scripts/whole_tree.py"
        text = script.read_text()
        for name, (there, here) in self.SHORTER.items():
            self.assertIn(f"\n{name} = {there} ", text)
            text = text.replace(f"\n{name} = {there} ", f"\n{name} = {here} ")
        script.write_text(text)
        (self.tmp / "bin").mkdir()
        for name, text in (("podman", FAKE_PODMAN), ("make", f'#!/bin/sh\nexec sh {self.tmp}/family.sh {self.tmp}\n')):
            (self.tmp / "bin" / name).write_text(text)
            (self.tmp / "bin" / name).chmod(0o755)
        (self.tmp / "family.sh").write_text(FAMILY + "wait\n")
        self.log = self.tmp / "log"
        self.path = f"{self.tmp / 'bin'}:{os.environ['PATH']}"

    def toolbox(self, *words, stdin=subprocess.DEVNULL, before=()):
        run = subprocess.Popen([*before, str(self.tmp / "scripts/toolbox"), *words], cwd=self.tmp, stdin=stdin, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, start_new_session=True,
                               env={"PATH": self.path, "FAKE_MOUNT": str(self.tmp.resolve()), "FAKE_LOG": str(self.log),
                                    "GRUMPYLAB_TOOLBOX_SKIP_CLOCK": "1", "GRUMPYLAB_AGENT_SECRETS_ROOT": str(self.tmp / "none")})
        self.addCleanup(run.wait)
        self.addCleanup(run.kill)
        return run

    def test_a_check_ends_however_the_outer_command_goes(self):
        for number in self.STOPS:
            with self.subTest(number=number):
                for name in MEMBERS:
                    (self.tmp / name).unlink(missing_ok=True)
                run = self.toolbox("make", "check")
                members = self.there()
                time.sleep(self.BEFORE)
                run.send_signal(number)
                run.wait(timeout=30)
                self.gone(members, 20)
                self.no_file()

    def no_file(self):
        end = time.monotonic() + 10
        while left := list((self.tmp / ".sandbox").iterdir()):
            self.assertLess(time.monotonic(), end, left)
            time.sleep(0.1)

    def test_a_check_that_ends_by_itself_keeps_its_exit_code_and_its_input(self):
        (self.tmp / "family.sh").write_text('read -r word; [ "$word" = told ] && exit 7\n')
        read, write = os.pipe()
        os.write(write, b"told\n")
        os.close(write)
        run = self.toolbox("make", "check", stdin=read)
        os.close(read)
        self.assertEqual(run.wait(timeout=30), 7)
        self.no_file()

    def test_a_check_runs_with_its_input_closed(self):
        (self.tmp / "family.sh").write_text("read -r word || exit 7\n")
        run = self.toolbox("make", "check", before=("bash", "-c", 'exec "$0" "$@" <&-'))
        self.assertEqual(run.wait(timeout=30), 7)
        self.no_file()

    def test_a_command_that_is_no_check_goes_on(self):
        run = self.toolbox("make", "dns-validate", "check")
        members = self.there()
        run.kill()
        run.wait(timeout=30)
        time.sleep(3 * self.BEFORE)
        self.assertEqual(whole_tree.started(members["child"][0]), members["child"][1])
        for number, start in members.values():
            if whole_tree.started(number) == start:
                os.kill(number, signal.SIGKILL)
        self.assertNotIn("whole_tree", self.log.read_text())


class WithoutFlockTests(ToolboxTests):
    """The same where the host has no flock: the number that changes takes its place."""

    LOOKS = 5
    BEFORE = 2.5  # until the number has changed once
    SHORTER = {**ToolboxTests.SHORTER, "STILL": (30, LOOKS)}

    def setUp(self):
        super().setUp()
        tools = self.tmp / "tools"  # everything of this machine but flock
        tools.mkdir()
        for folder in os.environ["PATH"].split(":"):
            for program in Path(folder).iterdir() if Path(folder).is_dir() else ():
                if program.name != "flock" and not os.path.lexists(tools / program.name):
                    (tools / program.name).symlink_to(program)
        self.path = f"{self.tmp / 'bin'}:{tools}"
        self.assertIsNone(shutil.which("flock", path=self.path))
        # The toolbox has no ps; macOS has one.
        (self.tmp / "bin/ps").write_text('#!/bin/sh\n[ "$1 $2 $3" = "-o ppid= -p" ] && sed -n "s/^PPid:/ /p" "/proc/$4/status"\n')
        (self.tmp / "bin/ps").chmod(0o755)

    def processes(self, words):
        return [pid for pid in whole_tree._processes() if words in whole_tree.name(pid) and str(self.tmp) in str(self.folder(pid))]

    @staticmethod
    def folder(pid):
        try:
            return os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            return ""

    def test_a_computer_that_sleeps_loses_no_check(self):
        """Both sides stand still for longer than the check waits, and go on: first the one that looks."""
        run = self.toolbox("make", "check")
        members = self.there()
        time.sleep(2.5)
        inside = self.processes("scripts/whole_tree.py .sandbox/")
        inside = [pid for pid in inside if os.getsid(pid) != run.pid]
        self.assertEqual(len(inside), 1)
        os.killpg(run.pid, signal.SIGSTOP)
        os.kill(inside[0], signal.SIGSTOP)
        time.sleep(self.LOOKS + 3)
        os.kill(inside[0], signal.SIGCONT)
        time.sleep(1)
        os.killpg(run.pid, signal.SIGCONT)
        time.sleep(self.LOOKS + 3)
        self.assertEqual(whole_tree.started(members["child"][0]), members["child"][1])
        run.terminate()
        run.wait(timeout=30)
        self.gone(members, 20)

    def test_the_writer_ends_with_the_script(self):
        run = self.toolbox("make", "check")
        members = self.there()
        writer = [pid for pid in self.processes("number=1") if os.getsid(pid) == run.pid]
        self.assertEqual(len(writer), 1)
        time.sleep(2.5)
        run.kill()
        end = time.monotonic() + 10
        while whole_tree.started(writer[0]):  # before run.wait(): a parent that is a zombie is no parent
            self.assertLess(time.monotonic(), end, "the writer goes on")
            time.sleep(0.1)
        self.gone(members, 20)


if __name__ == "__main__":
    unittest.main()
