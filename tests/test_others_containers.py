"""make validate SERVICE=podman: containers of other accounts than root's on a Podman host (playbooks/files/others-containers.py)."""

import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
PLAYBOOKS = ROOT / "orchestration/ansible/playbooks"
loader = importlib.machinery.SourceFileLoader("others_containers", str(PLAYBOOKS / "files/others-containers.py"))
OC = importlib.util.module_from_spec(importlib.util.spec_from_loader("others_containers", loader))
loader.exec_module(OC)
STORAGE = ".local/share/containers/storage"


class LookTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in ("proc", "homes", "run", "linger"):
            (self.root / name).mkdir()
        (self.root / "subuid").write_text("ann:100000:65536\nsvc:165536:65536\n")
        for name, place in (("PROC", "proc"), ("SUBUID", "subuid"), ("RUN_USER", "run"), ("LINGER", "linger"), ("HOMES", "homes")):
            self.enterContext(mock.patch.object(OC, name, str(self.root / place)))
        self.people = {"root": (0, "/bin/bash"), "daemon": (1, "/usr/sbin/nologin"), "ann": (1000, "/bin/bash"), "svc": (999, "/usr/sbin/nologin")}
        self.enterContext(mock.patch.object(OC.pwd, "getpwall", lambda: [self.entry(name) for name in self.people]))
        self.directory = {}  # accounts that a list of all accounts doesn't show
        self.enterContext(mock.patch.object(OC.pwd, "getpwuid", lambda uid: self.entry({number: name for name, (number, _) in self.directory.items()}[uid])))
        self.enterContext(mock.patch.object(OC.pwd, "getpwnam", lambda name: self.entry(name)))
        for name in ("root", "ann", "svc"):
            (self.root / "homes" / name).mkdir()
        self.owners, real = {}, os.lstat  # {home: number} of those that the lists above don't tell

        def owned(path, *more, **options):
            found, name = real(path, *more, **options), Path(path).name
            if Path(path).parent != self.root / "homes":
                return found
            return mock.Mock(st_uid={**{one: number for one, (number, _) in {**self.people, **self.directory}.items()}, **self.owners}[name], st_mode=found.st_mode)
        self.enterContext(mock.patch.object(OC.os, "lstat", owned))

    def entry(self, name):
        number, shell = {**self.directory, **self.people}[name]
        return pwd.struct_passwd((name, "x", number, number, "", str(self.root / "homes" / name), shell))

    def containers(self, account, *names, driver="overlay", file="containers.json"):
        path = self.root / "homes" / account / STORAGE / f"{driver}-containers" / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps([{"id": f"{number:064x}", "names": [name] if name else None, "metadata": "an invented secret"} for number, name in enumerate(names, 10)]))
        return path

    def process(self, number, uid, comm="conmon", *words):
        folder = self.root / "proc" / str(number)
        folder.mkdir()
        (folder / "comm").write_text(comm + "\n")
        (folder / "cmdline").write_text("\0".join(["/usr/bin/conmon", "--api-version", "1", *words, ""]))
        real = os.stat
        patched = lambda path, *more, **options: mock.Mock(st_uid=uid) if str(path) == str(folder) else before(path, *more, **options)  # noqa: E731
        before = OC.os.stat if OC.os.stat is not real else real
        self.enterContext(mock.patch.object(OC.os, "stat", patched))

    def look(self, *folders):
        found = OC.look(folders)
        self.assertNotIn("invented secret", json.dumps(found))
        return [(one["account"], one["name"], one["state"]) for one in found["found"]], {one["account"]: one["why"] for one in found["unknown"]}

    def test_nobody_has_any(self):
        self.containers("root", "roots-own")
        self.assertEqual(self.look(), ([], {}))

    def test_running_and_stopped_ones(self):
        self.containers("ann", "mine", "older", None)
        self.containers("svc", "job", driver="vfs")
        self.process(101, 1000, "conmon", "-c", "a" * 64, "-n", "mine", "--exit-dir", "/x")
        self.process(102, 0, "conmon", "-n", "roots-own")
        self.process(103, 1000, "bash", "-n", "no-container")
        # One without a name is called by the beginning of its number.
        self.assertEqual(self.look()[0], [("ann", f"{12:064x}"[:12], "stopped"), ("ann", "mine", "running"), ("ann", "older", "stopped"), ("svc", "job", "stopped")])

    def test_one_that_was_started_with_rm_is_in_a_list_of_its_own(self):
        self.containers("ann", "kept")
        self.containers("ann", "for-once", file="volatile-containers.json")
        self.assertEqual(self.look()[0], [("ann", "for-once", "stopped"), ("ann", "kept", "stopped")])
        # A damaged list hides nothing of the other one.
        self.containers("ann", "kept").write_text("half a li")
        found, unknown = self.look()
        self.assertEqual((found, list(unknown)), ([("ann", "for-once", "stopped")], ["ann"]))

    def test_an_account_of_the_directory_that_is_not_logged_in(self):
        """By the owner of its home. One whose owner nobody knows is called by its number."""
        self.directory = {"bob": (5000, "/bin/bash")}
        for name in ("bob", "gone", "roots-folder"):
            (self.root / "homes" / name).mkdir()
            self.containers(name, f"in-{name}")
        self.owners = {"gone": 6000, "roots-folder": 0}
        self.assertEqual(self.look(), ([("6000", "in-gone", "stopped"), ("bob", "in-bob", "stopped")], {}))

    def test_a_folder_of_homes_that_only_a_setting_names(self):
        """Nobody whose home is there is logged in, so only the setting leads to it."""
        elsewhere = self.root / "people"
        path = elsewhere / "bob" / STORAGE / "overlay-containers/containers.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps([{"id": "1" * 64, "names": ["bobs"]}]))
        self.assertEqual(self.look(), ([], {}))
        me = os.stat(elsewhere / "bob").st_uid
        for name in (str(elsewhere), f"{elsewhere}/"):
            if me:
                self.directory = {"bob": (me, "/bin/bash")}
                self.assertEqual(self.look(name), ([("bob", "bobs", "stopped")], {}))
        # One that isn't there is named, other than a folder that is only a likely place.
        gone = f"{self.root}/gone"
        self.assertEqual(self.look(gone), ([], {"whoever has a home there and isn't logged in": f"{gone}: No such file or directory"}))
        with mock.patch.object(OC, "HOMES", gone):
            self.assertEqual(self.look(), ([], {}))

    def test_links_among_the_homes(self):
        """One that leads to itself costs the others nothing, and a home with two names is reported once."""
        self.directory = {"bob": (5000, "/bin/bash")}
        self.owners = {"loop": 0, "bobs-too": 5000, "anns-too": 1000}
        (self.root / "homes/bob").mkdir()
        self.containers("bob", "bobs")
        self.containers("ann", "anns")
        (self.root / "homes/loop").symlink_to(self.root / "homes/loop")
        (self.root / "homes/bobs-too").symlink_to(self.root / "homes/bob")
        (self.root / "homes/anns-too").symlink_to(self.root / "homes/ann")
        real, number = os.stat, {"bobs-too": 5000, "anns-too": 1000}

        def owned(path, *more, **options):
            found = real(path, *more, **options)
            return mock.Mock(st_uid=number[Path(path).name], st_mode=found.st_mode, st_dev=found.st_dev, st_ino=found.st_ino) if Path(path).name in number else found
        with mock.patch.object(OC.os, "stat", owned):
            found, unknown = self.look()
        self.assertEqual(found, [("ann", "anns", "stopped"), ("bob", "bobs", "stopped")])
        self.assertEqual(unknown, {"whoever has this home": f"{self.root}/homes/loop: Too many levels of symbolic links"})

    def test_homes_that_nobody_can_list_are_named(self):
        real = os.listdir
        with mock.patch.object(OC.os, "listdir", side_effect=lambda path: (_ for _ in ()).throw(PermissionError(13, "Permission denied")) if str(path) == str(self.root / "homes") else real(path)):
            self.assertEqual(self.look(), ([], {"whoever has a home there and isn't logged in": f"{self.root}/homes: Permission denied"}))

    def test_one_that_runs_is_seen_wherever_its_list_is(self):
        """Of an account that only the directory knows, and of one that nobody knows."""
        self.directory = {"bob": (5000, "/bin/bash")}
        self.process(101, 5000, "conmon", "-n", "bobs")
        self.process(102, 6000, "conmon", "-c", "b" * 64)
        with mock.patch.object(OC.pwd, "getpwuid", side_effect=lambda uid: self.entry("bob") if uid == 5000 else (_ for _ in ()).throw(KeyError(uid))):
            found, unknown = self.look()
        self.assertEqual(found, [("6000", "b" * 12, "running"), ("bob", "bobs", "running")])
        self.assertEqual(list(unknown), ["bob"])  # its home isn't here

    def test_accounts_of_the_directory_that_are_logged_in_or_linger(self):
        self.directory = {"bob": (5000, "/bin/bash"), "eve": (5001, "/bin/bash")}
        for name in self.directory:
            (self.root / "homes" / name).mkdir()
            self.containers(name, f"{name}s")
        (self.root / "run/5000").mkdir()
        (self.root / "linger/eve").touch()
        self.assertEqual(self.look()[0], [("bob", "bobs", "stopped"), ("eve", "eves", "stopped")])

    def test_what_nobody_could_look_at_is_not_none(self):
        (self.root / "homes/svc").rmdir()
        self.containers("ann", "x").write_text("half a li")
        found, unknown = self.look()
        self.assertEqual(found, [])
        self.assertEqual(unknown, {"ann": f"{self.root}/homes/ann: its list can't be read", "svc": f"{self.root}/homes/svc: No such file or directory"})  # daemon starts nothing
        real = os.listdir
        with mock.patch.object(OC.os, "listdir", side_effect=lambda path: (_ for _ in ()).throw(PermissionError(13, "Permission denied")) if "/ann/" in str(path) else real(path)):
            self.assertIn("Permission denied", self.look()[1]["ann"])
        # The folder of the lists alone is closed.
        opened = open
        with mock.patch.object(OC, "open", lambda path, *more, **options: (_ for _ in ()).throw(PermissionError(13, "Permission denied")) if "/ann/" in str(path) else opened(path, *more, **options), create=True):
            self.assertIn("Permission denied", self.look()[1]["ann"])

    def test_a_silent_home_holds_nothing_up(self):
        real = os.stat

        def silent(path, *more, **options):
            if str(path).endswith(("/homes/ann", "/homes/svc")):
                time.sleep(60)
            return real(path, *more, **options)
        began = time.monotonic()
        with mock.patch.object(OC.os, "stat", silent), mock.patch.multiple(OC, SECONDS=0.5, TOGETHER=0.7):
            unknown = self.look()[1]
        self.assertLess(time.monotonic() - began, 10)
        self.assertEqual(sorted(unknown), ["ann", "svc"])
        self.assertIn("no answer within 0.5 seconds", unknown["ann"])

    def test_a_look_that_cannot_be_ended_does_not_hold_the_output_open(self):
        """Whoever started the program, as Ansible does, waits until everybody has closed its output."""
        program = f"""
import importlib.util, os, time
spec = importlib.util.spec_from_file_location("oc", {str(PLAYBOOKS / "files/others-containers.py")!r})
oc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(oc)
oc.os.kill = lambda *given: None  # as with a process that waits for storage
print(oc.limited(lambda: time.sleep(20), 0.5))
"""
        began = time.monotonic()
        done = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True, check=True)
        self.assertLess(time.monotonic() - began, 10)
        self.assertIn("no answer within 0.5 seconds", done.stdout)

    def test_it_reads_only_the_list(self):
        self.containers("ann", "mine")
        (self.root / "homes/ann/private").write_text("x")
        opened, real = [], open

        def noted(path, *more, **options):
            opened.append(str(path))
            return real(path, *more, **options)
        with mock.patch.object(OC, "open", noted, create=True):
            self.assertEqual(OC.listed(str(self.root / "homes/ann")), (["mine"], "", [(there := os.stat(self.root / "homes/ann")).st_dev, there.st_ino]))
        self.assertEqual(opened, [f"{self.root}/homes/ann/{STORAGE}/overlay-containers/{name}" for name in ("containers.json", "volatile-containers.json")])


@unittest.skipUnless(shutil.which("ansible-playbook"), "needs Ansible")
class PlaybookTests(unittest.TestCase):
    NAMES = ("Look for containers of other accounts", "Require an answer to that", "Say whose containers nobody could look for", "Require that only root has containers here")

    def run_it(self, program, **settings):
        """The playbook's own tasks, with a stand-in for the program."""
        tasks = [task for task in yaml.safe_load((PLAYBOOKS / "validate-podman-services.yml").read_text())[0]["tasks"] if task["name"] in self.NAMES]
        self.assertEqual([task["name"] for task in tasks], list(self.NAMES))
        self.assertTrue((PLAYBOOKS / tasks[0]["ansible.builtin.script"]["cmd"].split()[0]).is_file())
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "files").mkdir()
            (Path(folder) / tasks[0]["ansible.builtin.script"]["cmd"].split()[0]).write_text(program)
            (Path(folder) / "play.yml").write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "vars": settings, "tasks": tasks}]))
            done = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", "--check", str(Path(folder) / "play.yml")], capture_output=True, text=True, check=False)
        return done.returncode, " ".join((done.stdout + done.stderr).split())

    def test_what_a_person_sees(self):
        answer = {"found": [{"account": "ann", "name": "mine", "state": "running"}, {"account": "svc", "name": "job", "state": "stopped"}], "unknown": [{"account": "bob", "why": "/home/bob: no answer within 5 seconds"}]}
        code, said = self.run_it(f"print({json.dumps(json.dumps(answer))})")
        self.assertNotEqual(code, 0)
        self.assertIn("and other accounts have: mine of ann (running), job of svc (stopped). Look what it is for", said)
        self.assertIn("NOT LOOKED AT", said)
        self.assertIn("bob: /home/bob: no answer within 5 seconds", said)
        code, said = self.run_it(f"print({json.dumps(json.dumps({**answer, 'found': []}))})")
        self.assertEqual(code, 0, said)
        self.assertIn("NOT LOOKED AT", said)
        code, said = self.run_it(f"print({json.dumps(json.dumps({'found': [], 'unknown': []}))})")
        self.assertEqual((code, "NOT LOOKED AT" in said), (0, False), said)

    def test_the_program_gets_the_folders_that_hold_homes(self):
        program = "import json, sys; print(json.dumps({'found': [], 'unknown': [{'account': 'given', 'why': '+'.join(sys.argv[1:])}]}))"
        for settings, given in (({}, "/home"), ({"podman_home_folders": None}, "/home"), ({"podman_home_folders": ["/srv/people", "/home"]}, "/srv/people+/home")):
            code, said = self.run_it(program, **settings)
            self.assertEqual(code, 0, said)
            self.assertIn(f"given: {given}'", said)

    def test_a_look_that_breaks_off_is_no_good_end(self):
        code, said = self.run_it("import sys; sys.exit('an invented error')")
        self.assertNotEqual(code, 0)
        self.assertIn("Nobody knows whether another account has containers here", said)
        self.assertIn("an invented error", said)


if __name__ == "__main__":
    unittest.main()
