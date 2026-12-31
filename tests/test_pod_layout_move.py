"""The program that moves an installation into the pod layout and back (role pod_layout), on invented files and an invented machine."""

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = ROOT / "orchestration/ansible/roles/pod_layout/files/pod-layout-move"


def load():
    loader = importlib.machinery.SourceFileLoader("pod_layout_move", str(PROGRAM))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("pod_layout_move", loader))
    with mock.patch.object(sys, "dont_write_bytecode", True):
        loader.exec_module(module)
    return module


PM = load()
UMASK = os.umask


class Machine:
    def __init__(self, **states):
        self.states, self.mounts, self.done, self.homes, self.ended_well = states, {}, [], {"demo": {"home": "/var/lib/demo", "uid": 987, "gid": 986}}, True
        self.others = {}  # number: the account that has it

    def state(self, unit):
        return self.states.get(unit, "inactive")

    def systemctl(self, verb, *units):
        self.done.append(" ".join((verb, *units)))
        for unit in units:
            if verb in ("start", "stop"):
                self.states[unit] = {"start": "active", "stop": "inactive"}[verb]

    def containers(self, running):
        return self.mounts

    def account(self, name):
        return self.homes.get(name)

    def taken(self, name, uid, gid):
        return [f"the account {self.others[number]} has the number {number}" for number in sorted({uid, gid}) if number in self.others]

    def set_account(self, name, wanted):
        self.homes[name] = dict(wanted)

    # What the program at 8661e345 asks and does.
    def home(self, name):
        return self.homes[name]["home"] if name in self.homes else None

    def set_home(self, name, home):
        self.homes[name]["home"] = home

    def succeeded_since(self, unit, moment):
        return self.ended_well


class MoveCase(unittest.TestCase):
    entry = {"name": "", "unit": "demo", "uid": os.getuid(), "note": False, "timer": False, "parts": {"config": "local", "secrets": "local", "data": "local"}}

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name, path in (("SETTINGS", "pod-layout.json"), ("RECORDS", "records"), ("LOCK", "lock"), ("QUADLETS", "quadlets"), ("UNITS", "units")):
            self.enterContext(mock.patch.object(PM, name, self.root / path))
        # Not root in every checkout's CI: the owners are noted, the modes are real.
        self.owners = {}
        chown = lambda path, uid, gid, follow_symlinks=True: self.owners.__setitem__(os.path.relpath(path, self.root), (uid, gid))  # noqa: E731
        self.enterContext(mock.patch.object(PM.os, "chown", chown))
        self.enterContext(mock.patch.object(PM.os, "umask", lambda mask: None))  # its own test asks for it
        self.make()

    def make(self):
        for folder in ("quadlets", "units", "local/demo/data", "local/demo/config", "old/etc", "old/var/sub"):
            (self.root / folder).mkdir(parents=True)
        (self.root / "old/etc/demo.yaml").write_text("the settings\n")
        (self.root / "old/var/results.db").write_text("old results\n")
        (self.root / "old/var/results.db").chmod(0o640)
        (self.root / "old/var/sub/key.pem").write_text("an invented key\n")
        (self.root / "old/var/sub/key.pem").chmod(0o600)
        (self.root / "old/var/link").symlink_to("sub/key.pem")
        (self.root / "quadlets/demo.container").write_text(f"Volume={self.root}/old/var:/data\n")
        self.moves = {"account": "demo", "parents": [str(self.root / "old/etc")],
                      "files": [{"from": str(self.root / "old/etc/demo.yaml"), "to": "config/demo.yaml"}, {"from": str(self.root / "old/var"), "to": "data"}]}
        self.machine = Machine(**{"demo.service": "active"})
        self.settings()

    def settings(self, **entry):
        (self.root / "pod-layout.json").write_text(json.dumps({"host": "app01", "folders": {"local": str(self.root / "local")}, "shares": [], "services": {"demo": {**self.entry, **entry}}, "moves": {"demo": self.moves}}))

    def run_it(self, *arguments):
        """(exit code, what it said)"""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = PM.main([*arguments], self.machine)
        self.said = out.getvalue()
        self.assertNotIn("invented key", out.getvalue())
        return code, out.getvalue()

    def record(self, change=None):
        path = self.root / "records/demo.json"
        found = json.loads(path.read_text())
        if change:
            change(found)
            path.write_text(json.dumps(found))
        return found

    def files(self, folder):
        top = self.root / folder
        return {str(path.relative_to(top)): os.readlink(path) if path.is_symlink() else path.read_text() for path in sorted(top.rglob("*")) if path.is_symlink() or path.is_file()}

    def mode(self, path):
        return stat.S_IMODE((self.root / path).lstat().st_mode)

    def everything(self):
        return {str(path.relative_to(self.root)): (path.lstat().st_mode, os.readlink(path) if path.is_symlink() else path.read_bytes() if path.is_file() else b"")
                for path in sorted(self.root.rglob("*")) if path.name != "lock"}


class MoveInTests(MoveCase):
    def test_a_number_that_somebody_else_has_is_refused(self):
        before = self.everything()
        self.machine.others = {self.entry["uid"]: "postgres"}
        for options in ((), ("--check",)):
            code, said = self.run_it("in", "demo", *options)
            self.assertEqual(code, 1)
            self.assertIn(f"the account postgres has the number {self.entry['uid']}, which the entry gives to demo", said)
            self.assertNotIn("would: copy", said)
        self.assertEqual(self.everything(), before)
        self.assertEqual((self.machine.states["demo.service"], self.machine.done), ("active", []))

    def test_it_copies_compares_and_closes_the_old_files(self):
        self.assertEqual(self.run_it("needed", "demo")[0], PM.NEEDED)
        before = self.files("old")
        code, said = self.run_it("in", "demo")
        self.assertEqual(code, 0, said)
        self.assertEqual(self.files("local/demo/data"), {"results.db": "old results\n", "sub/key.pem": "an invented key\n", "link": "sub/key.pem"})
        self.assertEqual(self.files("local/demo/config"), {"demo.yaml": "the settings\n"})
        self.assertEqual((self.mode("local/demo/data/results.db"), self.mode("local/demo/data/sub/key.pem")), (0o640, 0o600))
        self.assertEqual(self.owners["local/demo/config/demo.yaml.incoming"], (0, os.getuid()))
        self.assertEqual(self.owners["local/demo/data.incoming/results.db"], (os.getuid(), os.getuid()))
        self.assertEqual(self.files("old"), before)
        self.assertEqual((self.mode("old/var"), self.mode("old/etc/demo.yaml"), self.owners["old/var"]), (0o700, 0o600, (0, 0)))
        self.assertEqual(self.machine.homes["demo"], {"home": str(self.root / "local/demo/data"), "uid": self.entry["uid"], "gid": self.entry["uid"]})
        self.assertEqual(self.machine.done, ["stop demo.service"])  # its converge starts it, with the new quadlet
        self.assertEqual(self.run_it("needed", "demo")[0], 0)
        self.assertEqual(self.run_it("in", "demo"), (0, "demo has moved already\n"))

    def test_a_preview_changes_nothing(self):
        before = self.everything()
        code, said = self.run_it("in", "demo", "--check")
        self.assertEqual((code, said.count("would: copy"), self.machine.done), (0, 2, []))
        self.assertEqual(self.everything(), before)

    def test_a_copy_that_differs_changes_nothing_and_the_service_runs_again(self):
        def spoil(source, target):
            copy(source, target)
            if source.endswith("var"):
                Path(target, "results.db").write_text("cut o")
        copy, before = PM.copy, self.files("old")
        with mock.patch.object(PM, "copy", spoil):
            code, said = self.run_it("in", "demo")
        self.assertEqual(code, 1)
        self.assertIn("is not the same as", said)
        self.assertEqual((self.files("local"), self.files("old"), self.mode("old/var")), ({}, before, 0o755))
        self.assertEqual(self.machine.done, ["stop demo.service", "start demo.service"])
        self.assertEqual(self.run_it("needed", "demo")[0], PM.NEEDED)
        self.assertEqual(self.run_it("in", "demo")[0], 0)
        self.assertEqual(len(self.files("local/demo/data")), 3)

    def test_what_a_copy_would_get_wrong(self):
        import socket
        for make, undo, why in (
                (lambda: (self.root / "old/var/x").symlink_to(self.root / "old/var/sub"), lambda: (self.root / "old/var/x").unlink(), "a link with the full path"),
                (lambda: (self.root / "old/var/x").symlink_to("../etc/demo.yaml"), lambda: (self.root / "old/var/x").unlink(), "outside the folder that moves"),
                (lambda: ((self.root / "old/var").rename(self.root / "big"), (self.root / "old/var").symlink_to(self.root / "big")),
                 lambda: ((self.root / "old/var").unlink(), (self.root / "big").rename(self.root / "old/var")), "is a link, or in one"),
                (lambda: self.settings(parts={"config": "pods", "data": "local"}), self.settings, "belongs on network storage")):
            with self.subTest(why=why):
                make()
                before = self.everything()
                for check in ([], ["--check"]):
                    code, said = self.run_it("in", "demo", *check)
                    self.assertEqual(code, 1)
                    self.assertIn(why, said)
                self.assertEqual((self.everything(), self.machine.done), (before, []))
                undo()
        with socket.socket(socket.AF_UNIX) as unix:
            here = os.getcwd()
            os.chdir(self.root / "old/var")  # the path of a socket is short
            try:
                unix.bind("s")
            finally:
                os.chdir(here)
        self.assertIn("is a socket, a pipe or a device", self.run_it("in", "demo")[1])
        (self.root / "old/var/s").unlink()
        (self.root / "old/var/x").symlink_to("/etc/hostname")  # leads where it led
        self.assertEqual(self.run_it("in", "demo")[0], 0)

    def test_somebody_writes_while_it_copies(self):
        """After the comparison of the copy, and before the old folder is closed."""
        rename = os.rename

        def late(source, target):
            rename(source, target)
            if str(source).endswith("data.incoming"):
                self.after()
        for after, why in ((lambda: (self.root / "old/var/late").write_text("a late result\n"), "is not the same as"),
                           (lambda: self.machine.mounts.update(late=[str(self.root / "old/var")]), "late uses its files")):
            with self.subTest(why=why):
                self.after = after
                with mock.patch.object(PM.os, "rename", late):
                    code, said = self.run_it("in", "demo")
                self.assertEqual(code, 1)
                self.assertIn(why, said)
                self.assertEqual((self.files("local"), self.mode("old/var")), ({}, 0o755))
                self.assertEqual(self.run_it("needed", "demo")[0], PM.NEEDED)

    def test_nothing_is_open_for_a_moment(self):
        """Seen after each step: no file that is copied is open to others while its content arrives."""
        self.settings(uid=0)
        self.moves["files"] = [{"from": str(self.root / "old/var"), "to": "secrets/store/production"}, {"from": str(self.root / "old/etc/demo.yaml"), "to": "secrets/demo.env"}]
        self.settings(uid=0)
        (self.root / "old/var").chmod(0o700)
        opened, real, masks = [], open, []

        def spy(path, *arguments, **options):
            file = real(path, *arguments, **options)
            if "incoming" in str(path) and arguments[:1] == ("wb",):
                opened.append(stat.S_IMODE(os.fstat(file.fileno()).st_mode))
            return file
        mask = UMASK(0o022)
        try:
            with mock.patch.object(PM.os, "umask", lambda wanted: masks.append(wanted) or UMASK(wanted)), mock.patch("builtins.open", spy):
                self.assertEqual(self.run_it("in", "demo")[0], 0, self.said)
        finally:
            UMASK(mask)
        self.assertEqual(masks, [0o077])
        self.assertEqual(set(opened) - {0o600}, set())
        self.assertEqual((self.mode("local/demo/secrets/store"), self.mode("local/demo/secrets/demo.env")), (0o700, 0o600))
        self.assertEqual(self.owners["local/demo/secrets/demo.env.incoming"], (0, 0))

    def test_what_is_there_already_is_never_overwritten(self):
        (self.root / "local/demo/data/other").write_text("somebody's\n")
        code, said = self.run_it("in", "demo")
        self.assertEqual(code, 1)
        self.assertIn("has files already, and no move made them", said)
        self.assertEqual((self.files("local/demo/data"), self.machine.done), ({"other": "somebody's\n"}, []))

    def test_nothing_to_move(self):
        for name in ("old/etc/demo.yaml", "old/var"):
            PM.erase(self.root / name)
        self.assertEqual(self.run_it("needed", "demo")[0], 0)
        self.assertIn("nothing of demo in the old place", self.run_it("in", "demo")[1])
        self.assertIn("no entry gives other", self.run_it("in", "other")[1])


class JobTests(MoveCase):
    """A job that a timer starts, as the certificates' one."""

    def setUp(self):
        super().setUp()
        (self.root / "units/demo.timer").write_text("the timer\n")
        self.settings(timer=True, uid=0)
        self.machine = Machine(**{"demo.timer": "active"})

    def test_a_running_job_is_never_stopped(self):
        self.machine.states["demo.service"] = "activating"  # a oneshot unit at work
        before = self.everything()
        for check in ([], ["--check"]):
            code, said = self.run_it("in", "demo", *check)
            self.assertEqual(code, 1)
            self.assertIn("demo is running; wait", said)
        self.assertEqual(self.machine.done, ["stop demo.timer", "start demo.timer"])
        self.assertEqual(self.everything(), before)

    def test_a_container_that_a_playbook_started_counts_too(self):
        for mounted in ("old/var", "old/var/sub", "old"):
            with self.subTest(mounted=mounted):
                self.machine.mounts = {"by-a-playbook": [str(self.root / mounted)]}
                self.assertIn("by-a-playbook uses its files", self.run_it("in", "demo")[1])
        self.assertEqual(self.files("local"), {})
        self.assertNotIn("stop demo.service", self.machine.done)
        self.machine.mounts = {"another": [str(self.root / "older"), "named-volume"]}
        self.assertEqual(self.run_it("in", "demo")[0], 0)
        self.assertEqual(self.machine.states["demo.timer"], "inactive")  # until its converge has written the new units

    def test_the_part_that_it_writes_itself_keeps_its_modes(self):
        self.moves = {"files": [{"from": str(self.root / "old/var"), "to": "secrets/store/production"}, {"from": str(self.root / "old/etc/demo.yaml"), "to": "secrets/credentials"}]}
        self.settings(timer=True, uid=0)
        self.assertEqual(self.run_it("in", "demo")[0], 0)
        store = "local/demo/secrets/store/production"
        self.assertEqual((self.mode(f"{store}/sub/key.pem"), self.mode(f"{store}/results.db"), self.mode(store)), (0o600, 0o640, 0o755))
        self.assertEqual(self.mode("local/demo/secrets/credentials"), 0o600)


class MoveBackTests(MoveCase):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.run_it("in", "demo")[0], 0)
        # Its converge has written the new quadlet, and it has run since.
        (self.root / "quadlets/demo.container").write_text("Volume=/local/pods/demo/data:/data\n")
        (self.root / "local/demo/data/results.db").write_text("old and new results\n")
        (self.root / "local/demo/data/sub/new.pem").write_text("a new one\n")
        (self.root / "local/demo/data/sub/new.pem").chmod(0o600)
        self.machine.states["demo.service"] = "active"
        self.machine.done, self.owners = [], {}
        self.machine.systemctl = lambda *words: self.machine.done.append(" ".join(words))

    def test_todays_files_the_old_modes_and_the_old_quadlet(self):
        code, said = self.run_it("back", "demo")
        self.assertEqual(code, 0, said)
        self.assertEqual(self.files("old/var"), {"results.db": "old and new results\n", "sub/key.pem": "an invented key\n", "sub/new.pem": "a new one\n", "link": "sub/key.pem"})
        self.assertEqual((self.mode("old/var"), self.mode("old/var/results.db"), self.mode("old/var/sub/new.pem"), self.mode("old/etc/demo.yaml")), (0o755, 0o640, 0o600, 0o644))
        self.assertEqual(self.owners["old/var.incoming/sub/new.pem"], (os.getuid(), os.getgid()))
        self.assertIn("/old/var:/data", (self.root / "quadlets/demo.container").read_text())
        self.assertEqual(self.machine.homes["demo"], {"home": "/var/lib/demo", "uid": 987, "gid": 986})
        self.assertEqual(self.machine.done, ["stop demo.service", "daemon-reload", "start demo.service"])
        # What lay in the old place is aside, so that nobody starts with it, and the new one is aside, so that the next converge stops.
        self.assertEqual([path.name.split("-")[0] for path in sorted((self.root / "old").glob("var.*"))], ["var.before"])
        self.assertFalse((self.root / "local/demo/data").exists())
        self.assertEqual(self.run_it("needed", "demo")[0], PM.NEEDED)
        self.assertEqual(self.run_it("back", "demo")[0], 0)  # once more only starts it
        # And in once more, with what it has now.
        self.assertEqual(self.run_it("in", "demo")[0], 0)
        self.assertEqual(self.files("local/demo/data")["results.db"], "old and new results\n")

    def test_a_preview_changes_nothing(self):
        before = self.everything()
        self.assertEqual(self.run_it("back", "demo", "--check")[0], 0)
        self.assertEqual((self.everything(), self.machine.done), (before, []))


class WayBackNeedsTests(MoveCase):
    """What the way back reads and asks before anything moves; its preview the same."""

    def moved(self):
        self.assertEqual(self.run_it("in", "demo")[0], 0, self.said)
        (self.root / "local/demo/data/results.db").write_text("old and new results\n")
        self.machine.states["demo.service"] = "active"
        self.machine.done = []

    def refused(self, why):
        before = self.everything()
        for options in (("--check",), ()):
            code, said = self.run_it("back", "demo", *options)
            self.assertEqual(code, 1, said)
            self.assertIn(why, said)
            self.assertNotIn("would: bring", said)
        self.assertEqual((self.everything(), self.machine.done), (before, []))
        self.assertEqual(self.machine.states["demo.service"], "active")

    def test_its_old_number_is_somebody_elses_now(self):
        self.moved()
        self.machine.others = {987: "postgres"}
        self.refused("the account postgres has the number 987 now, which demo had before its move. Give that one another number, then try again")
        self.machine.others = {}
        self.assertEqual(self.run_it("back", "demo")[0], 0, self.said)

    def test_the_account_is_gone(self):
        self.moved()
        del self.machine.homes["demo"]
        self.refused("the account demo is gone from this host")

    def test_a_record_that_lacks_something(self):
        for name in ("quadlet", "files", "sums"):
            with self.subTest(name=name):
                PM.erase(self.root)
                self.root.mkdir()
                self.make()
                self.moved()
                self.record(lambda found, name=name: found.pop(name))
                self.refused("says nothing of")

    def test_the_copy_of_its_data_stops_and_stays_off(self):
        self.moves["helpers"] = ["demo-copy"]
        self.settings()
        self.moved()
        (self.root / "units/demo-copy.timer").write_text("[Timer]\n")
        self.machine.states.update({"demo-copy.timer": "active", "demo-copy.service": "activating"})
        self.assertEqual(self.run_it("back", "demo", "--check")[0], 0)
        self.assertEqual(self.machine.done, [])
        self.assertEqual(self.run_it("back", "demo")[0], 0, self.said)
        self.assertEqual(self.machine.done, ["stop demo.service", "stop demo-copy.timer", "stop demo-copy.service", "disable demo-copy.timer", "daemon-reload", "start demo.service"])
        self.assertEqual(self.machine.states["demo-copy.timer"], "inactive")

    def test_a_way_back_that_fails_starts_the_copys_timer_again(self):
        self.moves["helpers"] = ["demo-copy"]
        self.settings()
        self.moved()
        self.machine.states["demo-copy.timer"] = "active"
        with mock.patch.object(PM, "compare", side_effect=PM.Refused("an invented difference")):
            self.assertEqual(self.run_it("back", "demo")[0], 1)
        self.assertEqual((self.machine.states["demo-copy.timer"], self.machine.states["demo.service"]), ("active", "active"))


class MayStartTests(WayBackNeedsTests):
    """Nothing starts from the old place after a move, whoever asks."""

    def asks(self):
        code, said = self.run_it("may-start", "demo")
        self.assertIn(code, (0, PM.NEEDED), said)
        return code == 0, said

    def test_from_before_the_move_to_after_the_way_back(self):
        self.moves["converge"] = "make demo-converge"
        self.settings()
        self.assertEqual(self.run_it("needed", "demo")[0], PM.NEEDED)
        self.assertEqual(self.asks(), (True, ""))  # it runs in the old place as ever
        self.assertEqual(self.run_it("in", "demo")[0], 0, self.said)
        may, said = self.asks()
        self.assertFalse(may)
        self.assertIn(f"its files have moved, and {self.root}/quadlets/demo.container still names the old place. Its converge comes first: make demo-converge", said)
        old = (self.root / "quadlets/demo.container").read_text()
        (self.root / "quadlets/demo.container").write_text(f"Volume={self.root}/local/demo/data:/data\n")  # its converge
        self.assertEqual(self.asks(), (True, ""))
        (self.root / "quadlets/demo.container.d").mkdir()
        (self.root / "quadlets/demo.container.d/more.conf").write_text(old)
        self.assertFalse(self.asks()[0])
        (self.root / "quadlets/demo.container.d/more.conf").rename(self.root / "quadlets/other.container")  # not this service's
        self.assertTrue(self.asks()[0])
        self.assertEqual(self.run_it("back", "demo")[0], 0, self.said)
        self.assertEqual(self.asks(), (True, ""))

    def test_a_move_that_fails_may_start_it_again(self):
        starts = []
        real = self.machine.systemctl

        def systemctl(verb, *units):
            starts.append((verb, self.asks()[0]))
            real(verb, *units)
        with mock.patch.object(self.machine, "systemctl", systemctl), mock.patch.object(PM, "compare", side_effect=PM.Refused("an invented difference")):
            self.assertEqual(self.run_it("in", "demo")[0], 1)
        self.assertEqual(starts, [("stop", False), ("start", True)])  # from the stop on nobody starts it, and then the program itself does
        self.assertEqual((self.record()["phase"], self.asks()[0]), ("copying", True))

    def test_a_way_back_starts_it_and_one_that_was_cut_off_does_not(self):
        self.moved()
        starts = []
        real = self.machine.systemctl

        def systemctl(verb, *units):
            starts.append((verb, self.asks()[0]))
            real(verb, *units)
        with mock.patch.object(self.machine, "systemctl", systemctl):
            self.assertEqual(self.run_it("back", "demo")[0], 0)
        self.assertEqual((starts[0], starts[-1]), (("stop", False), ("start", True)))
        self.record(lambda found: found.update(phase="returning"))
        may, said = self.asks()
        self.assertFalse(may)
        self.assertIn("make pod-move-back SERVICE=demo", said)

    def test_a_second_command_beside_a_move_changes_nothing_of_the_answer(self):
        for command in ("in", "back"):
            for beside in (("in",), ("in", "--check"), ("back",), ("back", "--check"), ("proven",), ("remove",), ("remove", "--check"), ("needed",)):
                with self.subTest(command=command, beside=beside):
                    PM.erase(self.root)
                    self.root.mkdir()
                    self.make()
                    self.moves["proof"] = {"is": "a new file", "new_file_in": "data"}
                    self.settings()
                    if command == "back":
                        self.moved()
                    seen, real = [], PM.copy

                    def copy(source, target):
                        if not seen:
                            seen.append(self.asks()[0])
                            code, said = self.run_it(beside[0], "demo", *beside[1:])
                            if beside[0] != "needed":
                                self.assertEqual((code, "another move is going on" in said), (1, True), said)
                            seen.append(self.asks()[0])
                        real(source, target)
                    with mock.patch.object(PM, "copy", copy):
                        code, said = self.run_it(command, "demo")
                    self.assertEqual(code, 0, said)
                    self.assertEqual(seen, [False, False])
                    self.assertEqual((self.root / "lock").read_text(), "")

    def test_the_name_that_a_killed_move_left_goes_with_the_next_command(self):
        (self.root / "lock").write_text("demo")
        real, seen = PM.Move.move_in, []

        def move_in(move):
            seen.append(self.asks()[0])  # a preview holds the lock, and moves nothing
            return real(move)
        with mock.patch.object(PM.Move, "move_in", move_in):
            self.assertEqual(self.run_it("in", "demo", "--check")[0], 0, self.said)
        self.assertEqual(seen, [True])

    def test_a_record_that_cannot_be_read_is_named(self):
        self.moved()
        path, before = self.root / "records/demo.json", self.files("old")
        for text in ("", "{", "[]", "null", '{"phase": "done"}', "\udcff".encode(errors="surrogateescape").decode("latin-1")):
            with self.subTest(text=text):
                path.write_text(text)
                for command in ("may-start", "needed", "in", "back", "remove"):
                    code, said = self.run_it(command, "demo")
                    self.assertEqual(code, 1)
                    self.assertIn(f"{path}, the record of its move, can't be read", said)
                    self.assertNotIn("Traceback", said)
                self.assertEqual((path.read_text(), self.files("old")), (text, before))

    def test_a_name_in_the_lock_alone_is_no_move(self):
        for text in ("demo", "other", ""):  # left by one that was killed
            (self.root / "lock").write_text(text)
            self.assertTrue(self.asks()[0], text)
        with open(self.root / "lock", "w") as lock:
            PM.fcntl.flock(lock, PM.fcntl.LOCK_EX)
            (self.root / "lock").write_text("other")
            self.assertTrue(self.asks()[0])
            (self.root / "lock").write_text("demo")
            self.assertIn("being moved at this moment", self.asks()[1])


OLDER = "8661e3452e202e366b8e2c3d9132ae46ab49f4c0"  # the program before this one, whose records are on hosts


def older_program():
    done = subprocess.run(["git", "-c", f"safe.directory={ROOT}", "show", f"{OLDER}:{PROGRAM.relative_to(ROOT)}"], cwd=ROOT, capture_output=True, text=True, check=False)
    return done.stdout if done.returncode == 0 else ""  # a shallow checkout doesn't have it


@unittest.skipUnless(older_program(), f"needs the history back to {OLDER[:8]}")
class OlderRecordTests(WayBackNeedsTests):
    """A service that the program before this one has moved. It noted the account's home, and changed no number."""

    def setUp(self):
        super().setUp()
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "older"
        path.write_text(older_program())
        loader = importlib.machinery.SourceFileLoader("pod_layout_move_older", str(path))
        self.older = importlib.util.module_from_spec(importlib.util.spec_from_loader("pod_layout_move_older", loader))
        with mock.patch.object(sys, "dont_write_bytecode", True):
            loader.exec_module(self.older)
        for name in ("SETTINGS", "RECORDS", "LOCK", "QUADLETS", "UNITS"):
            setattr(self.older, name, getattr(PM, name))
        self.older.LAYOUT = self.root / "local"

    def with_the_older(self, *arguments):
        with contextlib.redirect_stdout(io.StringIO()):
            return self.older.main([*arguments], self.machine)

    def moved(self):
        self.assertEqual(self.with_the_older("in", "demo"), 0)
        self.assertNotIn("account", self.record())
        (self.root / "local/demo/data/results.db").write_text("old and new results\n")
        self.machine.states["demo.service"] = "active"
        self.machine.done = []

    def test_the_way_back(self):
        self.moved()
        self.assertEqual(self.run_it("back", "demo", "--check")[0], 0, self.said)
        self.assertEqual(self.run_it("back", "demo")[0], 0, self.said)
        self.assertEqual(self.files("old/var")["results.db"], "old and new results\n")
        self.assertEqual(self.machine.homes["demo"], {"home": "/var/lib/demo", "uid": 987, "gid": 986})
        self.assertEqual(self.machine.states["demo.service"], "active")

    def test_a_service_without_an_account_as_the_certificate_job(self):
        del self.moves["account"]
        self.settings()
        self.moved()
        self.assertIsNone(self.record()["home"])
        self.assertEqual(self.run_it("back", "demo", "--check")[0], 0, self.said)
        self.assertEqual(self.run_it("back", "demo")[0], 0, self.said)
        self.assertEqual(self.files("old/var")["results.db"], "old and new results\n")
        self.assertEqual(self.run_it("in", "demo")[0], 0, self.said)

    def test_what_it_left_half_done(self):
        """Cut off in the move, after the home was changed; and in the way back, after the first name."""
        with mock.patch.object(self.older, "set_as", side_effect=lambda *_: (_ for _ in ()).throw(OSError(5, "an invented error"))), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.with_the_older("in", "demo"), 1)
        self.record(lambda found: found.update(phase="copying"))
        self.assertEqual(self.run_it("in", "demo")[0], 0, self.said)
        self.assertEqual(self.record()["account"], {"home": "/var/lib/demo", "uid": 987, "gid": 986})
        self.assertEqual(self.run_it("back", "demo")[0], 0, self.said)
        self.assertEqual(self.machine.homes["demo"]["uid"], 987)

    def test_a_way_back_that_it_left_half_done(self):
        self.moved()
        count, rename = [0], os.rename

        def cut(source, target):
            count[0] += "moved" not in str(source) and "records" not in str(source)
            if count[0] == 2:
                raise OSError(5, "an invented error", "somewhere")
            rename(source, target)
        with mock.patch.object(self.older.os, "rename", cut), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.with_the_older("back", "demo"), 1)
        self.assertEqual(self.record()["phase"], "returning")
        self.assertEqual(self.run_it("back", "demo")[0], 0, self.said)
        self.assertEqual(self.files("old/var")["results.db"], "old and new results\n")
        self.assertEqual(self.machine.homes["demo"], {"home": "/var/lib/demo", "uid": 987, "gid": 986})


class RemoveTests(MoveBackTests):
    def test_todays_files_the_old_modes_and_the_old_quadlet(self):
        """Not here: this class is about what is deleted."""

    def test_a_preview_changes_nothing(self):
        before = self.everything()
        self.assertEqual(self.run_it("remove", "demo", "--check")[0], 0)
        self.assertEqual(self.everything(), before)

    def test_it_deletes_the_old_files_and_their_empty_folder(self):
        self.assertEqual(self.run_it("remove", "demo")[0], 0)
        self.assertEqual((self.files("old"), (self.root / "old/etc").exists()), ({}, False))
        self.assertEqual(self.files("local/demo/data")["results.db"], "old and new results\n")
        self.assertIn("gone already", self.run_it("remove", "demo")[1])
        self.assertIn("no way back", self.run_it("back", "demo")[1])

    def test_what_a_move_put_aside_or_left_behind_goes_too(self):
        self.assertEqual(self.run_it("back", "demo")[0], 0)
        self.assertEqual(self.run_it("in", "demo")[0], 0)
        (self.root / "quadlets/demo.container").write_text("Volume=/local/pods/demo/data:/data\n")  # its converge again
        self.machine.states["demo.service"] = "active"
        (self.root / "old/var.incoming").mkdir()
        code, said = self.run_it("remove", "demo")
        self.assertEqual(code, 0, said)
        for name in ("var.incoming", "var.before-", "data.back-", "demo.yaml.back-"):
            self.assertIn(name, said)
        self.assertEqual((self.files("old"), set(self.files("local"))), ({}, {f"demo/{name}" for name in ("config/demo.yaml", "data/results.db", "data/link", "data/sub/key.pem", "data/sub/new.pem")}))

    def test_a_file_that_it_does_not_know_stays(self):
        (self.root / "old/var/sub/later").write_text("whose?\n")
        code, said = self.run_it("remove", "demo")
        self.assertEqual(code, 0)
        self.assertIn(f"left, because it isn't known: {self.root}/old/var/sub/later", said)
        self.assertEqual(self.files("old"), {"var/sub/later": "whose?\n"})

    def test_a_file_that_changed_after_the_move_stays(self):
        (self.root / "old/var/results.db").write_text("somebody went on here\n")
        code, said = self.run_it("remove", "demo")
        self.assertEqual(code, 0)
        self.assertIn(f"left, because it has changed since the move: {self.root}/old/var/results.db", said)
        self.assertEqual(self.files("old"), {"var/results.db": "somebody went on here\n"})
        self.assertIn("no way back any more", self.run_it("back", "demo")[1])
        (self.root / "old/var/results.db").unlink()
        self.assertEqual(self.run_it("remove", "demo")[0], 0)
        self.assertIn("gone already", self.run_it("remove", "demo")[1])

    def test_what_was_put_aside_in_a_part_that_the_service_mounts_goes_too(self):
        self.assertEqual(self.run_it("back", "demo")[0], 0)
        self.assertEqual(self.run_it("in", "demo")[0], 0)
        self.assertEqual(len(list((self.root / "local/demo/config").glob("demo.yaml.back-*"))), 1)
        self.machine.states["demo.service"] = "active"
        (self.root / "quadlets/demo.container").write_text(f"Volume={self.root}/local/demo/data:/data\n")  # as its converge writes it
        parts = [str(self.root / "local/demo/config"), str(self.root / "local/demo/data")]
        [aside] = (self.root / "local/demo/config").glob("demo.yaml.back-*")
        self.machine.mounts = {"demo": parts, "other": [str(aside)]}
        self.assertIn("other still uses the old place", self.run_it("remove", "demo")[1])
        self.machine.mounts = {"demo": parts}
        code, said = self.run_it("remove", "demo")
        self.assertEqual(code, 0, said)
        self.assertEqual(list((self.root / "local/demo/config").glob("*.back-*")), [])
        self.assertEqual(self.files("local/demo/config"), {"demo.yaml": "the settings\n"})

    def test_a_job_needs_a_good_run_and_its_own_proof(self):
        self.settings(timer=True)
        self.machine.ended_well = False
        before = self.everything()
        self.assertIn("hasn't ended well since its move", self.run_it("remove", "demo")[1])
        self.machine.ended_well = True
        self.moves["proof"] = {"is": "a renewal from the new place is installed", "new_file_in": "data"}
        self.settings(timer=True)
        self.assertIn("not yet: a renewal from the new place is installed", self.run_it("remove", "demo")[1])
        (self.root / "local/demo/data/sub/new.pem").unlink()
        self.assertIn("not yet: a renewal", self.run_it("proven", "demo")[1])  # nothing new was made there
        (self.root / "local/demo/data/sub/new.pem").write_text("a new one\n")
        (self.root / "local/demo/data/sub/new.pem").chmod(0o600)
        self.assertEqual({name: value for name, value in self.everything().items() if name.startswith("old/")}, {name: value for name, value in before.items() if name.startswith("old/")})
        self.moves["proof"]["new_file_in"] = "data/archive"  # something new, but not what the proof asks for
        self.settings(timer=True)
        self.assertIn("not yet: a renewal", self.run_it("proven", "demo")[1])
        self.moves["proof"]["new_file_in"] = "da[t]a/sub"
        self.settings(timer=True)
        self.assertEqual(self.run_it("proven", "demo", "--check")[0], 0)  # only says it
        self.assertIn("not yet: a renewal", self.run_it("remove", "demo")[1])
        # A new folder with its file, as for the first certificate of a new name, shows nothing about what was moved.
        self.moves["proof"]["new_file_in"] = "data"
        self.settings(timer=True)
        (self.root / "local/demo/data/sub/new.pem").rename(self.root / "local/demo/data/kept.pem")
        for folder in ("other", "sub/deeper"):
            (self.root / "local/demo/data" / folder).mkdir()
            (self.root / "local/demo/data" / folder / "first.pem").write_text("the first of a new name\n")
        (self.root / "local/demo/data/kept.pem").rename(self.root / "local/demo/data/other/second.pem")
        self.assertIn("not yet: a renewal", self.run_it("proven", "demo")[1])
        # An older program took that for a proof. Its note opens nothing, and doesn't keep the right one out.
        path = self.root / "records/demo.json"
        record = {key: value for key, value in json.loads(path.read_text()).items() if key != "proven_by"}
        path.write_text(json.dumps({**record, "proven": "2026-12-29 09:00:00 +0000"}))
        self.assertIn("not yet: a renewal", self.run_it("remove", "demo")[1])
        self.assertIn("not yet: a renewal", self.run_it("proven", "demo")[1])
        (self.root / "local/demo/data/other/second.pem").rename(self.root / "local/demo/data/sub/new.pem")
        self.assertEqual(self.run_it("proven", "demo")[0], 0)
        self.assertIn("noted already", self.run_it("proven", "demo", "--check")[1])
        self.assertEqual(self.run_it("remove", "demo")[0], 0)
        self.assertIn("are deleted", self.run_it("proven", "demo")[1])
        self.assertEqual(self.files("old"), {})

    def test_what_refuses(self):
        cases = ((lambda: self.machine.mounts.update(other=[str(self.root / "old/var")]), "other still uses the old place"),
                 (lambda: self.machine.mounts.clear() or (self.root / "units/x.service").write_text(f"ExecStart=/bin/x {self.root}/old/var/sub\n"), "x.service still names the old place"),
                 *((lambda line=line: (self.root / "units/x.service").unlink(missing_ok=True) or (self.root / "quadlets/other.container").write_text("[Container]\n" + line.format(old=self.root / "old")),
                    "other.container still names the old place")
                   for line in ("Mount=type=bind,source={old}/var,target=/x", 'Volume="{old}/var":/x', "Volume={old}:/x", "Mount=type=bind,src={old},dst=/x", "PodmanArgs=-v {old}:/x",
                                "EnvironmentFile={old}/etc/demo.yaml", "# in a comment, at the end: {old}/var")),
                 (lambda: (self.root / "quadlets/other.container").write_text(f"[Container]\nVolume={self.root}/older:/x\nVolume=/x:{self.root}/old\n") and self.machine.mounts.update(above=[str(self.root)]),
                  "above still uses the old place"),
                 (lambda: self.machine.mounts.clear() or self.machine.states.update({"demo.service": "failed"}), "doesn't run, so the new place isn't proven"),
                 (lambda: self.machine.states.update({"demo.service": "active"}) or PM.shutil.rmtree(self.root / "local/demo/data"), "is empty or gone, and demo had moved there"),
                 (lambda: (self.root / "local/demo/data").mkdir(), "is empty or gone, and demo had moved there"))
        before = self.files("old")
        for change, why in cases:
            with self.subTest(why=why):
                change()
                code, said = self.run_it("remove", "demo")
                self.assertEqual(code, 1)
                self.assertIn(why, said)
                self.assertEqual(self.files("old"), before)


class SettingsTests(MoveCase):
    """`settings: true`: what a converge writes for one place, as the number of the account in a program's settings."""

    def test_the_way_back_takes_the_old_ones_and_todays_data(self):
        self.moves["files"][0]["settings"] = True
        self.settings()
        (self.root / "old/etc/demo.yaml").chmod(0o644)
        self.assertEqual(self.run_it("in", "demo")[0], 0)
        (self.root / "local/demo/config/demo.yaml").write_text("the settings of the new place\n")
        (self.root / "local/demo/data/results.db").write_text("old and new results\n")
        self.assertIn("take " + str(self.root / "old/etc/demo.yaml") + " as it was", self.run_it("back", "demo", "--check")[1])
        self.assertEqual(self.run_it("back", "demo")[0], 0, self.said)
        self.assertEqual(self.files("old/etc"), {"demo.yaml": "the settings\n"})  # and no copy beside it
        self.assertEqual(self.mode("old/etc/demo.yaml"), 0o644)
        self.assertEqual(self.files("old/var")["results.db"], "old and new results\n")
        [aside] = (self.root / "local/demo/config").iterdir()
        self.assertEqual((aside.name.split("-")[0], aside.read_text()), ("demo.yaml.back", "the settings of the new place\n"))
        self.assertEqual(self.run_it("needed", "demo")[0], PM.NEEDED)
        # In again, and the old ones and what was put aside can go.
        self.assertEqual(self.run_it("in", "demo")[0], 0, self.said)
        (self.root / "quadlets/demo.container").write_text("Volume=/local/pods/demo/data:/data\n")
        self.machine.states["demo.service"] = "active"
        self.assertEqual(self.run_it("remove", "demo")[0], 0, self.said)
        self.assertEqual(self.files("local/demo/config"), {"demo.yaml": "the settings\n"})


class CutTests(MoveCase):
    """Every step of each command, cut as by a kill in a process of its own, or ended by an error."""

    STEPS = [(PM.os, "rename"), (PM.os, "rmdir"), (PM.os, "unlink"), (PM.os, "sync"), (PM.os, "chmod"), (PM, "copy"), (PM, "erase"), (PM, "write_whole"), (PM.Move, "save")]
    TODAY = {"results.db": "old and new results\n", "sub/key.pem": "an invented key\n", "sub/new.pem": "a new one\n", "link": "sub/key.pem"}

    def moved_and_used(self):
        self.assertEqual(self.run_it("in", "demo")[0], 0, self.said)
        (self.root / "quadlets/demo.container").write_text("Volume=/local/pods/demo/data:/data\n")
        (self.root / "local/demo/data/results.db").write_text("old and new results\n")
        (self.root / "local/demo/data/sub/new.pem").write_text("a new one\n")
        self.machine.states["demo.service"] = "active"

    def back_and_in_again(self):
        self.moved_and_used()
        self.assertEqual(self.run_it("back", "demo")[0], 0, self.said)
        self.assertEqual(self.run_it("in", "demo")[0], 0, self.said)
        (self.root / "quadlets/demo.container").write_text("Volume=/local/pods/demo/data:/data\n")
        self.machine.states["demo.service"] = "active"

    def cut(self, command, step, after, kill):
        """Runs a command up to this step; whether there was one. `after`: the step itself is still done."""
        count = [0]

        def wrap(real):
            def stop():
                if kill:
                    os._exit(9)
                raise OSError(5, "an invented error", "somewhere")

            def wrapped(*arguments, **options):
                count[0] += 1
                mine = count[0] == step
                if mine and not after:
                    stop()
                done = real(*arguments, **options)
                if mine:
                    stop()
                return done
            return wrapped
        patches = [mock.patch.object(owner, name, wrap(getattr(owner, name))) for owner, name in self.STEPS]
        if not kill:
            with contextlib.ExitStack() as stack:
                for patch in patches:
                    stack.enter_context(patch)
                self.run_it(command, "demo")
            return count[0] >= step
        child = os.fork()
        if child == 0:
            try:
                for patch in patches:
                    patch.start()
                with open(os.devnull, "w") as nowhere, contextlib.redirect_stdout(nowhere), contextlib.redirect_stderr(nowhere):
                    PM.main([command, "demo"], self.machine)
            finally:
                os._exit(0)
        return os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 9

    def every_cut(self, command, prepare, look):
        for kill in (True, False):
            for after in (False, True):
                step = 0
                while True:
                    step += 1
                    PM.erase(self.root)
                    self.root.mkdir()
                    self.make()
                    prepare()
                    if not self.cut(command, step, after, kill):
                        break
                    with self.subTest(command=command, step=step, after=after, kill=kill):
                        look()
                self.assertGreater(step, 12, "that was not every step")

    def new_is_whole(self, wanted):
        return self.files("local/demo/data") == wanted and "demo.yaml" in self.files("local/demo/config")

    def test_the_move_in(self):
        first = {"results.db": "old results\n", "sub/key.pem": "an invented key\n", "link": "sub/key.pem"}
        halves = []

        def look():
            stops = self.run_it("needed", "demo")[0] == PM.NEEDED
            self.assertTrue(stops or self.new_is_whole(first), "a converge would start with less than everything")
            # Its unit still names the old place. It may start there until all of it has moved, also beside half a copy.
            self.assertEqual(self.run_it("may-start", "demo")[0], 0 if stops else PM.NEEDED, self.said)
            halves.append(stops and any(self.files("local/demo").values()))
            self.assertEqual(self.files("old/var"), first)
            self.assertEqual(self.run_it("in", "demo")[0], 0, self.said)
            self.assertTrue(self.new_is_whole(first))
            self.assertEqual(self.run_it("back", "demo")[0], 0, self.said)
            self.assertEqual((self.files("old/var"), self.mode("old/var"), self.mode("old/etc/demo.yaml")), (first, 0o755, 0o644))
        self.every_cut("in", lambda: None, look)
        self.assertIn(True, halves, "no cut left half a copy")

    def test_the_way_back(self):
        def look():
            before = self.everything()
            stops = self.run_it("needed", "demo")[0] == PM.NEEDED
            self.assertTrue(stops or self.new_is_whole(self.TODAY), "a converge would start with less than everything")
            may = self.run_it("may-start", "demo")[0] == 0
            self.assertEqual(may, self.record()["phase"] != "returning")
            if may:  # the place that its unit names has everything
                old = "/old/var:/data" in (self.root / "quadlets/demo.container").read_text()
                self.assertTrue(self.files("old/var") == self.TODAY if old else self.new_is_whole(self.TODAY))
            if json.loads((self.root / "records/demo.json").read_text())["phase"] == "returning":
                for command in ("in", "remove"):
                    self.assertEqual(self.run_it(command, "demo")[0], 1)
                    self.assertIn("finish it first: make pod-move-back", self.said)
                self.assertEqual(self.everything(), before)
                (self.root / "local/demo/data").mkdir(exist_ok=True)  # as the role makes it at the next converge
            self.assertEqual(self.run_it("back", "demo")[0], 0, self.said)
            self.assertEqual(self.files("old/var"), self.TODAY)
            self.assertEqual((self.mode("old/var"), self.mode("old/var/results.db"), self.mode("old/etc/demo.yaml")), (0o755, 0o640, 0o644))
            self.assertIn("/old/var:/data", (self.root / "quadlets/demo.container").read_text())
            self.assertEqual(self.mode("quadlets/demo.container"), 0o644)
            self.assertEqual(self.run_it("needed", "demo")[0], PM.NEEDED)
            self.assertEqual([name for name in self.everything() if name.endswith(".incoming")], [])
        self.every_cut("back", self.moved_and_used, look)

    def test_the_removal(self):
        def look():
            self.assertTrue(self.new_is_whole(self.TODAY))
            self.assertEqual(self.run_it("needed", "demo")[0], 0)
            self.assertEqual(self.run_it("may-start", "demo")[0], 0, self.said)
            code, said = self.run_it("remove", "demo")
            self.assertTrue(code == 0 or "gone already" in said, said)
            self.assertEqual(self.files("old"), {})
            self.assertEqual([name for name in self.everything() if ".back-" in name or ".before-" in name], [])
            self.assertTrue(self.new_is_whole(self.TODAY))
        self.every_cut("remove", self.back_and_in_again, look)


class SettingsCutTests(CutTests):
    """The way back once more, with settings that stay as they were."""

    test_the_move_in = test_the_removal = None

    def make(self):
        super().make()
        self.moves["files"][0]["settings"] = True
        self.settings()


class RunnerTests(unittest.TestCase):
    """The playbook runner: no entry in the layout, two Git checkouts, a key, and a program that lets no run start meanwhile."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name, path in (("SETTINGS", "pod-layout.json"), ("OWN", "own"), ("RECORDS", "records"), ("LOCK", "lock"), ("QUADLETS", "quadlets"), ("UNITS", "units")):
            self.enterContext(mock.patch.object(PM, name, self.root / path))
        self.enterContext(mock.patch.object(PM.os, "chown", lambda *_, **__: None))
        self.enterContext(mock.patch.object(PM.os, "umask", lambda mask: None))
        for folder in ("own", "units", "old/etc", "old/var", "bin", "local/playbook-runner/config", "local/playbook-runner/secrets"):
            (self.root / folder).mkdir(parents=True)
        for name in ("core", "config"):
            checkout = self.root / "old/var" / name
            checkout.mkdir()
            (checkout / "tool").write_text("#!/bin/sh\n")
            (checkout / "tool").chmod(0o755)
            (checkout / "text").write_text("text\n")
            for command in (("init", "-q"), ("add", "-A"), ("-c", "user.name=x", "-c", "user.email=x@example.net", "commit", "-qm", "x")):
                subprocess.run(["git", "-C", checkout, *command], check=True)
        (self.root / "old/etc/key").write_text("an invented key\n")
        (self.root / "old/etc/key").chmod(0o600)
        self.program = self.root / "bin/run-playbook"
        self.program.write_text(f'#!/bin/sh\n# the old one\n[ ! -e {self.root}/busy ] || {{ echo "another run is going on; one at a time" >&2; exit 64; }}\n'
                                f'case $1 in --hold) touch {self.root}/converging ;; --release) rm -f {self.root}/converging ;; esac\n')
        self.program.chmod(0o755)
        (self.root / "units/playbook-runner-image.timer").write_text("the timer\n")
        task = next(task for task in yaml.safe_load((ROOT / "orchestration/ansible/roles/playbook_runner/tasks/moved.yml").read_text()) if "vars" in task)
        text = json.dumps(task["vars"]["_described"]).replace("{{ inventory_hostname }}", "runner01").replace("{{ playbook_runner_local }}", str(self.root / "local"))
        for old, there in (("/var/lib/playbook-runner/converging", "converging"), ("/var/lib/playbook-runner", "old/var"), ("/etc/playbook-runner", "old/etc"), ("/usr/local/sbin", "bin")):
            text = text.replace(old, str(self.root / there))
        (self.root / "own/playbook-runner.json").write_text(text)
        self.machine = Machine(**{"playbook-runner-image.timer": "active"})

    def run_it(self, command, *more):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = PM.main([command, "playbook-runner", *more], self.machine)
        self.assertNotIn("invented key", out.getvalue())
        return code, out.getvalue()

    def clean(self, folder):
        return subprocess.run(["git", "-C", self.root / folder, "status", "--porcelain", "--ignored"], capture_output=True, text=True, check=True).stdout

    def test_there_and_back_and_there_again(self):
        new = self.root / "local/playbook-runner"
        code, said = self.run_it("needed")
        self.assertEqual(code, PM.NEEDED)
        self.assertIn("move them first: make pod-move-in SERVICE=playbook-runner", said)
        self.assertEqual(self.run_it("in", "--check")[0], 0)
        self.assertFalse((new / "secrets/key").exists() or (self.root / "converging").exists())
        for today in ("today's\n", "tomorrow's\n"):
            time.sleep(1.1)  # what is put aside has the second in its name
            code, said = self.run_it("in")
            self.assertEqual(code, 0, said)
            self.assertEqual((new / "secrets/key").read_text(), "an invented key\n")
            self.assertEqual([self.clean(f"local/playbook-runner/config/{name}") for name in ("core", "config")], ["", ""])  # a file is still executable
            self.assertEqual([stat.S_IMODE((new / name).stat().st_mode) for name in ("secrets/key", "config/core/tool", "config/core/text", "config/core")], [0o600, 0o700, 0o600, 0o700])
            self.assertTrue((self.root / "converging").exists())  # no run starts before the converge, which ends it
            self.assertEqual((self.run_it("needed")[0], self.machine.states["playbook-runner-image.timer"]), (0, "inactive"))
            (self.root / "converging").unlink()
            self.program.write_text("#!/bin/sh\n# the new one\n" + self.program.read_text().split("\n", 2)[2])
            (new / "config/core/text").write_text(today)
            subprocess.run(["git", "-C", new / "config/core", "-c", "user.name=x", "-c", "user.email=x@example.net", "commit", "-qam", "y"], check=True)
            code, said = self.run_it("back")
            self.assertEqual(code, 0, said)
            self.assertEqual(((self.root / "old/etc/key").read_text(), (self.root / "old/var/core/text").read_text(), self.clean("old/var/core")), ("an invented key\n", today, ""))
            self.assertIn("# the old one", self.program.read_text())
            self.assertEqual((stat.S_IMODE(self.program.stat().st_mode), stat.S_IMODE((self.root / "old/var/core/tool").stat().st_mode)), (0o755, 0o755))
            self.assertFalse((self.root / "converging").exists())
            self.assertEqual((self.run_it("needed")[0], self.machine.states["playbook-runner-image.timer"]), (PM.NEEDED, "active"))

    def test_a_run_that_goes_on_or_a_broken_converge_stops_it(self):
        (self.root / "busy").touch()
        code, said = self.run_it("in")
        self.assertEqual(code, 1)
        self.assertIn("another run is going on", said)
        self.assertEqual(self.machine.states["playbook-runner-image.timer"], "active")
        (self.root / "busy").unlink()
        self.machine.mounts = {"playbook-runner": [str(self.root / "old/var/core")]}
        self.assertIn("playbook-runner uses its files", self.run_it("in")[1])
        self.assertFalse((self.root / "converging").exists())  # runs may start again
        self.machine.mounts = {}
        (self.root / "converging").touch()
        for more in ((), ("--check",)):
            self.assertIn("a converge is going on, or one broke off", self.run_it("in", *more)[1])
        self.assertTrue((self.root / "converging").exists())
        self.assertFalse((self.root / "local/playbook-runner/secrets/key").exists())

    def test_one_that_was_cut_off_goes_on(self):
        with mock.patch.object(PM, "compare", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.run_it("in")
        self.assertFalse((self.root / "converging").exists())
        (self.root / "converging").touch()  # as after a kill
        self.assertEqual(self.run_it("in")[0], 0)
        self.assertTrue((self.root / "converging").exists())

    def killed(self, command, after):
        """The command, killed as by kill -9 once it has written its record or called another program so many times. Whether it got that far."""
        def counted(real):
            def work(*given, **more):
                found = real(*given, **more)
                count[0] += 1
                if count[0] == after:
                    os._exit(7)
                return found
            return work
        count, child = [0], os.fork()
        if not child:
            with mock.patch.object(PM, "run", counted(PM.run)), mock.patch.object(PM.Move, "save", counted(PM.Move.save)):
                self.run_it(command)
            os._exit(0)
        return os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 7

    def test_killed_at_any_step_the_same_command_goes_on(self):
        """Also between the moment when no run may start and the first record: nothing else ends that."""
        mark, key = self.root / "converging", self.root / "local/playbook-runner/secrets/key"
        seen = []
        for after in range(1, 30):
            with self.subTest(command="in", after=after):
                cut = self.killed("in", after)
                if cut:
                    seen.append(("in", json.loads((self.root / "records/playbook-runner.json").read_text()).get("phase"), mark.exists()))
                    code, said = self.run_it("in")
                    self.assertEqual(code, 0, said)
                self.assertEqual((key.read_text(), self.run_it("needed"), mark.exists()), ("an invented key\n", (0, ""), True))
            mark.unlink()  # its converge
            time.sleep(1.1)
            with self.subTest(command="back", after=after):
                back = self.killed("back", after)
                if back:
                    seen.append(("back", json.loads((self.root / "records/playbook-runner.json").read_text())["phase"], mark.exists()))
                    code, said = self.run_it("back")
                    self.assertEqual(code, 0, said)
                self.assertEqual(((self.root / "old/etc/key").read_text(), mark.exists(), self.run_it("needed")[0]), ("an invented key\n", False, PM.NEEDED))
            (self.root / "records/playbook-runner.json").unlink()  # each round begins as on a host that never moved
            time.sleep(1.1)
            if not cut and not back:
                break
        self.assertFalse(cut or back)
        for wanted in (("in", None, True), ("in", "copying", True), ("in", "done", True), ("back", "done", True), ("back", "returning", True), ("back", "back", True)):
            self.assertIn(wanted, seen)

    def test_a_way_back_that_was_killed_right_after_its_last_record(self):
        for command in ("back", "in"):
            self.assertEqual(self.run_it("in")[0], 0)
            (self.root / "converging").unlink()
            time.sleep(1.1)
            save, child = PM.Move.save, os.fork()
            if not child:
                with mock.patch.object(PM.Move, "save", lambda move, **changes: (save(move, **changes), changes.get("phase") == "back" and os._exit(7))):
                    self.run_it("back")
                os._exit(0)
            self.assertEqual((os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]), self.record()["phase"]), (7, "back"))
            code, said = self.run_it("needed")
            self.assertEqual((code, (self.root / "converging").exists()), (PM.NEEDED, True))
            self.assertIn("was cut off before it let anything start again; finish it: make pod-move-back SERVICE=playbook-runner. Or move in again: make pod-move-in", said)
            self.assertEqual(self.run_it(command)[0], 0)
            self.assertEqual((self.root / "converging").exists(), command == "in")
            self.assertEqual(self.run_it("needed")[0], PM.NEEDED if command == "back" else 0)
            time.sleep(1.1)

    def record(self):
        return json.loads((self.root / "records/playbook-runner.json").read_text())

    def test_a_refusal_after_a_kill_lets_the_runs_start_again(self):
        while not (self.root / "converging").exists():
            self.assertTrue(self.killed("in", 1 + len(list(self.root.glob("records/*.json")))))
        self.assertIsNone(self.record().get("phase"))
        self.machine.mounts = {"playbook-runner": [str(self.root / "old/var/core")]}
        self.assertIn("playbook-runner uses its files", self.run_it("in")[1])
        self.assertEqual(((self.root / "converging").exists(), self.record()["held"]), (False, False))
        (self.root / "converging").touch()  # a converge's own, from now on
        self.assertIn("a converge is going on, or one broke off", self.run_it("in")[1])

    def test_another_base_folder_after_the_move(self):
        self.assertEqual(self.run_it("in")[0], 0)
        settings = self.root / "own/playbook-runner.json"
        before = settings.read_text()
        settings.write_text(before.replace(str(self.root / "local"), "/srv/own"))
        words = f"the files of playbook-runner have moved to {self.root}/local/playbook-runner, and the settings name /srv/own for the local base folder now"
        self.assertEqual(self.run_it("needed")[0], PM.NEEDED)
        for command in ("needed", "in", "back", "remove"):
            self.assertIn(words, self.run_it(command)[1], command)
        settings.write_text(before)
        self.assertEqual(self.run_it("needed"), (0, ""))
        self.assertEqual(self.run_it("back")[0], 0)
        settings.write_text(before.replace(str(self.root / "local"), str(self.root / "own2")))  # everything is in the old place again: any base folder will do
        (self.root / "own2/playbook-runner/config").mkdir(parents=True)
        (self.root / "own2/playbook-runner/secrets").mkdir()
        self.assertEqual(self.run_it("in")[0], 0)
        self.assertTrue((self.root / "own2/playbook-runner/secrets/key").exists())

    def test_a_key_that_is_lost_after_the_move_is_named_and_not_made_anew(self):
        self.assertEqual(self.run_it("in")[0], 0)
        (self.root / "local/playbook-runner/secrets/key").unlink()
        code, said = self.run_it("needed")
        self.assertEqual(code, PM.NEEDED)
        self.assertIn("secrets/key is empty or gone, and playbook-runner had moved there", said)

    def test_a_new_host_and_one_with_a_layout_too(self):
        for name in ("old/etc/key", "old/var/core", "old/var/config"):
            PM.erase(self.root / name)
        self.assertEqual(self.run_it("needed"), (0, ""))
        (self.root / "pod-layout.json").write_text(json.dumps({"host": "runner01", "folders": {"local": "/x"}, "services": {"demo": {}}, "moves": {}}))
        self.assertEqual(self.run_it("needed"), (0, ""))
        out = io.StringIO()
        with contextlib.redirect_stderr(out):
            self.assertEqual(PM.main(["needed", "../own/playbook-runner"], self.machine), 1)
        self.assertIn("no entry gives", out.getvalue())


if __name__ == "__main__":
    unittest.main()
