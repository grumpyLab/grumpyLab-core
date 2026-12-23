"""Setting a node's backup jobs from the configuration (scripts/pve-backup-jobs, set-proxmox-backup-jobs.yml)."""

import copy
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import pve_backup_check as check  # noqa: E402
import pve_backup_jobs as jobs  # noqa: E402

PLAYBOOK = ROOT / "orchestration/ansible/playbooks/set-proxmox-backup-jobs.yml"
CONFIG = {
    "defaults": {"storage": "nfs-nas01-vms", "mode": "snapshot", "compress": "zstd", "enabled": True},
    "jobs": [
        {"node": "node01", "id": "backup-weekly", "comment": "Weekly", "schedule": "sun 03:30", "vms": [102, 101],
         "keep_last": 3, "max_age_days": 8},
        {"node": "node01", "id": "backup-monthly", "schedule": "sun *-1..7 04:30", "vms": [103], "keep_last": 5,
         "max_age_days": 36},
        {"node": "node02", "id": "backup-other", "schedule": "sun 05:30", "vms": [104], "keep_last": 2, "max_age_days": 8},
    ],
    "not_permanent": [{"node": "node01", "vmid": 190, "reason": "a test VM"}],
}
# As pvesh gives them: numbers as text or not, prune-backups as text or a mapping.
LIVE = [
    {"id": "backup-weekly", "type": "vzdump", "schedule": "sun 03:30", "vmid": "101,102", "storage": "nfs-nas01-vms",
     "mode": "snapshot", "compress": "zstd", "enabled": 1, "node": "node01", "prune-backups": {"keep-last": "3"}},
    {"id": "backup-monthly", "type": "vzdump", "schedule": "sun *-1..7 04:30", "vmid": "103", "storage": "nfs-nas01-vms",
     "mode": "snapshot", "compress": "zstd", "prune-backups": "keep-last=5"},
]
VMS = [{"vmid": number, "node": "node01", "type": "qemu"} for number in (101, 102, 103, 190)]


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config, self.live, self.vms = copy.deepcopy(CONFIG), copy.deepcopy(LIVE), copy.deepcopy(VMS)

    def write(self):
        path = self.folder / "backup-jobs.yaml"
        path.write_text(yaml.safe_dump(self.config))
        return path

    def plan(self, node="node01"):
        return jobs.plan(node, check.load(self.write()), self.live, self.vms)

    def test_a_node_that_matches_needs_nothing(self):
        self.assertEqual(self.plan(), {"commands": [], "refuse": [], "left": []})

    def test_a_missing_job_is_created_with_everything(self):
        del self.live[0]
        [command] = self.plan()["commands"]
        self.assertEqual(command["argv"], [
            "pvesh", "create", "/cluster/backup", "--id", "backup-weekly", "--node", "node01", "--vmid", "101,102",
            "--schedule", "sun 03:30", "--storage", "nfs-nas01-vms", "--mode", "snapshot", "--compress", "zstd",
            "--enabled", "1", "--prune-backups", "keep-last=3", "--comment", "Weekly"])

    def test_each_difference_changes_the_job(self):
        for key, value in (("vmid", "101"), ("schedule", "mon 01:00"), ("storage", "local"), ("mode", "stop"),
                           ("compress", "gzip"), ("enabled", 0), ("prune-backups", "keep-last=1")):
            with self.subTest(key=key):
                self.live = copy.deepcopy(LIVE)
                self.live[0][key] = value
                [command] = self.plan()["commands"]
                self.assertEqual(command["argv"][:3], ["pvesh", "set", "/cluster/backup/backup-weekly"])
                self.assertNotIn("--id", command["argv"])
                self.assertEqual(len(command["why"]), 1)

    def test_what_it_sets_is_what_the_check_wants(self):
        # The options, read back as a live job, leave no difference: otherwise every run would change it again.
        wanted = check.load(self.write())
        for job in wanted["nodes"]["node01"]:
            options = jobs.options(job)
            live = {"id": job["id"], **{key[2:]: value for key, value in zip(options[::2], options[1::2])}}
            self.assertEqual(check.drift("node01", [job], [live]), [])

    def test_a_vm_the_node_does_not_have_is_refused(self):
        self.config["jobs"][0]["vms"].append(155)
        [reason] = self.plan()["refuse"]
        self.assertIn("names VM 155, which node01 doesn't have", reason)
        self.vms.append({"vmid": 155, "node": "node02"})
        self.assertEqual(len(self.plan()["refuse"]), 1)

    def test_a_vm_that_would_lose_its_backup_is_refused(self):
        self.config["jobs"][0]["vms"] = [101]
        [reason] = self.plan()["refuse"]
        self.assertIn("VM 102 is backed up today and would be in no job", reason)
        # In another job, listed with a reason, or gone from the node: nothing is lost.
        self.config["jobs"][1]["vms"].append(102)
        self.assertEqual(self.plan()["refuse"], [])
        self.config["jobs"][1]["vms"].remove(102)
        self.config["not_permanent"].append({"node": "node01", "vmid": 102, "reason": "retired"})
        self.assertEqual(self.plan()["refuse"], [])
        self.config["not_permanent"].pop()
        self.vms = [vm for vm in self.vms if vm["vmid"] != 102]
        self.assertEqual(self.plan()["refuse"], [])

    def test_a_job_that_is_switched_off_counts_as_none(self):
        self.config["jobs"][1]["enabled"] = False
        [reason] = self.plan()["refuse"]
        self.assertIn("VM 103", reason)

    def test_a_job_only_the_node_has_is_named_and_left(self):
        self.live.append({"id": "by-hand", "vmid": "190", "schedule": "sat 01:00", "enabled": 1})
        self.assertEqual(self.plan(), {"commands": [], "refuse": [], "left": ["by-hand"]})

    def test_another_nodes_jobs_are_not_this_nodes(self):
        self.live.append({"id": "backup-other", "node": "node02", "vmid": "104", "schedule": "sun 05:30"})
        self.assertEqual(self.plan()["left"], [])
        with self.assertRaises(check.CheckError):
            self.plan("node03")

    def test_the_command_reads_json_and_stops_on_anything_else(self):
        path, shown = self.write(), []
        text = json.dumps({"jobs": self.live, "vms": self.vms})
        self.assertEqual(jobs.main(["node01", "--file", str(path)], stdin=io.StringIO(text), out=shown.append), 0)
        self.assertEqual(json.loads(shown[0])["commands"], [])
        for wrong in ("", "[]", '{"jobs": []}', '{"jobs": null, "vms": []}'):
            with self.subTest(text=wrong):
                self.assertEqual(jobs.main(["node01", "--file", str(path)], stdin=io.StringIO(wrong), out=shown.append), 2)
        self.assertEqual(len(shown), 1)


class PlaybookTests(unittest.TestCase):
    def setUp(self):
        self.plays = yaml.safe_load(PLAYBOOK.read_text())
        [self.play] = [play for play in self.plays if play.get("hosts") == "proxmox"]
        self.names = [task["name"] for task in self.play["tasks"]]

    def test_the_checked_connection_comes_first(self):
        self.assertEqual(self.plays[0]["hosts"], "localhost")
        self.assertEqual(self.plays[1]["ansible.builtin.import_playbook"], "validate-proxmox-connection.yml")

    def test_it_refuses_before_it_changes(self):
        self.assertLess(self.names.index("Stop before any change if a VM would lose its backup or doesn't exist"),
                        self.names.index("Create or change the jobs"))
        self.assertEqual((self.play["serial"], self.play["any_errors_fatal"]), (1, True))

    def test_nothing_deletes_a_job(self):
        text = PLAYBOOK.read_text() + (ROOT / "scripts/pve_backup_jobs.py").read_text()
        self.assertNotRegex(text, r"pvesh[\"', ]+delete")

    def test_the_target_takes_one_node(self):
        recipe = re.search(r"(?m)^proxmox-backup-jobs:\n((?:\t.*\n)+)", (ROOT / "Makefile").read_text()).group(1)
        [guard] = re.findall(r'=~ (\S+) \]\]', recipe)
        pattern = guard.replace("$$", "$")
        for limit, good in (("node01", True), ("", False), ("node01,node02", False), ("all:!x", False), ("node*", False)):
            with self.subTest(limit=limit):
                done = subprocess.run(["bash", "-c", f'[[ "$1" =~ {pattern} ]]', "bash", limit], check=False)
                self.assertEqual(done.returncode == 0, good)


if __name__ == "__main__":
    unittest.main()
