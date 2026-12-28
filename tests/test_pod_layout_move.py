"""The program that moves an installation into the pod layout and back (role pod_layout), on invented files and an invented machine."""

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = ROOT / "orchestration/ansible/roles/pod_layout/files/pod-layout-move"


def load():
    loader = importlib.machinery.SourceFileLoader("pod_layout_move", str(PROGRAM))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("pod_layout_move", loader))
    with mock.patch.object(sys, "dont_write_bytecode", True):
        loader.exec_module(module)
    return module


PM = load()


class Machine:
    def __init__(self, **states):
        self.states, self.mounts, self.done, self.homes = states, {}, [], {"demo": "/var/lib/demo"}

    def state(self, unit):
        return self.states.get(unit, "inactive")

    def systemctl(self, verb, *units):
        self.done.append(" ".join((verb, *units)))
        for unit in units:
            self.states[unit] = {"start": "active", "stop": "inactive"}[verb]

    def containers(self, running):
        return self.mounts

    def home(self, account):
        return self.homes.get(account)

    def set_home(self, account, home):
        self.homes[account] = home


class MoveCase(unittest.TestCase):
    entry = {"name": "", "unit": "demo", "uid": os.getuid(), "note": False, "timer": False, "parts": {"config": "local", "secrets": "local", "data": "local"}}

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name, path in (("SETTINGS", "pod-layout.json"), ("RECORDS", "records"), ("LOCK", "lock"), ("LAYOUT", "local"), ("QUADLETS", "quadlets"), ("UNITS", "units")):
            self.enterContext(mock.patch.object(PM, name, self.root / path))
        # Not root in every checkout's CI: the owners are noted, the modes are real.
        self.owners = {}
        chown = lambda path, uid, gid, follow_symlinks=True: self.owners.__setitem__(os.path.relpath(path, self.root), (uid, gid))  # noqa: E731
        self.enterContext(mock.patch.object(PM.os, "chown", chown))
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
        (self.root / "pod-layout.json").write_text(json.dumps({"host": "app01", "shares": [], "services": {"demo": {**self.entry, **entry}}, "moves": {"demo": self.moves}}))

    def run_it(self, *arguments):
        """(exit code, what it said)"""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = PM.main([*arguments], self.machine)
        self.assertNotIn("invented key", out.getvalue())
        return code, out.getvalue()

    def files(self, folder):
        top = self.root / folder
        return {str(path.relative_to(top)): os.readlink(path) if path.is_symlink() else path.read_text() for path in sorted(top.rglob("*")) if path.is_symlink() or path.is_file()}

    def mode(self, path):
        return stat.S_IMODE((self.root / path).lstat().st_mode)

    def everything(self):
        return {str(path.relative_to(self.root)): (path.lstat().st_mode, os.readlink(path) if path.is_symlink() else path.read_bytes() if path.is_file() else b"")
                for path in sorted(self.root.rglob("*")) if path.name != "lock"}


class MoveInTests(MoveCase):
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
        self.assertEqual(self.machine.homes["demo"], str(self.root / "local/demo/data"))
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

    def test_a_run_that_was_cut_off_still_needs_the_move(self):
        """Killed after the first file has its name: no converge takes that for the whole, and the next run does all of it."""
        class Killed(BaseException):
            pass

        for after in (1, 2):
            with self.subTest(after=after):
                self.setUp()
                real, count = PM.os.rename, []

                def rename(source, target, real=real, count=count, after=after):
                    real(source, target)
                    if str(source).endswith(".incoming"):
                        count.append(target)
                        if len(count) == after:
                            raise Killed
                # A process that is killed doesn't clean up either.
                with mock.patch.object(PM.os, "rename", rename), mock.patch.object(PM, "erase", lambda path: None), self.assertRaises(Killed):
                    self.run_it("in", "demo")
                self.assertTrue(self.files("local"))
                self.assertEqual(self.run_it("needed", "demo")[0], PM.NEEDED)
                (self.root / "old/var").chmod(0o700)  # as if it had come to closing the first folder
                self.assertEqual(self.run_it("in", "demo")[0], 0)
                self.assertEqual(self.files("local/demo/data")["results.db"], "old results\n")
                record = json.loads((self.root / "records/demo.json").read_text())
                self.assertEqual(record["files"][str(self.root / "old/var")]["."][2], 0o755)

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
        self.assertEqual(self.machine.homes["demo"], "/var/lib/demo")
        self.assertEqual(self.machine.done, ["stop demo.service", "daemon-reload", "start demo.service"])
        # What lay in the old place is aside, so that nobody starts with it, and the new one is aside, so that the next converge stops.
        self.assertEqual([path.name.split("-")[0] for path in sorted((self.root / "old").glob("var.*"))], ["var.before"])
        self.assertFalse((self.root / "local/demo/data").exists())
        self.assertEqual(self.run_it("needed", "demo")[0], PM.NEEDED)
        self.assertIn("hasn't moved", self.run_it("back", "demo")[1])
        # And in once more, with what it has now.
        self.assertEqual(self.run_it("in", "demo")[0], 0)
        self.assertEqual(self.files("local/demo/data")["results.db"], "old and new results\n")

    def test_a_preview_changes_nothing(self):
        before = self.everything()
        self.assertEqual(self.run_it("back", "demo", "--check")[0], 0)
        self.assertEqual((self.everything(), self.machine.done), (before, []))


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

    def test_what_refuses(self):
        cases = ((lambda: self.machine.mounts.update(other=[str(self.root / "old/var")]), "other still uses the old place"),
                 (lambda: self.machine.mounts.clear() or (self.root / "units/x.service").write_text(f"ExecStart=/bin/x {self.root}/old/var/sub\n"), "x.service still names the old place"),
                 (lambda: (self.root / "units/x.service").unlink() or self.machine.states.update({"demo.service": "failed"}), "doesn't run, so the new place isn't proven"))
        before = self.files("old")
        for change, why in cases:
            with self.subTest(why=why):
                change()
                code, said = self.run_it("remove", "demo")
                self.assertEqual(code, 1)
                self.assertIn(why, said)
                self.assertEqual(self.files("old"), before)


if __name__ == "__main__":
    unittest.main()
