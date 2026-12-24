"""The weekly patch test and its records (scripts/sandbox-patch-trial, scripts/patch_sets.py)."""

import contextlib
import datetime as dt
import importlib.util
import io
import json
from importlib.machinery import SourceFileLoader
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import patch_sets  # noqa: E402

sys.dont_write_bytecode = True
_loader = SourceFileLoader("sandbox_patch_trial", str(ROOT / "scripts/sandbox-patch-trial"))
TEST = importlib.util.module_from_spec(importlib.util.spec_from_loader("sandbox_patch_trial", _loader))
sys.modules["sandbox_patch_trial"] = TEST
_loader.exec_module(TEST)
NOW = dt.datetime(2026, 12, 19, 12, 0, tzinfo=dt.timezone.utc)
LINES = ["ii  pve-manager:all 9.0.2", "ii  zfs-initramfs:all 2.4.1-pve1", "rc  old-kernel:amd64 1.0"]
CLEAN = "PLAY RECAP ***\ntestbed01 : ok=40   changed=0    unreachable=0    failed=0\n"


class RecordTests(unittest.TestCase):
    def test_a_passed_set_names_every_installed_version_and_when_nodes_may_get_it(self):
        state = {"pveversion": "pve-manager/9.0.2", "packages": LINES}
        previous = {"tested_at": "2026-12-12T12:00Z", "packages": {"pve-manager:all": "9.0.1", "gone:all": "1"}}
        record = patch_sets.build(NOW, host="h", urgent=False, failed_step=None, state=state, previous=previous)
        self.assertEqual(record["packages"], {"pve-manager:all": "9.0.2", "zfs-initramfs:all": "2.4.1-pve1"})
        self.assertEqual(record["changed"], {"gone:all": "1 -> removed", "pve-manager:all": "9.0.1 -> 9.0.2",
                                             "zfs-initramfs:all": "new -> 2.4.1-pve1"})
        self.assertEqual(record["production_from"], "2026-12-26T12:00Z")
        urgent = patch_sets.build(NOW, host="h", urgent=True, failed_step=None, state=state, previous=None)
        self.assertEqual(urgent["production_from"], "2026-12-20T12:00Z")

    def test_a_failed_set_is_never_for_production(self):
        record = patch_sets.build(NOW, host="h", urgent=False, failed_step="guest", state=None, previous=None)
        self.assertEqual((record["result"], record["failed_step"]), ("failed", "guest"))
        self.assertNotIn("production_from", record)

    def test_the_list_shows_when_a_test_is_due(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertIn("no record yet", patch_sets.describe(root, NOW))
            patch_sets.write(root, patch_sets.build(NOW, host="h", urgent=False, failed_step="guest", state=None, previous=None))
            self.assertEqual(patch_sets.describe(root, NOW), "patch test: failed on 2026-12-19")
            self.assertIn("due again", patch_sets.describe(root, NOW + dt.timedelta(days=7)))
            self.assertIsNone(patch_sets.newest_passed(root))

    def test_the_records_in_the_repository_are_complete(self):
        for record in patch_sets.records(ROOT):
            with self.subTest(record["tested_at"]):
                if record["result"] == "passed":
                    self.assertTrue(record["packages"] and record["pveversion"] and record["production_from"])
                else:
                    self.assertTrue(record["failed_step"])


class RunTests(unittest.TestCase):
    def run_test(self, fail_at=None, output=CLEAN, age_due=False, argv=()):
        calls = []
        host = mock.Mock(now=lambda: NOW, rebuild_due=NOW + dt.timedelta(days=-1 if age_due else 1),
                         age_warning=lambda: "too old")
        host.name = "testbed01"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "grumpylab-config.yaml").write_text("example: false\n")  # a real configuration tree

            def runner(command):
                text = " ".join(command)
                calls.append(text)
                if "validate-sandbox-host" in text:
                    (root / TEST.STATE).write_text(json.dumps({"pveversion": "v", "packages": LINES}))
                return (1 if fail_at and fail_at in text else 0), output

            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = TEST.main(list(argv), runner=runner, host=host, root=root, now=lambda: NOW)
            found = patch_sets.records(root)
        return code, calls, found

    def test_everything_passes(self):
        code, calls, [record] = self.run_test()
        self.assertEqual((code, record["result"]), (0, "passed"))
        self.assertEqual(len(calls), sum(len(step.commands) for step in TEST.steps()))
        self.assertTrue(record["packages"])

    def test_a_host_in_use_or_too_old_is_not_touched(self):
        code, calls, found = self.run_test(fail_at="host-check")
        self.assertEqual((code, len(calls), found), (1, 1, []))
        code, calls, found = self.run_test(age_due=True)
        self.assertEqual((code, calls, found), (1, [], []))

    def test_a_failure_is_recorded_and_stops_the_test(self):
        code, calls, [record] = self.run_test(fail_at="refresh")
        self.assertEqual((code, record["failed_step"]), (1, "template"))
        self.assertFalse([c for c in calls if "validate-sandbox-host" in c])

    def test_a_second_run_with_changes_fails(self):
        for output in (CLEAN.replace("changed=0", "changed=2"), "no recap"):
            _, _, [record] = self.run_test(output=output)
            self.assertEqual(record["failed_step"], "converge")

    def test_the_playbooks_exist(self):
        for step in TEST.steps():
            for command in step.commands:
                for word in command:
                    if word.endswith(".yml"):
                        self.assertTrue((ROOT / word).is_file(), word)


class HostTests(unittest.TestCase):
    """Nothing else updates the host, or the recorded versions would be wrong."""

    def test_automatic_updates_are_off(self):
        plays = yaml.safe_load((ROOT / TEST.PLAYBOOKS / "converge-sandbox-host.yml").read_text())
        [base] = [p for p in plays if p.get("ansible.builtin.import_playbook") == "converge-base.yml"]
        self.assertIs(base["vars"]["common_baseline_manage_unattended_upgrades"], False)
        role = ROOT / "orchestration/ansible/roles/sandbox_host/tasks"
        self.assertIn("include_tasks: updates.yml", (role / "main.yml").read_text())
        [task] = yaml.safe_load((role / "updates.yml").read_text())
        self.assertEqual(task["ansible.builtin.systemd_service"],
                         {"name": "apt-daily-upgrade.timer", "enabled": False, "state": "stopped"})


class DumpAndRestoreTests(unittest.TestCase):
    """The spare VM is removed whatever fails, but only if this run restored it."""

    def run_script(self, existing=False, restored="10G", destroy_fails=0, restore_fails=False):
        tasks = yaml.safe_load((ROOT / TEST.PLAYBOOKS / "tasks/sandbox-host-patch-check.yml").read_text())
        [block] = [t["block"] for t in tasks if t["name"] == "Dump a template and restore it"]
        script = next(t for t in block if "ansible.builtin.shell" in t)["ansible.builtin.shell"]["cmd"]
        with tempfile.TemporaryDirectory() as tmp:
            for name, value in (("_copy", "8099"), ("_templates[0].vmid", "9000"), ("_dir", tmp)):
                script = script.replace("{{ " + name + " }}", value)
            self.assertNotIn("{{", script)
            Path(tmp, "vzdump-qemu-9000-x.vma.zst").touch()
            vm, log, left = Path(tmp, "vm"), Path(tmp, "log"), Path(tmp, "left")
            log.touch()
            left.write_text(str(destroy_fails))
            if existing:
                vm.touch()
            fakes = {
                "vzdump": "exit 0",
                "qmrestore": f"[ -e {vm} ] && exit 1; {'exit 1' if restore_fails else f'touch {vm}'}",
                "qm": f"""case "$1" in
                    status) [ -e {vm} ] ;;
                    config) [ "$2" = 9000 ] && echo "scsi0: local:a,size=10G" || echo "scsi0: local:b,size={restored}" ;;
                    destroy) echo "$2" >>{log}; n=$(cat {left}); [ "$n" -gt 0 ] && {{ echo $((n-1)) >{left}; exit 1; }}; rm {vm} ;;
                    esac""",
            }
            for name, body in fakes.items():
                Path(tmp, name).write_text(f"#!/bin/bash\n{body}\n")
                Path(tmp, name).chmod(0o755)
            result = subprocess.run(["bash", "-c", script], env={"PATH": f"{tmp}:/usr/bin:/bin"}, capture_output=True,
                                    text=True, check=False)
            return result.returncode, vm.exists(), log.read_text().split()

    def test_it_cleans_up_after_success_and_failure(self):
        self.assertEqual(self.run_script(), (0, False, ["8099"]))
        self.assertEqual(self.run_script(restored="9G"), (1, False, ["8099"]))
        code, left, destroyed = self.run_script(destroy_fails=1)
        self.assertEqual((code, left, destroyed), (1, False, ["8099", "8099"]))

    def test_it_never_removes_a_vm_that_it_did_not_restore(self):
        self.assertEqual(self.run_script(existing=True), (1, True, []))
        self.assertEqual(self.run_script(restore_fails=True), (1, False, []))


if __name__ == "__main__":
    unittest.main()
