"""The three base folders of the pod layout are settings (docs/specifications/technical-specification.md#the-pod-layout)."""

import contextlib
import io
from pathlib import Path
import re
import subprocess
import unittest

from test_pod_layout import FILTERS, LOCAL, PL, SHARES, Machine, entry

ROOT = Path(__file__).resolve().parents[1]
RULES = "orchestration/ansible/roles/pod_layout/filter_plugins/pod_layout.py"
WRITTEN_OUT = re.compile(r"/vol/pods|/vol/scratch|/local/pods")
REHEARSALS = re.compile(r"orchestration/ansible/playbooks/(?:files/)?test-")
OTHER = {"pods": "/srv/lab/pods", "scratch": "/srv/lab/scratch", "local": "/opt/lab-pods/local"}


class RuleTests(unittest.TestCase):
    def test_only_the_rules_write_them_out(self):
        """A role, a program or an example that names one of them would ignore another installation's."""
        done = subprocess.run(["git", "-c", f"safe.directory={ROOT}", "ls-files", "-z", "orchestration", "scripts", "services", "metadata", "Makefile"],
                              cwd=ROOT, capture_output=True, text=True, check=True)
        found = {name for name in done.stdout.split("\0") if name and not name.endswith(".md") and not REHEARSALS.match(name)
                 and (ROOT / name).is_file() and WRITTEN_OUT.search((ROOT / name).read_text(errors="replace"))}
        self.assertEqual(found, {RULES})

    def test_the_role_registers_nothing_under_a_settings_name(self):
        """The second use of the role in one run would get the task's result instead of the setting."""
        role = ROOT / "orchestration/ansible/roles/pod_layout"
        settings = set(re.findall(r"^(pod_layout_\w+):", (role / "defaults/main.yml").read_text(), re.M))
        taken = {name for path in (role / "tasks").glob("*.yml") for name in re.findall(r"register: (\w+)|^    (pod_layout_\w+): ", path.read_text(), re.M) for name in name if name}
        self.assertIn("pod_layout_folders", settings)
        self.assertEqual(settings & taken, set())

    def test_an_installation_that_sets_nothing_has_the_default_ones(self):
        for given in (None, {}):
            self.assertEqual(FILTERS.folder_errors(given), [])
            self.assertEqual(FILTERS.pod_folders(given), {"pods": "/vol/pods", "scratch": "/vol/scratch", "local": "/local/pods"})
        self.assertEqual(FILTERS.pod_layout_settings([], {}, "app01")["folders"], FILTERS.FOLDERS)

    def test_others(self):
        self.assertEqual(FILTERS.folder_errors(OTHER), [])
        self.assertEqual(FILTERS.pod_folders({"local": "/srv/pods"}), {**FILTERS.FOLDERS, "local": "/srv/pods"})
        self.assertEqual(FILTERS.pod_layout_errors([entry(**LOCAL)], {}, OTHER), [])
        self.assertIn("config, data belongs on /srv/lab/pods", "; ".join(FILTERS.pod_layout_errors([entry()], {}, OTHER)))

    def test_what_is_refused(self):
        for given, why in (*(({"local": path}, "the system's own") for path in ("/etc/pods", "/usr/local/pods", "/var/lib/containers", "/var/lib/pods", "/run/pods", "/home/pods/x", "/tmp/pods")),
                           *(({"local": path}, "a full path of two folders or more") for path in ("/pods", "/", "srv/pods", "/srv/../etc", "/srv/pods/", "/srv//pods", "/srv/my pods", "/srv/$x", "/srv/.pods", 5, None, "/srv/pods\n")),
                           ({"local": "/vol/pods"}, "is in"), ({"local": "/vol/pods/local"}, "local is in pods"), ({"pods": "/local/pods/shared"}, "pods is in local"),
                           ({"home": "/srv/x"}, "names pods, scratch, local"), (["/srv/x"], "names pods, scratch, local")):
            with self.subTest(given=given):
                self.assertIn(why, "; ".join(FILTERS.folder_errors(given)))
                self.assertIn(why, "; ".join(FILTERS.pod_layout_errors([], {}, given)))

    def test_no_container_reads_another_ones_base_folder(self):
        for path in ("/opt/lab-pods", "/opt/lab-pods/local/other/secrets"):
            errors = "; ".join(FILTERS.pod_layout_errors([entry(**LOCAL, host_files={path: "it wants it"})], {}, OTHER))
            self.assertIn("where keys or other secrets lie", errors)


class ChangeTests(unittest.TestCase):
    """A host remembers its base folders. With files in the old one, another one is refused."""

    def changed(self, before, given, left=None):
        return "; ".join(FILTERS.changed_folders(before, FILTERS.pod_layout_settings([], {}, "app01", None, given), left))

    def test_it(self):
        with_service = FILTERS.pod_layout_settings([entry(**LOCAL)], SHARES, "app01")
        empty = FILTERS.pod_layout_settings([], SHARES, "app01")
        from_before = {name: value for name, value in with_service.items() if name != "folders"}  # as a host has it that knew no setting
        self.assertEqual(self.changed({}, OTHER), "")  # a new host
        self.assertEqual(self.changed(with_service, {}), "")
        self.assertEqual(self.changed(from_before, None), "")
        for before in (with_service, from_before):
            said = self.changed(before, {"local": "/srv/pods"})
            for part in ("this host has /local/pods for local", "names /srv/pods now", "the files of demo", "Set it back to /local/pods"):
                self.assertIn(part, said)
            self.assertIn("this host has /vol/pods for pods", self.changed(before, {"pods": "/srv/pods"}))
        self.assertEqual(self.changed(empty, OTHER), "")
        self.assertEqual(self.changed({**with_service, "shares": []}, {"pods": "/srv/pods"}), "")  # no share, so nothing is there
        # A service that went to another host left its files here, and may come back.
        self.assertIn("the files of gone-one", self.changed(empty, OTHER, ["/local/pods/gone-one"]))
        self.assertEqual(self.changed(empty, {"pods": "/srv/pods"}, ["/local/pods/gone-one"]), "")


class DiskTests(unittest.TestCase):
    """Local is what the file system says, not what the path says."""

    def test_no_start_with_a_local_part_on_network_storage(self):
        secrets = entry(parts=["config", "secrets"], local={"config": {"reason": "runs-without-nas"}})
        path = "/local/pods/demo/secrets"
        for machine in ({"types": {path: "nfs4"}}, {"types": {path: "cifs"}}, {"types": {path: ""}}, {"types": {path: "tmpfs"}},
                        {"links": {path: "/mnt/x"}, "types": {"/mnt/x": "nfs"}}):
            for shares in ({}, SHARES):
                with self.subTest(machine=machine):
                    ok, again, why = PL.decide(Machine(secrets, shares=shares, held=True, **machine), "demo")
                    self.assertEqual((ok, again), (False, False))
                    self.assertIn(f"{path} has to be on a disk of this host", why)
        self.assertTrue(PL.decide(Machine(secrets, shares={}), "demo")[0])

    def test_tmp_and_a_folder_that_gives_no_answer(self):
        fields = entry(parts=["tmp"], tmp_max_gb=1)
        self.assertFalse(PL.decide(Machine(fields, shares={}, types={"/local/pods/demo/tmp": "nfs"}), "demo")[0])
        machine = Machine(fields, shares={})
        machine.leads_to = lambda path: (_ for _ in ()).throw(PL.Silent("no answer within 5 seconds"))
        self.assertEqual(PL.decide(machine, "demo")[:2], (False, True))

    def test_no_folder_is_made_there(self):
        err = io.StringIO()
        machine = Machine(entry(**LOCAL), shares={}, types={"/local/pods/demo/data": "nfs"})
        with contextlib.redirect_stderr(err):
            self.assertEqual(PL.folders(machine, False), 1)
        self.assertIn("has to be on a disk of this host", err.getvalue())
        self.assertEqual(machine.remembered, [])

    def test_the_base_folder_before_anything_is_written(self):
        for machine, why in (({}, ""), ({"types": {"/srv/pods": "nfs"}}, "it is on nfs"), ({"links": {"/srv/pods": "/data/pods"}}, "leads to /data/pods"),
                             ({"types": {"/srv/pods": "overlay"}}, "it is on overlay")):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(PL.main(["disk", "/srv/pods"], Machine(**machine)), 1 if why else 0)
            self.assertIn(why, err.getvalue())

    def test_the_mount_units_name(self):
        for path in ("/vol/pods", "/srv/lab-x/pods_1.a"):
            self.assertEqual(PL.mount_unit(path), FILTERS.mount_unit(path))


if __name__ == "__main__":
    unittest.main()
