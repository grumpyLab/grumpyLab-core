"""On Ubuntu the base removes snap completely, but never a snap that somebody installed (grumpyLab-core#421)."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ANSIBLE = ROOT / "orchestration/ansible"
ROLE = ANSIBLE / "roles/common_baseline"


class NoSnapTests(unittest.TestCase):
    """tasks/snap.yml on folders of this test. apt is left out: the test machine has nothing to purge."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folders = [self.root / name for name in ("snap", "var-snap", "lib-snapd", "cache-snapd")]
        for folder in self.folders:
            folder.mkdir()
        (self.root / "findmnt").write_text(f"#!/bin/sh\ncat {self.root}/mounts\n")
        (self.root / "findmnt").chmod(0o755)
        (self.root / "mounts").write_text("/ /dev/sda1\n")

    def snaps(self, *names):
        folder = self.root / "lib-snapd/snaps"
        folder.mkdir(exist_ok=True)
        for name in names:
            (folder / name).write_text("")

    def run_tasks(self, purge=True, *extra):
        tasks = yaml.safe_load((ROLE / "tasks/snap.yml").read_text().replace("/var/lib/snapd/snaps", str(self.root / "lib-snapd/snaps")))
        apt = next(task for task in tasks if "ansible.builtin.apt" in task)
        self.assertEqual(apt.pop("ansible.builtin.apt"), {"name": "snapd", "state": "absent", "purge": True})
        # What the package's own purge does to its folder.
        apt["ansible.builtin.command"] = f"rm -rf {self.root}/lib-snapd/snaps" if purge else "true"
        play = [{"hosts": "all", "gather_facts": False, "connection": "local", "tasks": tasks}]
        (self.root / "play.yml").write_text(yaml.safe_dump(play))
        values = {"common_baseline_snap_preference": str(self.root / "preference"), "common_baseline_snap_folders": [str(f) for f in self.folders]}
        run = subprocess.run(["ansible-playbook", "-i", "app01,", str(self.root / "play.yml"), "-e", json.dumps(values), *extra], cwd=ANSIBLE,
                             capture_output=True, text=True, env={**os.environ, "PATH": f"{self.root}:{os.environ['PATH']}"})
        return run.returncode, " ".join((run.stdout + run.stderr).split())

    def test_the_base_snaps_go_with_every_folder(self):
        self.snaps("snapd_28332.snap", "core_17292.snap", "core24_1.snap", "bare_5.snap")
        code, said = self.run_tasks()
        self.assertEqual(code, 0, said)
        self.assertEqual([folder for folder in self.folders if folder.exists()], [])
        self.assertIn("Package: snapd\nPin: release *\nPin-Priority: -10\n", (self.root / "preference").read_text())

    def test_somebodys_snap_stops_it_before_anything_goes(self):
        self.snaps("snapd_28332.snap", "core22_7.snap", "lxd_1.snap", "lxd_2.snap", "my-tool_x1.snap")
        code, said = self.run_tasks()
        self.assertNotEqual(code, 0)
        self.assertIn("would delete: lxd, my-tool. Snap was left as it is", said)
        self.assertFalse((self.root / "preference").exists())
        self.assertTrue(all(folder.exists() for folder in self.folders))

    def test_what_is_left_is_named_and_never_deleted(self):
        (self.root / "var-snap/data").write_text("somebody's")
        code, said = self.run_tasks()
        self.assertNotEqual(code, 0)
        self.assertIn(f"but this is left: {self.root}/var-snap.", said)
        self.assertEqual((self.root / "var-snap/data").read_text(), "somebody's")
        (self.root / "var-snap/data").unlink()
        (self.root / "mounts").write_text("/ /dev/sda1\n/snap/core/1 /dev/loop1\n/var/snapshots /dev/sdb1\n")
        code, said = self.run_tasks()
        self.assertNotEqual(code, 0)
        self.assertIn("but this is left: /snap/core/1 /dev/loop1.", said)

    def test_a_preview_doesnt_fail_on_what_it_has_not_removed(self):
        self.snaps("snapd_28332.snap")
        code, said = self.run_tasks(True, "--check")
        self.assertEqual(code, 0, said)
        self.assertTrue(self.folders[0].exists())

    def test_only_on_ubuntu_and_before_any_package_is_installed(self):
        tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        names = [task["name"] for task in tasks]
        remove, allow = tasks[names.index("Remove snap completely")], tasks[names.index("Let snapd in again when the list no longer names it")]
        self.assertEqual(remove["when"], "ansible_facts.distribution == 'Ubuntu' and 'snapd' in common_baseline_remove")
        self.assertEqual(allow["when"], "ansible_facts.distribution == 'Ubuntu' and 'snapd' not in common_baseline_remove")
        self.assertEqual(allow["ansible.builtin.file"]["state"], "absent")
        self.assertLess(names.index(allow["name"]), names.index("Install baseline packages"))


if __name__ == "__main__":
    unittest.main()
