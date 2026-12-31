# check-fast: slow (64 s)
"""The role pod_layout: the program on the host (its start check, folders and notes) and what it is given."""

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "orchestration/ansible/roles/pod_layout"


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    with mock.patch.object(sys, "dont_write_bytecode", True):
        loader.exec_module(module)
    return module


PL = load("pod_layout_program", ROLE / "files/pod-layout")
FILTERS = load("pod_layout_filters", ROLE / "filter_plugins/pod_layout.py")
PL.PLACES.update(FILTERS.FOLDERS)  # as the settings on a host name them
SHARES = {"pods": {"server": "nas", "export": "/a"}, "scratch": {"server": "nas", "export": "/b"}}
LOCAL = {"local": {"data": {"reason": "runs-without-nas"}, "config": {"reason": "runs-without-nas"}}}


def entry(**fields):
    return {"name": "demo", "host": "app01", "dns_name": "demo.lab.example.net", "uid": 70501, "parts": ["config", "data"], **fields}


class Machine:
    """A host as the program sees it: what is mounted and answers, the note, the name, and what it held last."""

    def __init__(self, *entries, pods=True, scratch=True, note="app01", points_here=True, held=False, types=None, shares=SHARES, links=None):
        found = FILTERS.pod_layout_settings(list(entries), shares, "app01")
        self.name, self.services, self.shares = found["host"], found["services"], found["shares"]
        self.up, self.text, self.here, self.held, self.types = {"pods": pods, "scratch": scratch}, note, points_here, held, types or {}
        self.remembered, self.links, self.folder, self.moved = [], links or {}, True, ""

    def type_of(self, path):
        return self.types.get(path, "ext4")

    def leads_to(self, path):
        return self.links.get(path, path)

    def answers(self, place):
        return self.up[place]

    def mounts(self):
        return [(PL.PLACES[place], "nfs") for place, up in self.up.items() if up]

    def note(self, service):
        if isinstance(self.text, Exception):
            raise self.text
        return self.text

    def has_folder(self, service):
        return self.folder

    def wrong_place(self, service):
        return self.moved

    def points_here(self, name):
        return self.here

    def held_last(self, service):
        return self.held

    def held_without_a_note(self, service):
        return self.held == "no note"

    def remember(self, service, held, note=True):
        self.remembered.append((service, held))
        self.held = held if note else "no note"


class DecideTests(unittest.TestCase):
    """Each row of the specification's table, in its order."""

    def decide(self, services, **machine):
        return PL.decide(Machine(services, **machine), "demo")

    def test_a_part_that_cannot_run_from_the_storage(self):
        fields = entry(local={"data": {"reason": "cannot-run-from-nas", "proof": "x"}})
        self.assertTrue(self.decide(fields)[0])
        for kind in ("nfs", "nfs4", "cifs", ""):
            ok, again, why = self.decide(fields, types={"/local/pods/demo/data": kind})
            self.assertEqual((ok, again), (False, False), kind)  # also with a note that names this host
            self.assertIn("data/ can't run from network storage", why)

    def test_the_cache_has_to_be_there_whatever_the_note_says(self):
        fields = entry(parts=["config", "cache"], cache_max_gb=5)
        self.assertTrue(self.decide(fields)[0])
        self.assertEqual(self.decide(fields, scratch=False)[:2], (False, True))

    def test_the_note(self):
        self.assertEqual(self.decide(entry())[0], True)
        ok, again, why = self.decide(entry(), note="app02")
        self.assertEqual((ok, again, why), (False, False, "the note names app02"))
        # A host that was off while its service moved: the note counts, not what it held or where the name leads.
        self.assertFalse(self.decide(entry(**LOCAL), note="app02", held=True)[0])

    def test_a_missing_or_unreadable_note(self):
        for note in (None, ""):
            ok, again, why = self.decide(entry(), note=note)
            self.assertEqual((ok, again), (False, True))
            self.assertIn("Look whether another host runs it; if none does", why)
            self.assertIn("sudo pod-layout take demo", why)
        self.assertEqual(self.decide(entry(), note=PL.Silent("no answer"))[:2], (False, True))

    def test_what_a_person_does_about_a_note(self):
        """`status` and the refusal say the same as the converge."""
        said = PL.decide(Machine(entry(), note=PL.Refused("PermissionError: denied")), "demo")
        self.assertEqual(said[:2], (False, True))
        self.assertIn("(PermissionError: denied). In the share's folder on the storage server, look at the owner and the rights of demo/ and demo/holder, and whether another host runs", said[2])
        self.assertNotIn("rights", PL.decide(Machine(entry(), note=PL.Silent("no answer within 5 seconds")), "demo")[2])
        for held, folder, wanted in ((True, True, PL.NO_NOTE), (True, False, PL.GONE), (False, False, PL.NO_RECORD), ("no note", False, PL.NO_RECORD)):
            with self.subTest(held=held, folder=folder):
                machine = Machine(entry(), note=None, held=held)
                machine.folder = folder
                self.assertEqual(PL.decide(machine, "demo"), (False, True, wanted.format(service="demo", **PL.PLACES)))
        # One that starts without the storage reports the same.
        machine = Machine(entry(**LOCAL), note=None, held=True)
        machine.folder = False
        self.assertTrue(PL.decide(machine, "demo")[2].endswith("REPORT: " + PL.GONE.format(service="demo", **PL.PLACES)))

    def test_an_error_is_no_silence(self):
        with self.assertRaises(PL.Refused):
            PL.limited(lambda: Path("/proc/self/mem").read_bytes())
        with self.assertRaises(PL.Silent) as caught:
            PL.limited(lambda: time.sleep(30), 0.2)
        self.assertNotIsInstance(caught.exception, PL.Refused)

    def test_a_service_that_needs_nothing_from_the_storage_starts_without_its_note_and_says_so(self):
        """As if the storage were down (decided on 2026-12-26). One with files there stays refused."""
        local = entry(**LOCAL)
        copies = {**local, "parts": ["config", "data", "export"]}
        cached = {**local, "parts": ["config", "data", "cache"], "cache_max_gb": 1}
        for note in (None, "", PL.Silent("no answer within 5 seconds")):
            with self.subTest(note=note):
                for fields in (local, copies):
                    ok, _, why = self.decide(fields, note=note, held=True)
                    self.assertTrue(ok)
                    self.assertIn("REPORT: its note", why)
                self.assertTrue(self.decide({**local, "twice_is_harmless": True}, note=note, points_here=False)[0])
                self.assertEqual(self.decide(local, note=note, held=False)[:2], (False, True))
                self.assertEqual(self.decide(local, note=note, held=True, points_here=False)[:2], (False, True))
                for fields in (entry(), cached):
                    self.assertEqual(self.decide(fields, note=note, held=True)[:2], (False, True))
        self.assertFalse(self.decide(local, note="app02", held=True)[0])  # a note that names another host still counts

    def test_a_cache_alone_is_a_part_on_the_storage(self):
        cached = {**entry(**LOCAL), "parts": ["config", "data", "cache"], "cache_max_gb": 1}
        self.assertEqual(self.decide(cached, pods=False, held=True)[:2], (False, True))

    def test_without_the_storage(self):
        self.assertEqual(self.decide(entry(), pods=False, held=True)[:2], (False, True))  # it has parts there
        local = entry(**LOCAL)
        self.assertEqual(self.decide(local, pods=False, held=True)[0], True)
        more = {**local, "parts": ["config", "data", "export", "tmp"], "tmp_max_gb": 1}
        self.assertEqual(self.decide(more, pods=False, held=True)[0], True)
        self.assertEqual(self.decide(local, pods=False, held=False)[:2], (False, True))
        self.assertEqual(self.decide(local, pods=False, held=True, points_here=False)[:2], (False, True))
        self.assertEqual(self.decide({**local, "twice_is_harmless": True}, pods=False, points_here=False)[0], True)

    def test_a_service_without_an_entry_here(self):
        self.assertEqual(PL.decide(Machine(entry(host="app02")), "demo")[:2], (False, False))

    def test_it_remembers_what_the_note_said(self):
        for note, held in (("app01", True), ("app02", False)):
            machine = Machine(entry(), note=note)
            PL.decide(machine, "demo")
            self.assertEqual(machine.remembered, [("demo", held)])


class TryAgainTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(PL, "REFUSED", folder / "refused"))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def started(self, machine, **state):
        units = []
        now = {"LoadState": "loaded", "ActiveState": "inactive", "ExecMainStartTimestampMonotonic": "5", **state}
        PL.try_again(machine, lambda unit: now, units.append)
        return units

    def test_a_refused_one_starts_once_it_may(self):
        machine = Machine(entry(), pods=False)
        self.assertEqual(PL.may_start(machine, "demo"), 1)
        self.assertEqual(self.started(machine), ["vol-pods.mount"])
        machine.up["pods"] = True
        self.assertEqual(self.started(machine), ["demo.service"])
        self.assertEqual(PL.may_start(machine, "demo"), 0)
        self.assertEqual(self.started(machine), [])  # it ran, and somebody stopped it

    def test_a_start_that_failed_before_anybody_was_asked(self):
        machine = Machine(entry())
        PL.main(["failed", "demo"], machine)  # everything is mounted: it ended badly, or somebody stopped it
        self.assertEqual(self.started(machine), [])
        machine.up["pods"] = False
        PL.main(["failed", "demo"], machine)
        machine.up["pods"] = True
        self.assertEqual(self.started(machine), ["demo.service"])
        self.assertEqual(PL.main(["failed", "../demo"], machine), 0)  # no service of this host: nothing is written
        self.assertEqual([path.name for path in PL.REFUSED.iterdir()], ["demo"])

    def test_one_that_never_ran_since_the_start_of_the_machine(self):
        self.assertEqual(self.started(Machine(entry()), ExecMainStartTimestampMonotonic="0"), ["demo.service"])
        self.assertEqual(self.started(Machine(entry(), note="app02"), ExecMainStartTimestampMonotonic="0"), [])

    def test_a_running_a_masked_and_a_missing_one(self):
        for state in ({"ActiveState": "active"}, {"ActiveState": "activating"}, {"LoadState": "masked"}, {"LoadState": "not-found"}):
            self.assertEqual(self.started(Machine(entry()), ExecMainStartTimestampMonotonic="0", **state), [], state)

    def test_what_would_start_in_the_old_place_is_refused_and_not_tried_again(self):
        for machine in (Machine(entry()), Machine(entry(**LOCAL), shares={}), Machine(entry(**LOCAL), pods=False, held=True)):
            machine.moved = "its files have moved"
            self.assertEqual(PL.decide(machine, "demo"), (False, False, "its files have moved"))
            self.assertEqual(PL.may_start(machine, "demo"), 1)
            self.assertNotIn("demo.service", self.started(machine, ExecMainStartTimestampMonotonic="0"))
            machine.moved = ""
            self.assertEqual(self.started(machine, ExecMainStartTimestampMonotonic="0")[-1:], ["demo.service"])

    def test_an_update_that_is_cut_off_refuses_nothing(self):
        """The program that asks comes after the one that answers, so an older one is never asked what it doesn't know."""
        [task] = [task for task in yaml.safe_load((ROLE / "tasks/main.yml").read_text()) if task["name"].startswith("Install the programs")]
        self.assertEqual(task["loop"], ["pod-layout-move", "pod-layout"])

    def test_only_a_service_with_a_move_is_asked_about(self):
        program = Path(self.enterContext(tempfile.TemporaryDirectory())) / "move"
        host = PL.Host.__new__(PL.Host)
        host.moves = {"demo": {}}
        with mock.patch.object(PL, "MOVE", str(program)):
            self.assertEqual(host.wrong_place("other"), "")  # the program isn't even there
            for text, wanted in (("exit 0", ""), ("echo the reason; exit 3", "the reason"), ("echo a fault >&2; exit 1", "nobody can say whether its files have moved (a fault)")):
                program.write_text(f"#!/bin/sh\n{text}\n")
                program.chmod(0o755)
                self.assertEqual(host.wrong_place("demo"), wanted)

    def test_a_refusal_for_good_leaves_no_mark(self):
        machine = Machine(entry(), pods=False)
        PL.may_start(machine, "demo")
        machine.up["pods"], machine.text = True, "app02"
        PL.may_start(machine, "demo")
        self.assertEqual(self.started(machine), [])


@unittest.skipUnless(os.getuid() == 0, "needs root, to work as other accounts")
class ModeTests(unittest.TestCase):
    """The service's folder on a share, with real accounts: root is nobody there. Each mode by each note by each owner."""

    MODES, OURS, FOREIGN = (0o711, 0o755, 0o700, 0o311, 0o111, 0o000), 1501, 1502  # a container has no higher numbers than 65535
    NOTES = {"whole": {"holder": "app01\n"}, "empty": {"holder": ""}, "cut off": {".holder.app01.0a": "app"}, "missing": {}}

    def setUp(self):
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.top.chmod(0o755)
        self.enterContext(mock.patch.object(PL, "PLACES", {place: str(self.top / place) for place in PL.PLACES}))
        self.folder = self.top / "pods/demo"

    def as_nobody(self, work):
        def inside():
            os.setgroups([])
            os.setgid(1503)
            os.setuid(1503)
            return work()
        return PL.limited(inside)

    def start(self, mode, note, owner, held=True):
        for place in ("pods", "scratch", "local"):
            PL.shutil.rmtree(self.top / place, ignore_errors=True)
            (self.top / place).mkdir()
            (self.top / place).chmod(0o777)
        self.machine = Machine(entry(uid=self.OURS, parts=["config", "cache"], cache_max_gb=5), held=held)
        self.machine.note = lambda service: (lambda text: text if text is None else text.strip())(self.as_nobody(lambda: (self.folder / "holder").read_text()))
        self.machine.has_folder = lambda service: self.as_nobody(lambda: os.path.lexists(self.folder))
        self.folder.mkdir()
        for name, text in self.NOTES[note].items():
            (self.folder / name).write_text(text)
            os.chown(self.folder / name, owner, owner)
        os.chown(self.folder, owner, owner)
        self.folder.chmod(mode)

    def mode(self):
        return self.folder.stat().st_mode & 0o7777

    def run_it(self, work, *given):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            return work(self.machine, *given), out.getvalue(), err.getvalue()

    def test_our_own_folder(self):
        wrong = {"empty": PL.EMPTY, "cut off": PL.CUT_OFF, "missing": PL.CUT_OFF}
        for mode in self.MODES:
            for note in self.NOTES:
                with self.subTest(mode=oct(mode), note=note):
                    self.start(mode, note, self.OURS)
                    code, out, err = self.run_it(PL.folders, True)
                    self.assertEqual(self.mode(), mode)  # a preview changes nothing
                    self.assertNotIn("Permission", err)
                    self.assertEqual("mode" in out + err, mode != 0o711, out + err)
                    if mode & 0o100 and mode & 0o400:  # else the account itself can't see it before the mode is right
                        self.assertEqual(code, int(note != "whole"), err)
                    code, out, err = self.run_it(PL.folders, False)
                    self.assertNotIn("Permission", err)
                    self.assertEqual(self.mode(), 0o711)
                    if note != "whole":
                        self.assertEqual(code, 1)
                        self.assertIn(wrong[note].format(service="demo"), err)
                        self.assertEqual("mode was wrong" in err, mode != 0o711)
                        # What it says works, and then the converge is content.
                        code, _, err = self.run_it(PL.take, "demo")
                        self.assertEqual((code, err), (0, ""))
                        code, out, err = self.run_it(PL.folders, False)
                    self.assertEqual((code, err, (self.folder / "holder").read_text()), (0, "", "app01\n"))
                    self.assertEqual(sorted(path.name for path in self.folder.iterdir()), ["config", "holder"])
                    self.assertEqual(self.run_it(PL.folders, False), (0, "", ""))
                    self.assertTrue(PL.decide(self.machine, "demo")[0])

    def test_the_other_way_that_it_names(self):
        for mode in self.MODES:
            for note in ("cut off", "missing"):
                with self.subTest(mode=oct(mode), note=note):
                    self.start(mode, note, self.OURS)
                    self.assertIn("sudo pod-layout drop demo", self.run_it(PL.folders, False)[2])
                    stopped = lambda unit: {"ActiveState": "inactive"}  # noqa: E731
                    self.assertEqual(self.run_it(PL.drop, "demo", False, stopped)[0], 0)
                    self.assertFalse(self.folder.exists())

    def test_a_foreign_folder(self):
        for mode in self.MODES:
            for note in self.NOTES:
                for held in (True, False):
                    with self.subTest(mode=oct(mode), note=note, held=held):
                        self.start(mode, note, self.FOREIGN, held)
                        for check in (True, False):
                            code, out, err = self.run_it(PL.folders, check)
                            self.assertEqual((code, out), (1, ""))
                            self.assertIn(f"{self.folder} belongs to {self.FOREIGN}:{self.FOREIGN}, not {self.OURS}:{self.OURS}", err)
                        self.assertEqual((self.mode(), sorted(os.listdir(self.folder))), (mode, sorted(self.NOTES[note])))


@unittest.skipUnless(os.getuid() == os.getgid(), "needs an account whose group has the same number")
class FolderTests(unittest.TestCase):
    """As the account that runs the tests: its number stands for the service's."""

    def setUp(self):
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for place in ("pods", "scratch", "local"):
            (self.top / place).mkdir()
        self.enterContext(mock.patch.object(PL, "PLACES", {place: str(self.top / place) for place in PL.PLACES}))
        self.enterContext(mock.patch.object(PL, "as_account", lambda uid, work, seconds=20: PL.limited(work, seconds, missing_is_none=False)))
        self.machine = Machine(entry(parts=["config", "cache"], cache_max_gb=5))
        self.machine.services["demo"]["uid"] = os.getuid()

    def folders(self, check=False):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            return PL.folders(self.machine, check), out.getvalue(), err.getvalue()

    def test_the_first_time_and_the_second(self):
        code, out, _ = self.folders(check=True)
        self.assertEqual((code, list((self.top / "pods").iterdir())), (0, []))
        self.assertIn("would be made", out)
        code, out, err = self.folders()
        self.assertEqual(code, 0, err)
        self.assertEqual((self.top / "pods/demo/holder").read_text(), "app01\n")
        for path, mode in (("pods/demo", 0o711), ("pods/demo/holder", 0o644), ("pods/demo/config", 0o700),
                           ("scratch/demo", 0o711), ("scratch/demo/cache", 0o700)):
            self.assertEqual((self.top / path).stat().st_mode & 0o7777, mode, path)
        self.assertEqual(sorted(path.name for path in (self.top / "pods").iterdir()), ["demo"])
        self.assertEqual(self.folders(), (0, "", ""))

    def test_a_run_that_was_cut_off_before(self):
        left = self.top / "pods/.demo.new"
        left.mkdir()
        (left / ".holder.new").write_text("app")
        self.assertEqual(self.folders()[0], 0)
        self.assertEqual((left.exists(), (self.top / "pods/demo/holder").read_text()), (False, "app01\n"))

    def test_a_note_that_vanished_is_not_written_again(self):
        self.folders()
        note = self.top / "pods/demo/holder"
        note.unlink()
        code, _, err = self.folders()
        self.assertEqual((code, note.exists()), (1, False))
        self.assertIn("Look whether another host runs it", err)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(PL.take(self.machine, "demo"), 0)
        self.assertEqual(note.read_text(), "app01\n")

    def said(self, command, *more):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = PL.main([command, "demo", *more], self.machine)
        return code, out.getvalue()

    def as_on_the_share(self):
        """The machine sees the note and the folder that are really there."""
        note = self.top / "pods/demo/holder"
        self.machine.note = lambda service: note.read_text().strip() if note.exists() else None
        self.machine.has_folder = lambda service: note.parent.exists()
        self.enterContext(mock.patch.object(PL, "REFUSED", self.top / "refused"))
        return note

    def test_an_empty_note_is_called_empty_and_can_be_taken(self):
        self.folders()
        note = self.as_on_the_share()
        for text in ("", "\n", "  \n"):
            note.write_text(text)
            wanted = PL.EMPTY.format(service="demo")
            code, _, err = self.folders()
            self.assertEqual((code, note.read_text()), (1, text))
            self.assertIn(wanted, err)
            code, said = self.said("may-start")
            self.assertEqual(code, 1)
            self.assertIn(wanted, said)
            self.assertEqual(self.said("take"), (0, "pod-layout: the note of demo names app01 now\n"))  # what they say works
            self.assertEqual((note.read_text(), sorted(path.name for path in note.parent.iterdir())), ("app01\n", ["config", "holder"]))
            self.assertEqual((self.folders(), self.said("may-start")[0]), ((0, "", ""), 0))

    def test_take_never_loses_a_note_that_names_a_host(self):
        self.folders()
        note = self.as_on_the_share()
        note.write_text("app02\n")
        code, said = self.said("take")
        self.assertEqual((code, note.read_text()), (1, "app02\n"))
        self.assertIn("nothing was written: the note names app02", said)
        # Somebody writes it between the look and the change.
        note.write_text("")
        real = os.rename

        def rename(source, target):
            if str(source) == str(note):
                note.write_text("app02\n")
            real(source, target)
        with mock.patch.object(PL.os, "rename", rename):
            code, said = self.said("take")
        self.assertEqual((code, note.read_text(), sorted(path.name for path in note.parent.iterdir())), (1, "app02\n", ["config", "holder"]))
        self.assertIn("the note names app02", said)

    # Two hosts, and what the note says in the end. A host that was told yes, or whose program was cut off after the note was there, may
    # start the service. So a name that is in the note once must never go again.

    def host(self, name):
        """Another machine that sees the same share."""
        found = Machine(entry(parts=["config", "cache"], cache_max_gb=5))
        found.services["demo"]["uid"], found.name = os.getuid(), name
        note = self.top / "pods/demo/holder"
        found.note = lambda service: PL.limited(lambda: PL.name_in(note))
        found.has_folder = lambda service: os.path.lexists(note.parent)
        return found

    def takes(self, name, *more):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            return PL.main(["take", "demo", *more], self.host(name)), out.getvalue()

    def fresh(self, text):
        """The service's folder with this note; None: without one."""
        folder = self.top / "pods/demo"
        for path in folder.iterdir() if folder.exists() else []:
            path.unlink() if path.is_file() or path.is_symlink() else None
        folder.mkdir(exist_ok=True)
        note = folder / "holder"
        if text is not None:
            note.write_text(text)
        return note

    def cut(self, step, after, work, beside=None):
        """work() in a process that is killed at this step; whether there was one. `beside` happens just before the step."""
        count = [0]

        def wrap(real):
            def wrapped(*arguments, **options):
                count[0] += 1
                mine = count[0] == step
                if mine and beside:
                    beside()
                if mine and not after:
                    os._exit(9)
                done = real(*arguments, **options)
                if mine:
                    os._exit(9)
                return done
            return wrapped
        child = os.fork()
        if child == 0:
            for name in ("open", "fsync", "link", "unlink", "rename", "listdir", "mkdir"):
                mock.patch.object(PL.os, name, wrap(getattr(os, name))).start()
            with contextlib.suppress(BaseException):
                work()
            os._exit(0)
        return os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 9

    def test_a_take_that_is_cut_off_at_any_step_leaves_a_note_that_stays(self):
        def by_hand():  # somebody writes the empty note at this very moment
            (self.top / "pods/demo/holder").write_text("app03\n")
        for text, beside in ((None, None), ("", None), ("", by_hand)):
            for after in (False, True):
                step = 0
                while True:
                    step += 1
                    note = self.fresh(text)

                    def work():
                        PL.clear_empty_note(str(note.parent))
                        PL.write_note(str(note.parent), "app01")
                    if not self.cut(step, after, work, beside):
                        break
                    with self.subTest(text=text, by_hand=bool(beside), after=after, step=step):
                        named = note.read_text().strip() if note.exists() else ""
                        aside = [path.read_text().strip() for path in note.parent.glob(".holder-aside.*")]
                        named = named or next(filter(None, aside), "")  # the smaller one: only the file that was moved aside has it
                        code, said = self.takes("app02")
                        self.assertEqual(note.read_text().strip(), named or "app02", said)
                        self.assertEqual(code, 1 if named else 0, said)
                        self.assertEqual(self.takes("app01")[0], 0 if named == "app01" else 1)
                        self.assertEqual(note.read_text().strip(), named or "app02")
                        self.takes(note.read_text().strip())  # its own host cleans up
                        self.assertEqual(note.read_text().strip(), named or "app02")
                self.assertGreater(step, 5, "that was not every step")

    def test_the_first_folder_too(self):
        folder = self.top / "pods/demo"
        for after in (False, True):
            step = 0
            while True:
                step += 1
                for left in list((self.top / "pods").iterdir()):
                    for inside in left.iterdir():
                        inside.unlink()
                    left.rmdir()
                if not self.cut(step, after, lambda: PL.make_service("demo", os.getuid(), "app01", False)):
                    break
                with self.subTest(after=after, step=step):
                    was = PL.name_in(folder / "holder") if folder.exists() else ""
                    self.assertIn(was, ("", "app01"))
                    code, _ = self.takes("app02", "--empty")
                    self.assertEqual((code, PL.name_in(folder / "holder")), (1, "app01") if was else (0, "app02"))
            self.assertGreater(step, 5, "that was not every step")

    def test_yes_is_said_only_for_what_the_note_says(self):
        for there, words in (("app02", "the note names app02"), (None, "the note is not there"), (PL.Silent("no answer within 5 seconds"), "nobody can say whether the note was written")):
            with self.subTest(there=there):
                self.fresh(None)
                found, answers = self.host("app01"), iter((None, there))

                def note(service, answers=answers):
                    answer = next(answers)
                    if isinstance(answer, Exception):
                        raise answer
                    return answer
                found.note = note
                out = io.StringIO()
                with mock.patch.object(PL, "write_note", lambda *_: None), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    self.assertEqual(PL.main(["take", "demo"], found), 1)
                self.assertIn(words, out.getvalue())
                self.assertEqual(found.remembered, [])

    def test_two_hosts_at_the_same_moment(self):
        for text, more in ((None, ()), ("", ()), ("no folder", ("--empty",))):
            told = []
            for _ in range(150):
                note = self.fresh(None if text == "no folder" else text)
                if more:
                    note.parent.rmdir()
                ready, go = os.pipe()
                children = {}
                for name in ("app01", "app02"):
                    child = os.fork()
                    if child == 0:
                        os.close(go)
                        os.read(ready, 1)  # until the other end is closed
                        os._exit(self.takes(name, *more)[0])
                    children[name] = child
                os.close(ready)
                os.close(go)
                codes = {name: os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) for name, child in children.items()}
                holder = PL.name_in(note)
                self.assertIn(holder, children)
                self.assertNotIn(0, [code for name, code in codes.items() if name != holder], (text, codes, holder))
                told.append(codes[holder] == 0)
                self.assertEqual([path.name for path in note.parent.iterdir()], ["holder"])
                self.assertEqual([path.name for path in (self.top / "pods").iterdir()], ["demo"])  # the loser's half folder is gone too
            self.assertGreater(sum(told), 140, "the winner is nearly always told so")

    def test_a_link_to_nothing_is_no_note_and_no_folder(self):
        note = self.fresh(None)
        note.symlink_to(self.top / "nowhere")
        code, said = self.takes("app01")
        self.assertEqual(code, 1)
        self.assertIn("is a link, and no note of this program", said)
        note.unlink()
        note.parent.rmdir()
        note.parent.symlink_to(self.top / "nowhere")
        for more in ((), ("--empty",)):
            found = self.host("app01")
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                self.assertEqual(PL.main(["take", "demo", *more], found), 1)
            self.assertIn("pods/demo is a link that leads nowhere", out.getvalue())
            self.assertEqual(found.remembered, [])  # so a service with local parts doesn't start on it
        self.assertFalse((self.top / "nowhere").exists())

    def test_what_an_older_program_left_is_never_written_into(self):
        note = self.fresh("app01\n")
        os.link(note, note.parent / ".holder.new")  # both names are one file
        self.assertEqual(self.takes("app02")[0], 1)
        self.assertEqual(note.read_text(), "app01\n")
        note.unlink()
        self.assertEqual(self.takes("app02")[0], 0)
        self.assertEqual([path.name for path in note.parent.iterdir()], ["holder"])

    def test_nfs_that_denies_a_link_which_it_made(self):
        note, real = self.fresh(None), os.link

        def link(source, target):
            real(source, target)
            raise FileExistsError(17, "File exists")
        with mock.patch.object(PL.os, "link", link):
            self.assertEqual(self.takes("app01")[0], 0)
        self.assertEqual((note.read_text(), [path.name for path in note.parent.iterdir()]), ("app01\n", ["holder"]))

    def test_a_missing_file_is_an_answer_only_for_a_read(self):
        self.assertIsNone(PL.limited(lambda: open("/nowhere/x")))
        with self.assertRaisesRegex(PL.Refused, "FileNotFoundError"):
            PL.limited(lambda: open("/nowhere/x"), missing_is_none=False)

    def test_a_folder_that_was_there_before_this_host_had_a_share(self):
        self.machine.held = "no note"
        for text in (None, ""):
            with self.subTest(note=text):
                folder = self.top / "pods/demo"
                folder.mkdir(exist_ok=True)
                (folder / "data").write_text("somebody's")
                note = self.as_on_the_share()
                note.unlink(missing_ok=True) if text is None else note.write_text(text)
                wanted = PL.OTHERS.format(service="demo", **PL.PLACES)
                self.assertIn(wanted, self.folders()[2])
                self.assertIn(wanted, self.said("may-start")[1])
                for more in ((), ("--empty",)):
                    code, said = self.said("take", *more)
                    self.assertEqual(code, 1)
                    self.assertIn(f"nothing was written: {wanted}", said)
                self.assertEqual((note.exists(), (folder / "data").read_text(), self.machine.held), (text is not None, "somebody's", "no note"))
        folder.rename(self.top / "pods/somebody-elses")  # what they say works
        self.assertEqual(self.folders()[0], 0)
        self.assertEqual((note.read_text(), self.said("may-start")[0]), ("app01\n", 0))

    def test_a_share_that_came_back_empty_is_no_first_time(self):
        self.folders()
        self.assertEqual(self.machine.remembered[-1], ("demo", True))  # also before its first start
        (self.top / "pods/demo/config/data").write_text("kept")
        (self.top / "pods").rename(self.top / "the-right-one")
        (self.top / "pods").mkdir()
        for _ in range(2):  # a second converge doesn't help it either
            code, _, err = self.folders()
            self.assertEqual((code, list((self.top / "pods").iterdir())), (1, []))
            self.assertIn("this host had it there. Look whether the right share is mounted", err)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(PL.take(self.machine, "demo"), 1)  # writes only into a folder that exists
        self.assertEqual(list((self.top / "pods").iterdir()), [])
        self.assertIn("sudo pod-layout take demo --empty", err.getvalue())
        # The right share again: nothing has to be done.
        (self.top / "pods").rmdir()
        (self.top / "the-right-one").rename(self.top / "pods")
        self.assertEqual(self.folders(), (0, "", ""))
        self.assertEqual((self.top / "pods/demo/config/data").read_text(), "kept")

    def test_a_person_may_begin_again_with_an_empty_folder(self):
        self.machine.held = True
        self.assertEqual(self.folders()[0], 1)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(PL.main(["take", "demo", "--empty"], self.machine), 0)
        self.assertEqual((self.top / "pods/demo/holder").read_text(), "app01\n")
        self.assertEqual(self.folders()[0], 0)
        self.assertTrue((self.top / "pods/demo/config").is_dir())

    def test_a_look_and_a_start_keep_what_a_converge_has_to_settle(self):
        """The refusal says: move it away, then converge. That holds also when somebody has looked, or the service was started again."""
        (self.top / "pods/demo/export").mkdir(parents=True)
        note = self.as_on_the_share()
        note.write_text("app01\n")
        self.machine.held = "no note"
        self.assertIn(PL.OTHERS.format(service="demo", **PL.PLACES), self.folders()[2])
        with mock.patch.object(PL, "unit_state", lambda _: {"ActiveState": "active"}):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(PL.main(["status"], self.machine), 0)
        self.assertIn("demo: active; may start: the note names this host", out.getvalue())
        self.assertEqual(self.said("may-start")[0], 0)
        self.assertEqual((self.machine.held, self.machine.remembered), ("no note", []))
        note.parent.rename(self.top / "pods/demo.before")
        self.assertEqual(self.folders()[0], 0)
        self.assertEqual((note.read_text(), self.machine.held), ("app01\n", True))

    def test_status_changes_nothing(self):
        for text, held in (("app01", False), ("app02", True)):
            machine = Machine(entry(), note=text, held=held)
            with mock.patch.object(PL, "unit_state", lambda _: {}), contextlib.redirect_stdout(io.StringIO()):
                PL.status(machine)
            self.assertEqual((machine.remembered, machine.held), ([], held))

    def test_a_preview_remembers_nothing(self):
        self.folders(check=True)
        self.assertEqual(self.machine.remembered, [])

    def test_another_hosts_note_stays(self):
        self.folders()
        note = self.top / "pods/demo/holder"
        note.write_text("app02\n")
        self.assertEqual(self.folders()[0], 0)
        with self.assertRaises(FileExistsError):
            PL.write_note(str(note.parent), "app01")
        self.assertEqual((note.read_text(), sorted(p.name for p in note.parent.iterdir())), ("app02\n", ["config", "holder"]))

    def heard(self, work, *given):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = work(self.machine, "demo", *given)
        return code, out.getvalue()

    def test_a_file_on_the_share_is_written_as_the_service(self):
        self.folders()
        self.as_on_the_share()
        file = self.top / "pods/demo/config/settings"
        self.assertEqual(self.heard(PL.put, "config/settings", b"a\n", True), (0, f"would be written: {file}\n"))
        self.assertFalse(file.exists())
        file.with_name(".settings.part").write_text("half of an earlier one")
        for content in (b"a\n", b"b\n"):
            self.assertEqual(self.heard(PL.put, "config/settings", content), (0, f"written: {file}\n"))
            self.assertEqual(self.heard(PL.put, "config/settings", content), (0, ""))
            self.assertEqual((file.read_bytes(), file.stat().st_mode & 0o7777), (content, 0o600))
        self.assertEqual([path.name for path in file.parent.iterdir()], ["settings"])

    def test_what_is_not_written(self):
        self.folders()
        note = self.as_on_the_share()
        self.machine.services["demo"]["parts"]["data"] = "local"
        for name in ("config", "config/", "config/../holder", "config/a/b", "config/.x", "holder", "data/x", "secrets/x", "/etc/x"):
            code, said = self.heard(PL.put, name, b"x")
            self.assertEqual(code, 1, name)
            self.assertIn("is no file directly in a part that it has on network storage", said)
        (self.top / "pods/demo/config/link").symlink_to(self.top / "elsewhere")
        self.assertIn("is no plain file", self.heard(PL.put, "config/link", b"x")[1])
        self.assertFalse((self.top / "elsewhere").exists())
        note.write_text("app02\n")
        self.assertIn("nothing was written: the note names app02", self.heard(PL.put, "config/settings", b"x")[1])
        note.unlink()
        self.assertIn(PL.NO_NOTE.format(service="demo"), self.heard(PL.put, "config/settings", b"x")[1])
        self.machine.up["pods"] = False
        self.assertIn("isn't mounted or doesn't answer", self.heard(PL.put, "config/settings", b"x")[1])
        self.assertFalse((self.top / "pods/demo/config/settings").exists())
        self.machine.services.clear()
        self.assertEqual(self.heard(PL.put, "config/settings", b"x"), (1, "pod-layout: demo: nothing was written: no entry gives it to this host\n"))

    @staticmethod
    def stopped(_):
        return {"ActiveState": "inactive"}

    def test_a_service_that_can_be_made_again_is_deleted_when_asked(self):
        self.folders()
        note = self.as_on_the_share()
        pods, scratch, outside = self.top / "pods/demo", self.top / "scratch/demo", self.top / "outside"
        (scratch / "cache/debian").mkdir()
        (scratch / "cache/debian/package").write_text("x")
        outside.mkdir()
        (outside / "kept").write_text("x")
        (scratch / "cache/link").symlink_to(outside)

        def runs(_):
            return {"ActiveState": "active"}
        self.assertEqual(self.heard(PL.drop, True, runs), (0, f"would be deleted: {scratch}\nwould be deleted: {pods}\n"))
        self.assertIn("demo.service is active, and has to be stopped", self.heard(PL.drop, False, runs)[1])
        self.assertIn("in an unknown state", self.heard(PL.drop, False, lambda _: {})[1])
        self.assertTrue((scratch / "cache/debian/package").exists())
        (pods / "somebody").mkdir()
        code, said = self.heard(PL.drop, False, self.stopped)
        self.assertEqual(code, 1)
        self.assertIn("nothing was deleted: " + f"{pods} also has somebody, which is no part of it", said)
        self.assertEqual(((scratch / "cache/debian/package").exists(), note.exists()), (True, True))
        (pods / "somebody").rmdir()
        self.assertEqual(self.heard(PL.drop, False, self.stopped), (0, f"deleted: {scratch}\ndeleted: {pods}\n"))
        self.assertEqual(self.machine.remembered[-1], ("demo", False))
        self.assertEqual(self.heard(PL.drop, False, self.stopped), (0, ""))
        self.assertTrue((outside / "kept").exists())
        self.assertEqual(self.folders()[0], 0)  # and the next converge makes new ones
        self.assertEqual(note.read_text(), "app01\n")

    def test_nothing_is_deleted_that_is_mounted_in_a_folder(self):
        self.folders()
        note = self.as_on_the_share()
        package, mounts = self.top / "scratch/demo/cache/package", self.machine.mounts
        package.write_text("x")
        for at in ("scratch/demo/cache/other", "scratch/demo/cache", "pods/demo", "pods/demo/config/deep/er"):
            with self.subTest(at=at):
                self.machine.mounts = lambda at=at: [*mounts(), (str(self.top / at), "ext4")]
                for check in (True, False):
                    code, said = self.heard(PL.drop, check, self.stopped)
                    self.assertEqual((code, said), (1, f"pod-layout: demo: nothing was deleted: {self.top / at} is mounted in its folders. Unmount it first\n"))
                self.assertTrue(package.exists() and note.exists())
        self.machine.mounts = lambda: [*mounts(), (str(self.top / "scratch/demo2/cache"), "ext4")]  # another service's
        self.assertEqual(self.heard(PL.drop, False, self.stopped)[0], 0)

    def test_a_deletion_that_is_cut_off_at_any_step_is_finished_by_the_next_run(self):
        real, steps = {name: getattr(os, name) for name in ("unlink", "rmdir")}, 0
        for last in range(20):
            self.folders()
            note = self.as_on_the_share()
            (self.top / "scratch/demo/cache/package").write_text("x")
            (self.top / "pods/demo/config/settings").write_text("x")
            (self.top / "pods/demo/.holder.app01.0a").write_text("half of a note")
            count = [0]

            def counted(name):
                def work(*given, **more):
                    if count[0] == last:
                        os._exit(1)
                    count[0] += 1
                    return real[name](*given, **more)
                return work
            # In the process that works as the service's account; each place has one, so the steps are counted for each place.
            with mock.patch.object(PL.os, "unlink", counted("unlink")), mock.patch.object(PL.os, "rmdir", counted("rmdir")):
                code, _ = self.heard(PL.drop, False, self.stopped)
            self.assertEqual(self.heard(PL.drop, False, self.stopped)[0], 0, last)
            self.assertEqual((note.parent.exists(), (self.top / "scratch/demo").exists(), self.machine.held), (False, False, False), last)
            if code == 0:
                break
            steps += 1
        self.assertGreater(steps, 4)

    def test_an_empty_folder_without_a_note_is_finished_only_by_the_host_that_had_it(self):
        self.folders()
        # As on a share: root may pass through the service's folder and not list it.
        real, account = os.listdir, []

        def listed(path="."):
            if str(path) == str(self.top / "pods/demo") and not account:
                raise PermissionError(13, "Permission denied", str(path))
            return real(path)

        def as_account(uid, work, seconds=20):
            return PL.limited(lambda: account.append(uid) or work(), seconds, missing_is_none=False)
        self.enterContext(mock.patch.object(PL, "as_account", as_account))
        self.enterContext(mock.patch.object(PL.os, "listdir", listed))
        note = self.as_on_the_share()
        (note.parent / "config").rmdir()
        note.unlink()
        for held in (False, "no note"):
            self.machine.held = held
            self.assertEqual(self.heard(PL.drop, False, self.stopped)[0], 1)
        self.machine.held = True
        (note.parent / "config").mkdir()
        self.assertIn("its note is missing", self.heard(PL.drop, False, self.stopped)[1])  # not empty: that is a lost note
        (note.parent / "config").rmdir()
        self.assertEqual(self.heard(PL.drop, False, self.stopped)[0], 0)
        self.assertFalse(note.parent.exists())

    def test_a_note_that_is_written_anew_and_cut_off(self):
        """The account may write in the share's top folder, but the server refuses to remove the service's: then the note is written again."""
        real, rmdir = os.link, os.rmdir
        for ending in ("0a", "ff"):
            self.machine.held = False
            self.folders()
            note = self.as_on_the_share()
            pods = note.parent

            def killed(source, target):
                os._exit(1)

            def denied(path, *given, **more):
                if str(path) == str(pods):
                    raise PermissionError(13, "Permission denied", str(path))
                return rmdir(path, *given, **more)
            with mock.patch.multiple(PL.os, rmdir=denied, link=killed), mock.patch.object(PL.secrets, "token_hex", lambda _, ending=ending: ending):
                self.assertEqual(self.heard(PL.drop, False, self.stopped)[0], 1)
            self.assertEqual((os.link, os.listdir(pods), self.machine.held), (real, [f".holder.app01.{ending}"], True))
            self.assertEqual(self.heard(PL.drop, False, self.stopped)[0], 0)
            self.assertEqual((pods.exists(), self.machine.held), (False, False))
        # Another host's half of a note, or one of a host whose name only begins the same, isn't this host's to delete.
        self.folders()
        for left in (".holder.app02.0a", ".holder.app01.lab.0a", ".holder-aside.0a", "settings"):
            for path in pods.iterdir():
                path.rmdir() if path.is_dir() else path.unlink()
            (pods / left).write_text("x")
            self.machine.held = True
            self.assertEqual(self.heard(PL.drop, False, self.stopped)[0], 1, left)
            self.assertTrue((pods / left).exists())

    def test_the_converge_names_both_ways_after_a_deletion_that_was_cut_off(self):
        self.folders()
        note = self.as_on_the_share()
        (note.parent / "config").rmdir()
        note.unlink()
        wanted = PL.CUT_OFF.format(service="demo")
        for said in (self.folders()[2], self.folders(check=True)[2], PL.decide(self.machine, "demo")[2]):
            self.assertIn(wanted, said)
        self.assertIn("sudo pod-layout drop demo. If the service stays on this host: sudo pod-layout take demo, then converge", wanted)
        self.assertEqual(os.listdir(note.parent), [])
        # One with files that nobody can make again is never deleted, so only `take` is named.
        with mock.patch.dict(self.machine.services["demo"]["parts"], {"data": "pods"}):
            self.assertIn(PL.NO_NOTE.format(service="demo"), self.folders()[2])
        self.assertEqual(self.said("take")[0], 0)
        self.assertEqual(self.folders()[0], 0)

    def test_a_folder_of_another_account_without_a_note_is_called_that(self):
        """Neither root nor the service's account may look into it on a share, and that is not what a person has to hear."""
        self.folders()
        note = self.as_on_the_share()
        self.on_a_share(note.parent, whose=os.getuid())
        (note.parent / "config").rmdir()
        me, there = os.getuid(), note.parent
        wanted = f"{there} belongs to {me}:{os.getgid()}, not {me + 1}:{me + 1}"
        for left in ("a note", "nothing", "a file", "a link"):
            if left == "nothing":
                note.unlink()
            elif left == "a file":
                (there / "settings").write_text("x")
            elif left == "a link":
                there.rename(self.top / "elsewhere")
                there.symlink_to(self.top / "elsewhere")
                self.closed.append(str(self.top / "elsewhere"))
            with self.subTest(left=left), mock.patch.dict(self.machine.services["demo"], {"uid": me + 1}):
                self.machine.held = True
                for check in (False, True):
                    said = self.folders(check=check)[2]
                    self.assertIn(wanted, said)
                    self.assertNotIn("Permission denied", said)
                code, said = self.heard(PL.drop, False, self.stopped)  # and nobody deletes it
                self.assertEqual(code, 1)
                self.assertNotIn("pod-layout take", said)
                self.assertIn(wanted if left != "a link" else "is a link", said)
            self.assertTrue(there.is_dir())

    def test_our_own_closed_folder_without_a_whole_note(self):
        """On a share root can't read a note in a folder with the mode 0700. The service's account can, and sets the mode right."""
        self.folders()
        note = self.as_on_the_share()
        self.on_a_share(note.parent, whose=os.getuid())
        (note.parent / "config").rmdir()
        for left, wanted in (("", PL.EMPTY), (None, PL.CUT_OFF)):
            note.write_text(left) if left is not None else note.unlink()
            note.parent.chmod(0o700)
            self.machine.held = True
            for check in (True, False):
                said = self.folders(check=check)[2]
                self.assertIn(wanted.format(service="demo"), said)
                self.assertNotIn("Permission denied", said)

    def on_a_share(self, folder, whose):
        """Root is nobody there: only the account `whose` may list the closed folders or read a file in them."""
        self.closed, account = [str(folder)], []
        there = self.machine.note
        self.machine.note = lambda service: PL.limited(lambda: there(service))  # a refusal is an answer, as with the real one
        listdir, read_text, opened = os.listdir, Path.read_text, open

        def refused(path):
            if any(f"{path}/".startswith(f"{one}/") for one in self.closed) and account != [whose]:
                raise PermissionError(13, "Permission denied", str(path))

        def listed(path=".", *given):
            refused(path)
            return listdir(path, *given)

        def read(path, *given, **more):
            refused(path)
            return read_text(path, *given, **more)

        def open_it(path, *given, **more):
            if isinstance(path, (str, Path)):
                refused(path)
            return opened(path, *given, **more)
        self.enterContext(mock.patch.object(PL.os, "listdir", listed))
        self.enterContext(mock.patch.object(PL.Path, "read_text", read))
        self.enterContext(mock.patch.object(PL, "open", open_it, create=True))
        self.enterContext(mock.patch.object(PL, "as_account", lambda uid, work, seconds=20: PL.limited(lambda: account.append(uid) or work(), seconds, missing_is_none=False)))

    def test_a_link_in_place_of_the_folder(self):
        self.folders()
        self.as_on_the_share()
        outside = self.top / "outside"
        self.machine.has_folder = lambda service: os.path.lexists(self.top / "pods/demo")
        for place in ("scratch", "pods"):
            at = self.top / place / "demo"
            PL.shutil.rmtree(at)
            at.symlink_to(outside)
            for there in (False, True):  # it leads nowhere, and somewhere
                with self.subTest(place=place, there=there):
                    outside.mkdir() if there else None
                    self.machine.held = True
                    for check in (True, False):
                        self.assertEqual(self.heard(PL.drop, check, self.stopped), (1, f"pod-layout: demo: nothing was deleted: {at} is a link, and leads to {outside}. Look who made it, and delete the link\n"))
                    self.assertTrue(at.is_symlink())
            outside.rmdir()
            at.unlink()
            self.machine.held = False
            self.folders()

    def test_a_folder_that_the_account_may_not_remove_stays_with_its_note(self):
        """Where the storage server doesn't allow the services to make their folders, a person has made them."""
        pods, scratch = self.top / "pods/demo", self.top / "scratch/demo"

        def denied(path, *_, **__):
            if str(path) in (str(pods), str(scratch)):
                raise PermissionError(13, "Permission denied", str(path))
            return rmdir(path, *_, **__)
        rmdir = os.rmdir
        for how in ({"access": lambda *_: False}, {"rmdir": denied}):
            with self.subTest(how=list(how)), mock.patch.multiple(PL.os, **how):
                self.assertEqual(self.folders()[0], 0)
                note = self.as_on_the_share()
                (scratch / "cache/package").write_text("x")
                code, said = self.heard(PL.drop, False, self.stopped)
                self.assertEqual(code, 0, said)
                self.assertEqual([line.split(".")[0] for line in said.splitlines()], [f"emptied: {scratch}", f"emptied: {pods}"])
                self.assertIn("The folder itself stays, because the service's account may not remove it", said)
                self.assertEqual((note.read_text(), sorted(os.listdir(pods)), os.listdir(scratch)), ("app01\n", ["holder"], []))
                self.assertEqual(self.heard(PL.drop, False, self.stopped), (0, ""))
                self.assertEqual(self.machine.held, True)
                self.assertEqual(self.folders()[0], 0)  # the next converge goes on in it

    def test_a_link_in_place_of_a_part(self):
        self.folders()
        note, outside = self.as_on_the_share(), self.top / "outside"
        outside.mkdir()
        (outside / "kept").write_text("x")
        (self.top / "scratch/demo/cache/package").write_text("x")
        (self.top / "pods/demo/config").rmdir()
        (self.top / "pods/demo/config").symlink_to(outside)
        sentence = f"{self.top}/pods/demo/config is a link, and leads to {outside}. Look who made it, and delete"
        self.assertIn(f"nothing was written: {sentence} it", " ".join(self.heard(PL.put, "config/settings", b"x")[1].split()))
        self.assertIn(f"nothing was deleted: {sentence} the link", self.heard(PL.drop, False, self.stopped)[1])
        self.assertEqual((os.listdir(outside), note.exists(), (self.top / "scratch/demo/cache/package").exists()), (["kept"], True, True))

    def test_what_is_never_deleted(self):
        self.folders()
        note = self.as_on_the_share()
        parts = self.machine.services["demo"]["parts"]
        for part, place in (("data", "pods"), ("secrets", "local"), ("config", "local")):
            with self.subTest(part=part), mock.patch.dict(parts, {part: place}):
                self.assertIn("nothing was deleted: it has", self.heard(PL.drop, False, self.stopped)[1])
        self.machine.up["scratch"] = False
        self.assertIn("isn't mounted or doesn't answer", self.heard(PL.drop, False, self.stopped)[1])
        self.machine.up["scratch"] = True
        note.write_text("app02\n")
        self.assertIn("nothing was deleted: the note names app02", self.heard(PL.drop, False, self.stopped)[1])
        self.assertTrue((self.top / "pods/demo/config").exists() and (self.top / "scratch/demo/cache").exists())

    def test_nothing_is_made_below_a_share_that_is_not_there(self):
        self.machine.up["scratch"] = False
        code, _, err = self.folders()
        self.assertEqual((code, list((self.top / "pods").iterdir()), list((self.top / "scratch").iterdir())), (1, [], []))
        self.assertIn("nothing was made there", err)

    def test_a_folder_of_somebody_else_is_not_taken_over(self):
        with self.assertRaisesRegex(PermissionError, "belongs to"):
            PL.make_folder(str(self.top / "pods"), 70501, 70501, 0o711, False)


class LimitTests(unittest.TestCase):
    def test_a_silent_read_ends_in_time(self):
        start = time.monotonic()
        with self.assertRaises(PL.Silent):
            PL.limited(lambda: time.sleep(30), 0.3)
        self.assertLess(time.monotonic() - start, 5)

    def test_a_process_that_has_answered_is_gone(self):
        with contextlib.suppress(ChildProcessError):  # what other tests left hanging, and was killed
            while os.waitpid(-1, 0):
                pass
        for work in (lambda: 1, lambda: open("/nowhere/x"), lambda: 1 / 0, lambda: os._exit(0)):
            for _ in range(20):
                with contextlib.suppress(PL.Silent):
                    PL.limited(work)
        with self.assertRaises(ChildProcessError):  # else each one stays until the program ends, and takes a place in the process table
            os.waitpid(-1, os.WNOHANG)

    def test_answers(self):
        def fail():
            raise ValueError("why")
        self.assertEqual(PL.limited(lambda: "x"), "x")
        self.assertIsNone(PL.limited(lambda: Path("/no/such/file").read_text()))
        with self.assertRaisesRegex(PL.Silent, "ValueError: why"):
            PL.limited(fail)

    def test_the_type_of_a_path_comes_from_the_mounts(self):
        host = PL.Host.__new__(PL.Host)
        lines = ("1 0 8:1 / / rw - ext4 /dev/a rw\n2 1 0:4 / /vol/pods rw shared:1 - nfs nas:/a rw\n"
                 "3 1 8:2 / /local/pods/a\\040b rw - xfs /dev/b rw\n")
        with tempfile.NamedTemporaryFile("w") as file, mock.patch.object(PL, "MOUNTS", Path(file.name)):
            file.write(lines)
            file.flush()
            for path, kind in (("/vol/pods/demo", "nfs"), ("/vol/podsx", "ext4"), ("/local/pods/a b/data", "xfs"), ("/local/pods/demo", "ext4")):
                self.assertEqual(host.type_of(path), kind, path)


class NewShareTests(unittest.TestCase):
    """Whether a share can be mounted is asked before the converge changes anything."""

    def setUp(self):
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(PL.shutil, "which", lambda name, path=None: f"/sbin/{name}"))
        self.mountinfo = self.top / "mountinfo"
        self.mountinfo.write_text("22 1 8:1 / / rw - ext4 /dev/sda1 rw\n")
        self.enterContext(mock.patch.object(PL, "MOUNTS", self.mountinfo))
        self.calls = []

    def look(self, code=0, said=""):
        """(exit code, what it said) with a look that ends so."""
        def ended_in(seconds, *command):
            self.calls.append(command)
            if isinstance(said, Exception):
                raise said
            return code, said
        err = io.StringIO()
        with mock.patch.object(PL, "ended_in", ended_in), contextlib.redirect_stderr(err):
            result = PL.main(["share", "/vol/pods", "nas", "/volume1/pods"])
        return result, err.getvalue()

    def test_one_that_can_be_mounted(self):
        self.assertEqual(self.look(), (0, ""))
        [call] = self.calls
        # In a namespace of its own, so that the mount goes with the processes of the look, whatever ends them.
        self.assertEqual((call[:4], call[-2:]), (("unshare", "--mount", "--propagation", "private"), ("nas:/volume1/pods", "")))
        self.assertIn("ro,vers=3", " ".join(call))

    def test_the_look_reads_the_folder_and_takes_its_names_as_they_are(self):
        """The shell's part, with stand-ins for the two programs."""
        for name, text in (("mount", 'echo "$@" > {top}/asked; exit ${{MOUNT:-0}}'), ("ls", 'echo "ls: denied" >&2; exit ${{LS:-0}}')):
            (self.top / name).write_text("#!/bin/sh\n" + text.format(top=self.top) + "\n")
            (self.top / name).chmod(0o755)
        shell = PL.LOOK[PL.LOOK.index("--") + 1:]
        for given, wanted in (({}, 0), ({"MOUNT": "32"}, 32), ({"LS": "2"}, 2)):
            with mock.patch.dict(os.environ, {"PATH": f"{self.top}:{os.environ['PATH']}", **given}):
                self.assertEqual(PL.ended_in(5, *shell, "nas:/a b; touch x")[0], wanted)
            self.assertIn("nas:/a b; touch x /mnt", (self.top / "asked").read_text())

    def in_the_shell(self, *asked, mount="exit 0"):
        """The shell's part of the look with the folder that a test has made in place of /mnt."""
        for name, text in (("mount", mount), ("setpriv", 'while [ "$1" != --clear-groups ]; do shift; done; shift; exec "$@"')):
            (self.top / name).write_text(f"#!/bin/sh\n{text}\n")
            (self.top / name).chmod(0o755)
        shell = [word.replace("/mnt", str(self.top / "mnt")) for word in PL.LOOK[PL.LOOK.index("--") + 1:]]
        with mock.patch.dict(os.environ, {"PATH": f"{self.top}:{os.environ['PATH']}"}):
            return PL.ended_in(5, *shell, "nas:/a", "app01", *asked)

    def test_whose_folders_are_on_it(self):
        share = self.top / "mnt"
        for name in ("whole", "cut-off", "others-note", "empty", "not-asked"):
            (share / name).mkdir(parents=True)
        (share / "whole/export").mkdir()
        for name, host in (("whole", "app01"), ("cut-off", "app01"), ("others-note", "app02")):
            (share / name / "holder").write_text(host + "\n")
        (share / "link").symlink_to(self.top / "nowhere")
        names = ["whole:70501", "cut-off:70502", "others-note:70503", "empty:70504", "link:70505", "not-there:70506"]
        self.assertEqual(self.in_the_shell(*names), (PL.THERE, " whole others-note empty link\n"))
        self.assertEqual(self.in_the_shell("cut-off:70502", "not-there:70506"), (0, ""))
        self.assertEqual(self.in_the_shell(), (0, ""))
        self.assertEqual(self.in_the_shell(*names, mount="exit 32")[0], 32)

    def test_files_of_a_service_that_ran_without_the_share(self):
        """Refused before the first change, whether the share is mounted yet or not. Only what this host remembers so is asked."""
        held = self.top / "held"
        held.mkdir()
        (held / "demo").write_text("no note\n")
        (held / "other").write_text("")
        self.enterContext(mock.patch.object(PL, "HELD", held))
        asked = ("--host", "app01", f"demo:{os.getuid()}", f"other:{os.getuid()}", f"new:{os.getuid()}")

        def look(code=0, said="", folder="/vol/pods"):
            err, calls = io.StringIO(), []
            with mock.patch.object(PL, "ended_in", lambda seconds, *command: calls.append(command) or (code, said)), contextlib.redirect_stderr(err):
                return PL.main(["share", folder, "nas", "/volume1/pods", *asked]), err.getvalue(), calls
        code, err, [call] = look(PL.THERE, " demo\n")
        self.assertEqual((code, call[-3:]), (1, ("nas:/volume1/pods", "app01", f"demo:{os.getuid()}")))
        self.assertIn("demo: this host ran it without the share, and the share has a folder of it already", err)
        self.assertIn("rename demo/ in the share's folder on the storage server, then converge. Nothing of the pod layout was changed", err)
        self.assertEqual(look()[:2], (0, ""))
        # Mounted already.
        share = self.top / "pods"
        self.mountinfo.write_text(self.mountinfo.read_text() + f"31 22 0:51 / {share} rw - nfs nas:/volume1/pods rw\n")
        self.enterContext(mock.patch.object(PL, "as_account", lambda uid, work, seconds=20: PL.limited(work, seconds, missing_is_none=False)))
        self.assertEqual(look(folder=str(share)), (0, "", []))
        (share / "demo/export").mkdir(parents=True)
        (share / "other").mkdir()
        (share / "demo/holder").write_text("app01\n")
        code, err, calls = look(folder=str(share))
        self.assertEqual((code, calls), (1, []))
        self.assertIn("rename demo/ in the share's folder on the storage server", err)
        self.assertNotIn(f"{share}/demo", err)  # the share may not be mounted at that moment
        self.assertNotIn("other", err)
        (share / "demo/export").rmdir()
        self.assertEqual(look(folder=str(share))[0], 0)  # what a cut-off run of this host left
        with mock.patch.object(PL, "as_account", mock.Mock(side_effect=PL.Silent("no answer"))):
            self.assertEqual(look(folder=str(share))[0], 0)

    def test_one_that_is_not_there_refuses_or_is_silent(self):
        for code, said, why in ((32, "mount.nfs: access denied by server while mounting nas:/volume1/pods\n", "access denied by server"), (32, "", "the look ended with 32"),
                                (2, "ls: cannot open directory '/mnt': Permission denied", "Permission denied"), (0, PL.Silent("no answer within 20 seconds"), "no answer within 20 seconds")):
            with self.subTest(why=why):
                result, err = self.look(code, said)
                self.assertEqual(result, 1)
                self.assertIn("nas:/volume1/pods, the share for /vol/pods, can't be mounted or read: ", err)
                self.assertIn(why, err)
                self.assertIn("Nothing of the pod layout was changed", err)

    def test_one_that_is_mounted_already_is_not_asked(self):
        self.mountinfo.write_text(self.mountinfo.read_text() + "31 22 0:51 / /vol/pods rw - nfs nas:/volume1/pods rw\n")
        self.assertEqual((self.look(1, "silent"), self.calls), ((0, ""), []))
        self.mountinfo.write_text(self.mountinfo.read_text().replace("nas:/volume1/pods", "nas:/volume1/other"))  # another one is described now
        self.assertEqual(self.look(1, "no such export")[0], 1)

    def test_a_host_without_the_programs(self):
        with mock.patch.object(PL.shutil, "which", lambda name, path=None: None):
            result, err = self.look()
        self.assertEqual((result, self.calls), (PL.NO_NFS, []))
        self.assertIn("no programs for NFS yet", err)

    def test_a_program_that_waits_ends_with_all_that_it_started(self):
        started = time.monotonic()
        with self.assertRaisesRegex(PL.Silent, "no answer within 1 seconds"):
            PL.ended_in(1, "sh", "-c", f"sleep 30 & echo $! > {self.top}/child; wait")
        self.assertLess(time.monotonic() - started, 5)
        child = (self.top / "child").read_text().strip()
        for _ in range(50):
            state = Path(f"/proc/{child}/stat")
            if not state.exists() or state.read_text().rpartition(")")[2].split()[0] == "Z":
                break
            time.sleep(0.1)
        else:
            self.fail("the child of the program runs on")
        self.assertEqual(PL.ended_in(5, "sh", "-c", "echo why >&2; exit 3"), (3, "why\n"))

    def test_the_role_asks_before_it_changes_anything(self):
        tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        names = [task["name"] for task in tasks]
        look = names.index("Stop when a share can't be mounted, or has files of a service that ran here without it")
        self.assertIs(tasks[look]["check_mode"], False)  # the preview asks too
        for name in ("Stop when a part gets another place and its files are in the old one", "Stop when a share is described no more and something that runs needs it"):
            self.assertIs(tasks[names.index(name)]["check_mode"], False)
            self.assertEqual(tasks[names.index(name)]["changed_when"], False)
            look = max(look, names.index(name))
        self.assertLess(look, names.index("Stop what this host has no more"))
        changing = [task["name"] for task in tasks[:look] if not {"ansible.builtin.assert", "ansible.builtin.slurp", "ansible.builtin.set_fact", "ansible.builtin.find", "ansible.builtin.debug"} & set(task)
                    and task.get("changed_when") is not False]
        self.assertEqual(changing, ["Install what the mounts need"])

    def test_which_parts_get_another_place(self):
        far, near = entry(parts=["config", "data", "export"]), entry(parts=["config", "data", "export"], **LOCAL)
        settings = lambda service, shares, **more: FILTERS.pod_layout_settings([{**service, **more}], shares, "app01")  # noqa: E731
        moved = lambda before, now: [(one["service"], one["part"], one["to"]) for one in FILTERS.moved_parts(before, now)]  # noqa: E731
        there, here = [("demo", "config", "/vol/pods/demo/config"), ("demo", "data", "/vol/pods/demo/data")], [("demo", "config", "/local/pods/demo/config"), ("demo", "data", "/local/pods/demo/data")]
        self.assertEqual(moved(settings(far, SHARES), settings(near, {})), here)  # the shares go, and both get a reason to be local
        self.assertEqual(moved(settings(far, SHARES), settings(near, SHARES)), here)  # the share stays
        self.assertEqual(moved(settings(near, {}), settings(far, SHARES)), there)
        for before, now in ((settings(far, SHARES), settings(far, SHARES)), (settings(near, SHARES), settings(near, {})), ({}, settings(far, SHARES)),
                            (settings(far, SHARES), settings(far, SHARES, host="app02"))):
            self.assertEqual(moved(before, now), [])

    def left(self, machine, *arguments):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            return PL.main([*arguments], machine), err.getvalue()

    def test_files_in_the_place_that_a_part_leaves(self):
        self.enterContext(mock.patch.object(PL, "PLACES", {"pods": str(self.top / "pods"), "scratch": "/nowhere", "local": str(self.top / "local")}))
        self.enterContext(mock.patch.object(PL, "as_account", lambda uid, work: PL.limited(work, 20, missing_is_none=False)))
        machine, folder = Machine(entry()), self.top / "pods/demo/data"
        ask = ("left", "demo", "data", "/local/pods/demo/data")
        self.assertEqual(self.left(machine, *ask), (0, ""))  # it was never made
        folder.mkdir(parents=True)
        self.assertEqual(self.left(machine, *ask), (0, ""))
        (folder / "results").write_text("kept")
        code, said = self.left(machine, *ask)
        self.assertEqual(code, 1)
        self.assertIn(f"demo: data/ would be /local/pods/demo/data now, but its files are in {folder}, and nothing moves them", said)
        self.assertIn("There have to be: /local/pods/demo 0:0 with the mode 755 and /local/pods/demo/data 70501:70501 with the mode 700.", said)
        near = Machine(entry(**LOCAL))  # and the other way
        (self.top / "local/demo/data").mkdir(parents=True)
        (self.top / "local/demo/data/results").write_text("kept")
        self.assertIn(f"There have to be: {self.top}/pods/demo/data 70501:70501 with the mode 700. Nothing", self.left(near, "left", "demo", "data", f"{self.top}/pods/demo/data")[1])
        (self.top / "pods/demo/config").mkdir()
        (self.top / "pods/demo/config/file").write_text("kept")
        self.assertIn("/local/pods/demo 0:0 with the mode 755 and /local/pods/demo/config 0:70501 with the mode 750.", self.left(machine, "left", "demo", "config", "/local/pods/demo/config")[1])
        (folder / "results").unlink()
        machine.up["pods"] = False  # what is seen below a share that isn't mounted says nothing
        code, said = self.left(machine, *ask)
        self.assertEqual(code, 1)
        self.assertIn("nobody can say whether files are in", said)
        machine.up["pods"] = True
        with mock.patch.object(PL, "as_account", side_effect=PL.Refused("PermissionError: denied")):
            self.assertIn("(PermissionError: denied)", self.left(machine, *ask)[1])

    def test_a_unit_that_runs_and_needs_the_mount(self):
        machine, states = Machine(entry()), {"demo.service": "active", "off.service": "inactive", "remote-fs.target": "active"}
        machine.needs = lambda folder: PL.Host.needs(machine, folder)
        asked = []

        def run(command, **_):
            asked.append(command)
            return mock.Mock(stdout="demo.service off.service\n\n")
        with mock.patch.object(PL.subprocess, "run", run), mock.patch.object(PL, "unit_state", lambda unit: {"ActiveState": states[unit]}):
            code, said = self.left(machine, "unused", "/vol/pods")
            self.assertEqual(code, 1)
            self.assertIn("/vol/pods would be unmounted, but demo.service runs and needs it", said)
            self.assertEqual(self.left(machine, "unused", "/vol/pods", "demo"), (0, ""))  # it goes with this converge
            states["demo.service"] = "failed"
            self.assertEqual(self.left(machine, "unused", "/vol/pods"), (0, ""))
        self.assertIn("vol-pods.mount", asked[0])

    def test_a_share_that_is_described_no_more_goes(self):
        [task] = [task for task in yaml.safe_load((ROLE / "tasks/main.yml").read_text()) if "names no more" in task["name"]]
        goes = jinja2.Environment().compile_expression(task["when"])
        now = lambda *shares: {"shares": list(shares)}  # noqa: E731
        for item, current, wanted in (("pods", now("pods"), False), ("pods", now(), True), ("scratch", now("pods"), True)):
            self.assertIs(goes(item=item, pod_layout_was=FILTERS.FOLDERS, pod_layout_at=FILTERS.FOLDERS, pod_layout_now=current), wanted)
        self.assertIs(goes(item="pods", pod_layout_was=FILTERS.FOLDERS, pod_layout_at={**FILTERS.FOLDERS, "pods": "/srv/x/pods"}, pod_layout_now=now("pods")), True)
        # And a service that still has a part there is refused before.
        self.assertIn("there is no share for it", "; ".join(FILTERS.pod_layout_errors([entry()], {})))


class NameServer:
    """A small DNS server on this machine. `says` is {name: records}, a record is an address or a name that it leads to; or a code."""

    def __init__(self, says, wait=0.0, before=b""):
        self.says, self.wait, self.before, self.asked = says, wait, before, []
        self.line = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.line.bind(("127.0.0.1", 0))
        self.port = self.line.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    @staticmethod
    def wire(name):
        return b"".join(bytes([len(label)]) + label.encode() for label in name.split(".")) + b"\0"

    def serve(self):
        with contextlib.suppress(OSError):
            while True:
                question, who = self.line.recvfrom(4096)
                name, at = [], 12
                while question[at]:
                    name.append(question[at + 1:at + 1 + question[at]].decode())
                    at += question[at] + 1
                name = ".".join(name)
                self.asked.append(name)
                says = self.says.get(name.lower(), 3)
                code, records = (says, []) if isinstance(says, int) else (0, says)
                rows, owner = b"", b"\xc0\x0c"  # a pointer to the question's name
                for record in records:
                    address = re.fullmatch(r"[0-9.]+", record)
                    data = socket.inet_aton(record) if address else self.wire(record)
                    rows += owner + struct.pack("!2HIH", 1 if address else 5, 1, 300, len(data)) + data
                    owner = owner if address else data
                time.sleep(self.wait)
                answer = question[:2] + struct.pack("!5H", 0x8180 | code, 1, len(records), 0, 0) + question[12:] + rows
                for data in filter(None, (self.before, answer)):
                    self.line.sendto(data, who)


class PointsHereTests(unittest.TestCase):
    """Where a service's name leads, by the DNS servers themselves."""

    CARDS = json.dumps([{"ifname": "lo", "addr_info": [{"local": "127.0.0.1"}, {"local": "127.0.1.1"}]}, {"ifname": "eth0", "addr_info": [{"local": "192.0.2.5"}]}])

    def points_here(self, says, name="demo.lab.example.net", **more):
        server = NameServer(says, **more)
        self.addCleanup(server.line.close)
        self.server = server
        with mock.patch.multiple(PL, DNS_PORT=server.port, nameservers=lambda: ["127.0.0.1"]), mock.patch.object(PL.subprocess, "run", return_value=mock.Mock(stdout=self.CARDS)):
            return PL.Host.__new__(PL.Host).points_here(name)

    def test_this_host_another_one_and_nobody(self):
        name = "demo.lab.example.net"
        for says, here in (([], False), (["192.0.2.5"], True), (["192.0.2.6"], False), (["192.0.2.6", "192.0.2.5"], True), (["127.0.0.1"], False), (["127.0.1.1"], False),
                           (["app01.lab.example.net", "192.0.2.5"], True), (["app02.lab.example.net", "192.0.2.6"], False), (["app01.lab.example.net"], False),
                           (["a.example.net", "app01.lab.example.net", "192.0.2.5"], True), (3, False), (2, False), (5, False)):
            with self.subTest(says=says):
                self.assertEqual(self.points_here({name: says}), here)
                self.assertEqual(self.server.asked, [name])

    def test_the_hosts_own_resolver_is_not_asked(self):
        """With the host's full name at 127.0.1.1 in /etc/hosts it answers a CNAME to this host from there."""
        with mock.patch.object(PL.socket, "getaddrinfo", side_effect=AssertionError("asked")):
            self.assertTrue(self.points_here({"demo.lab.example.net": ["app01.lab.example.net", "192.0.2.5"]}))
            self.assertFalse(self.points_here({"localhost": 3}, name="localhost"))

    def test_what_is_no_answer_to_this_question(self):
        stray = b"\0\0" + struct.pack("!5H", 0x8180, 1, 1, 0, 0) + NameServer.wire("other.example.net") + struct.pack("!2H", 1, 1) + b"\xc0\x0c" + struct.pack("!2HIH", 1, 1, 300, 4) + b"\xc0\0\2\5"
        self.assertFalse(self.points_here({"demo.lab.example.net": ["192.0.2.6"]}, before=stray))
        self.assertTrue(self.points_here({"demo.lab.example.net": ["192.0.2.5"]}, before=stray))
        self.assertFalse(self.points_here({"demo.lab.example.net": ["192.0.2.5"]}, before=b"\1\2\3"))  # rubbish: this server doesn't count

    def test_the_next_server_is_asked_when_one_says_nothing(self):
        name = "demo.lab.example.net"
        self.assertGreaterEqual(PL.DNS_SECONDS, 3 * PL.DNS_SERVER_SECONDS)  # three are the most that a host has
        # The last three give a whole answer, or half of one: a name without its address.
        for first, wanted in ((NameServer({name: ["192.0.2.5"]}, wait=30), ["192.0.2.5"]), (NameServer({name: 2}), ["192.0.2.5"]), (NameServer({name: 5}), ["192.0.2.5"]),
                              (NameServer({name: ["app01.lab.example.net"]}), ["192.0.2.5"]), (NameServer({name: []}), []), (NameServer({name: 3}), [])):
            second = NameServer({name: ["192.0.2.5"]})
            self.addCleanup(first.line.close)
            self.addCleanup(second.line.close)
            ports = {"192.0.2.31": first.port, "192.0.2.32": second.port}
            real = socket.socket.connect

            def connect(line, where):
                return real(line, ("127.0.0.1", ports[where[0]]))
            with mock.patch.object(PL, "DNS_SERVER_SECONDS", 0.5), mock.patch.object(PL, "nameservers", lambda: list(ports)), mock.patch.object(PL.socket.socket, "connect", connect):
                self.assertEqual(PL.ask_dns(name), wanted)
                self.assertEqual(len(second.asked), len(wanted))
        with mock.patch.object(PL, "nameservers", lambda: []), self.assertRaises(LookupError):
            PL.ask_dns(name)

    def test_which_servers(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        first, second = folder / "first", folder / "second"
        with mock.patch.object(PL, "NAMESERVERS", (first, second)):
            self.assertEqual(PL.nameservers(), [])
            second.write_text("# a comment\nnameserver 127.0.0.53\noptions edns0\n")
            self.assertEqual(PL.nameservers(), [])
            second.write_text("search lab.example.net\nnameserver ::1\nnameserver 192.0.2.31\nnameserver 2001:db8::1\n")
            self.assertEqual(PL.nameservers(), ["192.0.2.31", "2001:db8::1"])
            first.write_text("nameserver 192.0.2.32\n")
            self.assertEqual(PL.nameservers(), ["192.0.2.32"])


class WriteTests(unittest.TestCase):
    """Whether a service's account can write on a share, before the host is changed."""

    def setUp(self):
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(PL, "as_account", lambda uid, work, seconds=20: PL.limited(work, seconds, missing_is_none=False)))

    def names(self):
        return sorted(str(path.relative_to(self.top)) for path in self.top.rglob("*"))

    def test_it_leaves_nothing_and_takes_away_what_a_killed_run_left(self):
        (self.top / "demo").mkdir()
        for name in (".try.app01.0a", ".try.app02.0b", "demo/.try.app01.0c", "demo/holder"):
            (self.top / name).write_text("x")
        self.assertEqual(PL.try_to_write(str(self.top), "app01", ["demo:70501", "new:70502"]), [])
        self.assertEqual(self.names(), [".try.app02.0b", "demo", "demo/holder"])

    def test_what_fails_is_named(self):
        def denied(path, *_, **__):
            raise PermissionError(13, "Permission denied", path)
        with mock.patch.object(PL.os, "open", denied):
            [(service, number, why)] = PL.try_to_write(str(self.top), "app01", ["demo:70501"])
        self.assertEqual((service, number), ("demo", "70501"))
        self.assertIn("Permission denied", why)
        self.assertNotIn(str(self.top), why)
        with mock.patch.object(PL.os, "fsync", side_effect=OSError(28, "No space left on device")):
            self.assertIn("No space left", PL.try_to_write(str(self.top), "app01", ["demo:70501"])[0][2])
        (self.top / "link").symlink_to(self.top / "nowhere")
        self.assertIn("link is a link there", PL.try_to_write(str(self.top), "app01", ["link:70501"])[0][2])
        self.assertEqual(self.names(), ["link"])

    def test_one_that_is_stopped_takes_its_file_away(self):
        with mock.patch.object(PL.os, "fsync", lambda _: os.kill(os.getpid(), 15)):
            self.assertEqual(len(PL.try_to_write(str(self.top), "app01", ["demo:70501"])), 1)
        self.assertEqual(self.names(), [])

    def test_the_whole_command(self):
        mounts = self.top / "mountinfo"
        mounts.write_text("22 1 8:1 / / rw - ext4 /dev/sda1 rw\n")
        calls = []

        def ended_in(seconds, *command):
            calls.append(command)
            return self.answer
        asked = ["write", "/vol/pods", "nas", "/volume1/pods", "--host", "app01", "demo:70501"]
        with mock.patch.object(PL, "MOUNTS", mounts), mock.patch.object(PL, "ended_in", ended_in):
            for self.answer, code, words in (((0, ""), 0, ""), ((1, "demo: its account, number 70501, can't write on nas:/volume1/pods: denied\n"), 1, "number 70501, can't write"), ((32, ""), 1, "ended with 32")):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    self.assertEqual(PL.main(asked), code)
                self.assertIn(words, err.getvalue())
                self.assertEqual("Nothing of the pod layout was changed" in err.getvalue(), code == 1)
            self.assertEqual(calls[0][:4], ("unshare", "--mount", "--propagation", "private"))
            self.assertEqual(calls[0][-6:], (str(ROLE / "files/pod-layout"), "write-inside", "/mnt", "nas:/volume1/pods", "app01", "demo:70501"))
            # What it calls there, and a share that is mounted already.
            self.assertEqual(PL.main(["write-inside", str(self.top), "nas:/volume1/pods", "app01", "demo:70501"]), 0)
            mounts.write_text(mounts.read_text() + f"31 22 0:51 / {self.top} rw - nfs nas:/volume1/pods rw\n")
            calls.clear()
            self.assertEqual((PL.main(["write", str(self.top), *asked[2:]]), calls), (0, []))

    def test_who_is_asked(self):
        """Only a service that is new to a share: a converge that changes nothing writes nothing."""
        local = {"local": {"data": {"reason": "runs-without-nas"}, "config": {"reason": "runs-without-nas"}}}
        fields = [entry(parts=["config", "data", "export"], **local), entry(name="cache", uid=70502, parts=["config", "cache"], cache_max_gb=5),
                  {"name": "job", "host": "app01", "runs_as_root": "x", "parts": ["config"]}]
        now, before = FILTERS.pod_layout_settings(fields, SHARES, "app01"), FILTERS.pod_layout_settings(fields[:1], {}, "app01")
        self.assertEqual([FILTERS.new_on_share(before, now, place) for place in ("pods", "scratch")], [["cache:70502", "demo:70501"], ["cache:70502"]])
        self.assertEqual([FILTERS.new_on_share({}, now, place) for place in ("pods", "scratch")], [["cache:70502", "demo:70501"], ["cache:70502"]])
        self.assertEqual([FILTERS.new_on_share(now, now, place) for place in ("pods", "scratch")], [[], []])
        self.assertEqual(FILTERS.new_on_share(FILTERS.pod_layout_settings(fields[:1], SHARES, "app01"), now, "pods"), ["cache:70502"])
        moved = FILTERS.pod_layout_settings(fields, SHARES, "app01", None, {"pods": "/srv/a/pods"})
        self.assertEqual(FILTERS.new_on_share(now, moved, "pods"), ["cache:70502", "demo:70501"])

    def test_the_role_writes_only_in_a_run_and_before_its_first_change(self):
        tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        names = [task["name"] for task in tasks]
        at = names.index("Stop when a service can't write on a share that is new to it")
        self.assertLess(at, names.index("Stop what this host has no more"))
        self.assertGreater(at, names.index("Stop when a share is described no more and something that runs needs it"))
        self.assertTrue(tasks[at]["when"].startswith("not ansible_check_mode"))
        self.assertNotIn("check_mode", tasks[at])


class NoNoteTests(unittest.TestCase):
    """A container as root, and any service on a host without shares: the entry's host alone decides."""

    JOB = {"name": "demo", "host": "app01", "runs_as_root": "it needs it", "parts": ["config", "secrets"], "started_by": "timer"}

    def test_it_starts_whatever_the_storage_and_the_name_say(self):
        for fields, shares in ((self.JOB, SHARES), (self.JOB, {}), (entry(**LOCAL), {})):
            for state in ({}, {"pods": False, "scratch": False, "points_here": False}, {"note": "app02"}, {"note": PL.Silent("x")}):
                with self.subTest(shares=bool(shares), state=state):
                    self.assertEqual(PL.decide(Machine(fields, shares=shares, **state), "demo")[:2], (True, False))
        self.assertEqual(PL.decide(Machine({**self.JOB, "host": "app02"}), "demo")[:2], (False, False))

    def test_a_wrong_file_system_still_refuses(self):
        fields = entry(local={"data": {"reason": "cannot-run-from-nas", "proof": "x"}, "config": {"reason": "runs-without-nas"}})
        self.assertFalse(PL.decide(Machine(fields, shares={}, types={"/local/pods/demo/data": "nfs4"}), "demo")[0])

    def test_what_its_timer_starts_nobody_else_starts(self):
        asked, started = [], []
        state = lambda unit: asked.append(unit) or {"LoadState": "loaded", "ActiveState": "inactive", "ExecMainStartTimestampMonotonic": "0"}  # noqa: E731
        PL.try_again(Machine(self.JOB, entry(name="other", uid=70502, **LOCAL), shares={}), state, started.append)
        self.assertEqual((asked, started), (["other.service"], ["other.service"]))

    def test_there_is_no_note_to_take(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(PL.take(Machine(self.JOB), "demo"), 1)
        self.assertIn("has no note", err.getvalue())

    def test_the_day_when_the_share_comes(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(PL.PLACES, {"pods": tmp}):
            folder = Path(tmp, "demo")
            self.assertIn("made", PL.make_service("demo", os.getuid(), "app01", False, held=False, first=True))
            self.assertEqual((folder / "holder").read_text(), "app01\n")
            PL.make_service("demo", os.getuid(), "app01", False, first=True)  # a run that was cut off before it could remember
            for name, text in (("data", None), ("holder", "app02\n")):
                with self.subTest(name=name):
                    if text:
                        (folder / name).write_text(text)
                    else:
                        (folder / name).mkdir()
                    with self.assertRaisesRegex(LookupError, "has a folder of it already"):
                        PL.make_service("demo", os.getuid(), "app01", False, first=True)
                    if not text:
                        (folder / name).rmdir()

    def test_what_the_host_remembers(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(PL, "HELD", Path(tmp, "held")):
            host = PL.Host.__new__(PL.Host)
            self.assertFalse(host.held_without_a_note("demo"))
            host.remember("demo", True, note=False)
            self.assertTrue(host.held_last("demo") and host.held_without_a_note("demo"))
            host.remember("demo", True)
            self.assertTrue(host.held_last("demo"))
            self.assertFalse(host.held_without_a_note("demo"))


class ExportTests(unittest.TestCase):
    def test_a_copy_only_where_the_service_is(self):
        fields = entry(parts=["data", "export"], local={"data": {"reason": "runs-without-nas"}})
        for machine, code, text in (({}, 0, ""), ({"pods": False}, 1, "NO COPY of demo"), ({"note": "app02"}, 1, "the note names app02"),
                                    ({"note": None}, 1, "nobody")):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(PL.export_ready(Machine(fields, **machine), "demo"), code)
            self.assertIn(text, err.getvalue())


class IntervalTests(unittest.TestCase):
    """How often a host tries again (podman_pod_try_again_seconds)."""

    def timer(self, seconds):
        env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(ROLE / "templates")), undefined=jinja2.StrictUndefined, trim_blocks=True)
        env.filters.update(FILTERS.FilterModule().filters())
        text = env.get_template("try-again.timer.j2").render(pod_layout_try_again_seconds=seconds)
        self.assertTrue(text.startswith("# Written by Ansible"))
        return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)

    def test_only_the_repeated_tries_follow_it(self):
        for seconds, every, accuracy in ((None, "600", "30"), (60, "60", "5"), (300, "300", "15"), (3600, "3600", "30")):
            found = self.timer(seconds)
            self.assertEqual((found["OnBootSec"], found["OnUnitInactiveSec"], found["AccuracySec"]), ("60", every, accuracy))
            self.assertNotIn("minute", found["Description"])

    def test_what_is_refused(self):
        for seconds in (59, 3601, 0, -5, True, "600", 600.0, "ten minutes"):
            self.assertIn("a whole number from 60 to 3600", "; ".join(FILTERS.pod_layout_errors([], {}, None, seconds)), seconds)
        for seconds in (None, 60, 600, 3600):
            self.assertEqual(FILTERS.pod_layout_errors([], {}, None, seconds), [])

    def test_a_changed_one_starts_the_timer_again_and_nothing_else(self):
        tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        restarted = [task for task in tasks if "restarted" in str(task)]
        self.assertEqual([task["ansible.builtin.systemd_service"]["name"] for task in restarted], ["pod-layout-try-again.timer"])


class StorageRehearsalTests(unittest.TestCase):
    def test_it_serves_one_address_only(self):
        """Its value goes through a shell, and without one the server would export to everybody."""
        from ansible.plugins.test import core
        [play] = yaml.safe_load((ROOT / "orchestration/ansible/playbooks/test-pod-layout-storage.yml").read_text())
        [task] = [task for task in play["tasks"] if task["name"] == "Require the other guest's address"]
        env = jinja2.Environment()
        env.tests.update(core.TestModule().tests())

        def passes(step, **given):
            asked = env.compile_expression(task["when"])(rehearsal_step=step, **given)
            return not asked or env.compile_expression(task["ansible.builtin.assert"]["that"])(rehearsal_step=step, **given)
        for step in ("serve", "silent"):
            self.assertTrue(passes(step, rehearsal_client="192.0.2.7"))
            for wrong in ("", "192.0.2", "192.0.2.256", "192.0.2.0/24", "guest", "192.0.2.7 *", "192.0.2.7;id", "192.0.2.7\n", "$(id)", None):
                self.assertFalse(passes(step, rehearsal_client=wrong), wrong)
            self.assertFalse(passes(step))
        self.assertTrue(passes("empty"))
        self.assertFalse(passes("empty", rehearsal_client="1;id"))


class EntryTests(unittest.TestCase):
    def test_a_right_one_and_what_the_host_gets(self):
        service = entry(parts=["config", "secrets", "data", "cache", "export", "tmp"], cache_max_gb=5, tmp_max_gb=1,
                        local={"data": {"reason": "runs-without-nas"}})
        self.assertEqual(FILTERS.pod_layout_errors([service], SHARES), [])
        found = FILTERS.pod_layout_settings([service, entry(name="other", host="app02", uid=70502)], SHARES, "app01")
        self.assertEqual(list(found["services"]), ["demo"])
        self.assertEqual(found["services"]["demo"]["parts"], {"config": "pods", "secrets": "local", "data": "local", "cache": "scratch",
                                                              "export": "pods", "tmp": "local"})
        json.dumps(found)

    def test_what_is_refused(self):
        cases = (({"uid": 1000}, "70500 to 70999"), ({"name": "De mo"}, "one label"), ({"parts": ["logs"]}, "parts is a list"),
                 ({"typo": 1}, "unknown typo"), ({"local": {"data": {"reason": "it is a database"}}}, "a part and its reason"),
                 ({"local": {"data": {"reason": "cannot-run-from-nas"}}}, "the proof is missing"), ({"parts": ["cache"]}, "cache_max_gb"),
                 ({"tmp_max_gb": 1}, "tmp_max_gb"),
                 ({"parts": ["cache"], "cache_max_gb": 1, "local": {"cache": {"reason": "runs-without-nas"}}}, "have their place"))
        for fields, text in cases:
            with self.subTest(fields=fields):
                self.assertIn(text, "; ".join(FILTERS.pod_layout_errors([entry(**fields)], SHARES)))
        self.assertIn("no other service has", "; ".join(FILTERS.pod_layout_errors([entry(), entry(name="b")], SHARES)))
        self.assertIn("config, data belongs on /vol/pods, and there is no share", "; ".join(FILTERS.pod_layout_errors([entry()], {})))
        self.assertIn("the share for /vol/pods is missing", "; ".join(FILTERS.pod_layout_errors([], {"scratch": SHARES["scratch"]})))

    def test_a_host_without_shares_has_local_services_only(self):
        local = entry(parts=["config", "secrets", "data", "export"], database={"part": "data", "copied_with": "sqlite3 .backup"}, **LOCAL)
        self.assertEqual(FILTERS.pod_layout_errors([local], {}), [])
        found = FILTERS.pod_layout_settings([local], {}, "app01")["services"]["demo"]
        self.assertEqual((found["note"], found["no_copy"], found["parts"]), (False, True, {"config": "local", "secrets": "local", "data": "local"}))
        found = FILTERS.pod_layout_settings([local], SHARES, "app01")["services"]["demo"]
        self.assertEqual((found["note"], found["no_copy"], found["parts"]["export"]), (True, False, "pods"))

    def test_a_container_as_root(self):
        job = {"name": "job", "host": "app01", "runs_as_root": "certbot wants it", "parts": ["config", "secrets"], "started_by": "timer", "makes_secrets": "it makes the keys"}
        for shares in ({}, SHARES):
            self.assertEqual(FILTERS.pod_layout_errors([job], shares), [])
            found = FILTERS.pod_layout_settings([job], shares, "app01")["services"]["job"]
            self.assertEqual((found["uid"], found["note"], found["timer"], found["parts"]), (0, False, True, {"config": "local", "secrets": "local"}))
        for change, text in (({"runs_as_root": True}, "the reason, in words"), ({"uid": 70501}, "uid is not for"), ({"parts": ["secrets", "cache"]}, "all local"),
                             ({"local": {"config": {"reason": "runs-without-nas"}}}, "local is not for"), ({"started_by": "hand"}, "started_by is timer"),
                             ({"parts": ["config"]}, "it needs secrets/"), ({"makes_secrets": ""}, "makes_secrets is the reason"),
                             ({"host_files": {"/etc/../root": "x"}}, "host_files names"), ({"host_files": {"/etc/ssl/certs": ""}}, "host_files names"), ({"host_files": ["/etc"]}, "host_files names")):
            with self.subTest(change=change):
                self.assertIn(text, "; ".join(FILTERS.pod_layout_errors([{**job, **change}], SHARES)))
        for folder in ("/etc/ssl/certs", "/usr/share/zoneinfo", "/etc/pki/ca-trust/extracted"):
            self.assertEqual(FILTERS.pod_layout_errors([{**job, "host_files": {folder: "it needs it"}}], {}), [])

    def test_no_folder_with_keys_is_a_file_of_the_host(self):
        for folder in ("/etc/letsencrypt", "/etc/letsencrypt/live", "/etc/ssl/private", "/etc/ssl", "/etc", "/local/pods/other/secrets", "/vol/pods/other/data", "/var/lib/cert_get_put/production", "/root/.ssh", "/etc/ssh"):
            with self.subTest(folder=folder):
                service = entry(parts=["config"], local={"config": {"reason": "runs-without-nas"}}, host_files={folder: "it needs it"})
                self.assertIn("where keys or other secrets lie", "; ".join(FILTERS.pod_layout_errors([service], SHARES)))

    def test_a_host_stops_what_goes_before_it_asks_about_what_comes(self):
        """Two hosts that swap services run each task together: otherwise each would find the other's service still there."""
        names = [task["name"] for task in yaml.safe_load((ROLE / "tasks/main.yml").read_text())]
        order = [names.index(name) for name in ("Stop what this host has no more", "Ask the other hosts about a service that is new here", "Write which services this host has")]
        self.assertEqual(order, sorted(order))

    def test_what_a_host_has_no_more(self):
        before = FILTERS.pod_layout_settings([entry(unit="demo-app"), entry(name="other", uid=70502)], SHARES, "app01")
        now = FILTERS.pod_layout_settings([entry(host="app02"), entry(name="other", uid=70502)], SHARES, "app01")
        self.assertEqual(FILTERS.gone(before, now), ["demo-app"])
        self.assertEqual(FILTERS.gone({}, now), [])

    def test_the_name_of_a_mount_unit(self):
        self.assertEqual(FILTERS.mount_unit("/local/pods/my-demo/tmp"), "local-pods-my\\x2ddemo-tmp.mount")


if __name__ == "__main__":
    unittest.main()
