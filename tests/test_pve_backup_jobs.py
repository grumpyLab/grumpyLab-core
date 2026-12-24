"""Setting a node's backup jobs from the configuration (scripts/pve-backup-jobs, set-proxmox-backup-jobs.yml)."""

import copy
import io
import json
from pathlib import Path
import re
import shutil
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
STORAGES = [
    {"storage": "nfs-nas01-vms", "enabled": 1, "active": 1, "content": "images,backup"},
    {"storage": "nfs-other", "enabled": 1, "active": 1, "content": "backup"},
    {"storage": "local-lvm", "enabled": 1, "active": 1, "content": "images,rootdir"},
    {"storage": "off", "enabled": 0, "active": 0, "content": "backup"},
    {"storage": "gone", "enabled": 1, "active": 0, "content": "backup"},
]
NOTHING = {"add": [], "take_out": [], "refuse": [], "schedules": ["sun *-1..7 04:30", "sun 03:30"], "left": [], "no_job": []}


def after_each(live, commands, vms):
    """The VMs in some running job after each command, as Proxmox would have them."""
    now = {job["id"]: dict(job) for job in live}
    seen = []
    for command in commands:
        argv = command["argv"]
        options = {key[2:]: value for key, value in zip(argv[3::2], argv[4::2])}
        name = options.pop("id", None) or argv[2].rsplit("/", 1)[1]
        entry = now.setdefault(name, {"id": name})
        for old in ("all", "pool", "exclude"):  # Proxmox drops them when a list comes
            entry.pop(old, None)
        entry.update(options)
        seen.append({vm for job in now.values() for vm in jobs.covered(job, vms)})
    return seen


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config, self.live, self.vms = copy.deepcopy(CONFIG), copy.deepcopy(LIVE), copy.deepcopy(VMS)
        self.storages = copy.deepcopy(STORAGES)

    def write(self):
        path = self.folder / "backup-jobs.yaml"
        path.write_text(yaml.safe_dump(self.config))
        return path

    def plan(self, node="node01"):
        return jobs.plan(node, check.load(self.write()), self.live, self.vms, self.storages)

    def test_a_node_that_matches_needs_nothing(self):
        self.assertEqual(self.plan(), NOTHING)

    def test_a_missing_job_is_created_with_everything(self):
        del self.live[0]
        [command] = self.plan()["add"]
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
                [command] = self.plan()["add"]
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

    def test_a_storage_that_cannot_take_the_backups_is_refused(self):
        for storage, reason in (("nfs-typo", "doesn't have"), ("local-lvm", "not meant for backups"),
                                ("off", "switched off or not reachable"), ("gone", "switched off or not reachable")):
            with self.subTest(storage=storage):
                self.config["defaults"]["storage"] = storage
                refused = self.plan()["refuse"]
                self.assertEqual(len(refused), 2)  # both of this node's jobs
                self.assertIn(reason, refused[0])
        self.config["defaults"]["storage"] = "nfs-other"
        self.assertEqual(self.plan()["refuse"], [])

    def test_settings_proxmox_does_not_know_are_refused(self):
        for key, value in (("mode", "snapshoot"), ("compress", "xz"), ("keep_last", 0), ("keep_last", "2"), ("vms", [])):
            with self.subTest(key=key, value=value):
                self.config = copy.deepcopy(CONFIG)
                self.config["jobs"][1][key] = value
                self.assertTrue(self.plan()["refuse"])

    def test_an_id_proxmox_cannot_handle_later_is_refused(self):
        for name, good in (("backup-c37d440c-8fdf", True), ("b" * 50, True), ("b" * 51, False), ("with spaces", False),
                           ("1st", False), ("a/b", False)):
            with self.subTest(id=name):
                self.config, self.live = copy.deepcopy(CONFIG), copy.deepcopy(LIVE)
                self.config["jobs"][0]["id"] = self.live[0]["id"] = name
                self.assertEqual(self.plan()["refuse"] == [], good)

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

    def test_a_vm_that_changes_jobs_is_always_in_one(self):
        # 102 goes from the weekly job to the monthly one, and the other way round.
        for source, target in ((0, 1), (1, 0)):
            with self.subTest(source=source):
                self.config, self.live = copy.deepcopy(CONFIG), copy.deepcopy(LIVE)
                self.config["jobs"][0]["vms"], self.config["jobs"][1]["vms"] = [101], [103]
                self.config["jobs"][target]["vms"].append(102)
                self.live[0]["vmid"], self.live[1]["vmid"] = "101", "103"
                self.live[source]["vmid"] += ",102"
                plan = self.plan()
                self.assertEqual(plan["refuse"], [])
                states = after_each(self.live, plan["add"] + plan["take_out"], self.vms)
                self.assertEqual(len(states), 3)
                for state in states:  # whichever command is the last that worked
                    self.assertLessEqual({101, 102, 103}, state)
                # The playbook's loop goes on after an add that failed: any one of them may be missing.
                for failed in range(len(plan["add"])):
                    worked = plan["add"][:failed] + plan["add"][failed + 1:]
                    for state in after_each(self.live, worked, self.vms):
                        self.assertLessEqual({101, 102, 103}, state)
                self.assertIn("without 102", plan["take_out"][-1]["why"][0])

    def test_a_job_is_switched_off_last(self):
        self.config["jobs"][1]["vms"] = [103, 101, 102]
        self.config["jobs"][0]["enabled"] = False
        plan = self.plan()
        self.assertEqual(plan["refuse"], [])
        for state in after_each(self.live, plan["add"] + plan["take_out"], self.vms):
            self.assertLessEqual({101, 102, 103}, state)
        self.assertIn("switched off", plan["take_out"][-1]["why"][0])

    def test_a_live_job_for_every_vm_or_a_pool_counts_what_it_covers(self):
        self.vms.append({"vmid": 104, "node": "node01", "pool": "production"})
        for broad, loses in (({"all": 1}, True), ({"all": 1, "exclude": "104"}, False),
                             ({"pool": "production"}, True), ({"pool": "other"}, False)):
            with self.subTest(job=broad):
                self.live = copy.deepcopy(LIVE)
                del self.live[0]["vmid"]
                self.live[0].update(broad)
                plan = self.plan()
                self.assertEqual([reason[:6] for reason in plan["refuse"]], ["VM 104"] if loses else [])
                self.assertTrue(any("NARROWED" in why for why in plan["add"][0]["why"]))

    def test_a_broad_job_only_the_node_has_still_covers_its_vms(self):
        self.live.append({"id": "everything", "all": 1})
        self.config["jobs"][0]["vms"] = [101]
        plan = self.plan()
        self.assertEqual((plan["refuse"], plan["left"], plan["no_job"]), ([], ["everything"], []))

    def test_every_permanent_vm_without_a_job_is_named(self):
        self.vms += [{"vmid": 120, "node": "node01", "name": "new01"}, {"vmid": 9001, "node": "node01", "template": 1},
                     {"vmid": 121, "node": "node02"}]
        plan = self.plan()
        self.assertEqual((plan["no_job"], plan["refuse"]), (["120 (new01)"], []))

    def test_a_job_that_is_switched_off_counts_as_none(self):
        self.config["jobs"][1]["enabled"] = False
        [reason] = self.plan()["refuse"]
        self.assertIn("VM 103", reason)

    def test_a_job_only_the_node_has_is_named_and_left(self):
        self.live.append({"id": "by-hand", "vmid": "190", "schedule": "sat 01:00", "enabled": 1})
        self.assertEqual(self.plan(), {**NOTHING, "left": ["by-hand"]})

    def test_another_nodes_jobs_are_not_this_nodes(self):
        self.live.append({"id": "backup-other", "node": "node02", "vmid": "104", "schedule": "sun 05:30"})
        self.assertEqual(self.plan()["left"], [])
        with self.assertRaises(check.CheckError):
            self.plan("node03")

    def test_the_command_reads_json_and_stops_on_anything_else(self):
        path, shown = self.write(), []
        text = json.dumps({"jobs": self.live, "vms": self.vms, "storages": self.storages})
        self.assertEqual(jobs.main(["node01", "--file", str(path)], stdin=io.StringIO(text), out=shown.append), 0)
        self.assertEqual(json.loads(shown[0]), NOTHING)
        for wrong in ("", "[]", '{"jobs": [], "vms": []}', '{"jobs": null, "vms": [], "storages": []}'):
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

    def test_it_shows_then_refuses_then_changes(self):
        order = ["Take one node only", "Compare the jobs with the configuration", "Show what differs",
                 "Name the jobs that only the node has", "Name the permanent VMs that are in no job",
                 "Let Proxmox check each schedule", "Stop before any change if something is wrong",
                 "Create the jobs and add what they lack", "Take out what belongs elsewhere now"]
        self.assertEqual([name for name in self.names if name in order], order)
        self.assertEqual((self.play["serial"], self.play["any_errors_fatal"]), (1, True))

    @unittest.skipUnless(shutil.which("ansible-playbook"), "needs Ansible (run in the toolbox)")
    def test_a_run_over_several_nodes_stops(self):
        # The playbook's own first task, on an invented inventory with a local connection.
        [task] = [task for task in self.play["tasks"] if task["name"] == "Take one node only"]
        for limit, stops in (("node01", False), ("proxmox", True), ("all", True)):
            with self.subTest(limit=limit), tempfile.TemporaryDirectory() as folder:
                (Path(folder) / "hosts.yml").write_text(yaml.safe_dump({"proxmox": {"hosts": {"node01": None, "node02": None}}}))
                (Path(folder) / "play.yml").write_text(yaml.safe_dump([{
                    "hosts": "proxmox", "connection": "local", "gather_facts": False, "serial": self.play["serial"],
                    "tasks": [task]}]))
                done = subprocess.run(["ansible-playbook", "-i", "hosts.yml", "--limit", limit, "play.yml"], cwd=folder,
                                      capture_output=True, text=True, check=False)
                self.assertEqual(done.returncode != 0, stops, done.stdout + done.stderr)
                self.assertEqual("would cover node01, node02" in " ".join(done.stdout.split()), stops, done.stdout)

    @unittest.skipUnless(shutil.which("ansible-playbook"), "needs Ansible (run in the toolbox)")
    def test_nothing_is_taken_out_after_an_add_that_failed(self):
        # The playbook's own two tasks, with harmless commands on an invented inventory with a local connection.
        names = ("Create the jobs and add what they lack", "Take out what belongs elsewhere now")
        tasks = [task for task in self.play["tasks"] if task["name"] in names]
        for first, taken_out in (("true", True), ("false", False)):
            with self.subTest(first=first), tempfile.TemporaryDirectory() as folder:
                marker = Path(folder) / "taken-out"
                plan = {"add": [{"argv": [first, "a", "b"]}, {"argv": ["true", "c", "d"]}],
                        "take_out": [{"argv": ["touch", "--", str(marker)]}]}
                (Path(folder) / "hosts.yml").write_text(yaml.safe_dump({"proxmox": {"hosts": {"node01": None}}}))
                (Path(folder) / "play.yml").write_text(yaml.safe_dump([{
                    "hosts": "proxmox", "connection": "local", "gather_facts": False,
                    "vars": {"proxmox_backup_jobs_plan": plan}, "tasks": tasks}]))
                done = subprocess.run(["ansible-playbook", "-i", "hosts.yml", "play.yml"], cwd=folder,
                                      capture_output=True, text=True, check=False)
                self.assertEqual(done.returncode == 0, taken_out, done.stdout + done.stderr)
                self.assertEqual(marker.exists(), taken_out, done.stdout)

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
