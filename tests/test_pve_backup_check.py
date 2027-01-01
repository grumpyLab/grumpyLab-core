"""The backup check (scripts/pve-backup-check, scripts/pve_backup_check.py)."""

import datetime as dt
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
import configuration  # noqa: E402  (the configuration the tests are given)
sys.path.insert(0, str(ROOT / "scripts"))
import pve_backup_check as check  # noqa: E402

NOW = dt.datetime(2026, 12, 21, 12, 0, tzinfo=dt.timezone.utc)
DAY = 86400
CONFIG = {
    "defaults": {"storage": "nfs-nas01-vms", "mode": "snapshot", "compress": "zstd", "enabled": True},
    "jobs": [
        {"node": "node01", "id": "backup-weekly", "schedule": "sun 03:30", "vms": [101, 102], "keep_last": 3,
         "max_age_days": 8},
        {"node": "node01", "id": "backup-monthly", "schedule": "sun *-1..7 04:30", "vms": [103], "keep_last": 5,
         "max_age_days": 36},
    ],
    "not_permanent": [{"node": "node01", "vmid": 190, "reason": "a test VM"},
                      {"node": "node02", "vmid": 104, "reason": "a stopped copy"}],
}
LIVE_JOBS = [
    {"id": "backup-weekly", "schedule": "sun 03:30", "vmid": "102,101", "storage": "nfs-nas01-vms", "mode": "snapshot",
     "compress": "zstd", "enabled": 1, "prune-backups": "keep-last=3"},
    {"id": "backup-monthly", "schedule": "sun *-1..7 04:30", "vmid": "103", "storage": "nfs-nas01-vms",
     "mode": "snapshot", "compress": "zstd", "prune-backups": {"keep-last": "5"}},
]
VMS = [{"vmid": 101, "name": "app01"}, {"vmid": 102, "name": "app02"}, {"vmid": 103, "name": "app03"},
       {"vmid": 190, "name": "scratch"}, {"vmid": 9001, "name": "tpl", "template": 1}]


def task(days, *vms, storage="nfs-nas01-vms", failed=()):
    """A vzdump task that started the given number of days ago and ran ten minutes, with its log."""
    start = int(NOW.timestamp()) - days * DAY
    upid = f"UPID:node01:{start:08X}:vzdump::root@pam:"
    words = " ".join(str(vm) for vm in vms + tuple(failed))
    first = f"INFO: starting new backup job: vzdump {words} --mode snapshot" + (f" --storage {storage}" if storage else "")
    log = [first]
    for vm in vms:
        log += [f"INFO: Starting Backup of VM {vm} (qemu)", "INFO: archive file size: 2.1GB",
                f"INFO: Finished Backup of VM {vm} (00:01:40)"]
    for vm in failed:
        log += [f"INFO: Starting Backup of VM {vm} (qemu)", f"ERROR: Backup of VM {vm} failed - no space left"]
    log.append("INFO: Backup job finished" + (" with errors" if failed else " successfully"))
    entry = {"upid": upid, "type": "vzdump", "id": "", "starttime": start, "endtime": start + 600,
             "status": "OK" if not failed else "job errors"}
    return entry, [{"n": n + 1, "t": text} for n, text in enumerate(log)]


DEFAULT_TASKS = [task(2, 101, 102), task(9, 101, 102), task(20, 103), task(40, 101, 102)]


class FakeApi:
    def __init__(self, jobs=LIVE_JOBS, vms=VMS, tasks=DEFAULT_TASKS):
        self.jobs, self.vms = jobs, vms
        # Newest first, as Proxmox lists them.
        self.tasks = sorted(tasks, key=lambda t: -t[0]["starttime"])
        self.logs = {entry["upid"]: log for entry, log in tasks}
        self.calls, self.others = [], []

    def get(self, path, params=None):
        self.calls.append((path, params))
        if path == "/cluster/backup":
            return self.jobs
        if path.endswith("/qemu"):
            return self.vms
        if path.endswith("/tasks"):
            assert params["source"] == "archive", params
            entries = [task for task in [entry for entry, _ in self.tasks] + self.others
                       if task["type"] == params["typefilter"]]
            return entries[params["start"]:params["start"] + params["limit"]]
        if "/tasks/" in path and path.endswith("/log"):
            log = self.logs[path.split("/tasks/")[1][:-len("/log")]]
            return log[params["start"]:params["start"] + params["limit"]]
        raise AssertionError(path)


class CheckTests(unittest.TestCase):
    def run_check(self, api, config=CONFIG):
        lines = []
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "backup-jobs.yaml"
            path.write_text(yaml.safe_dump(config))
            code = check.main([], api_factory=lambda node: api, jobs_file=path, now=lambda: NOW,
                              out=lines.append, err=lines.append)
        self.dates = [line for line in lines if line.startswith("BACKUP ")]
        return code, lines[len(self.dates):]

    def test_everything_matches_and_is_fresh(self):
        api = FakeApi()
        code, lines = self.run_check(api)
        self.assertEqual(code, 0, lines)
        self.assertEqual(lines, ["Every job matches the configuration and every backup is fresh (node01)."])
        # Only the logs of tasks within the longest max_age_days (36) are read, and the storage never.
        logs = [path for path, _ in api.calls if path.endswith("/log")]
        self.assertEqual(len(logs), 3)
        self.assertFalse([path for path, _ in api.calls if "/storage/" in path])

    def test_a_stale_backup_or_none_in_a_long_enough_history_is_stale(self):
        tasks = [task(9, 101), task(37, 103), task(50, 101, 102)]
        code, lines = self.run_check(FakeApi(tasks=tasks))
        self.assertEqual(code, 1)
        self.assertEqual(lines, [
            "STALE node01: 101 (app01)'s newest finished backup is 9.0 days old, more than 8 (job backup-weekly)",
            "STALE node01: 102 (app02) has no finished backup to nfs-nas01-vms in the last 8 days (job backup-weekly)",
            "STALE node01: 103 (app03) has no finished backup to nfs-nas01-vms in the last 36 days (job backup-monthly)",
        ])

    def test_a_failed_backup_does_not_count(self):
        tasks = [task(2, 101, failed=(102,)), task(20, 103), task(40, 101, 102)]
        code, lines = self.run_check(FakeApi(tasks=tasks))
        self.assertEqual(lines, ["STALE node01: 102 (app02) has no finished backup to nfs-nas01-vms "
                                 "in the last 8 days (job backup-weekly)"])

    def test_a_backup_to_another_storage_does_not_count_one_without_a_storage_does(self):
        tasks = [task(2, 101, storage="elsewhere"), task(3, 102, storage=None), task(20, 103), task(40, 101)]
        code, lines = self.run_check(FakeApi(tasks=tasks))
        self.assertEqual(lines, ["STALE node01: 101 (app01) has no finished backup to nfs-nas01-vms "
                                 "in the last 8 days (job backup-weekly)"])

    def test_an_empty_or_short_history_cant_tell(self):
        code, lines = self.run_check(FakeApi(tasks=[]))
        self.assertEqual(code, 1)
        self.assertEqual(lines[0], "CAN'T TELL node01: 101 (app01) has no finished backup, "
                                   "and the task history is empty, less than 8 days (job backup-weekly)")
        self.assertEqual(len(lines), 3)
        # Five days of history: 101 is fresh, 102 failed in it, 103's monthly is beyond it.
        code, lines = self.run_check(FakeApi(tasks=[task(5, 101, failed=(102,))]))
        self.assertEqual(lines, [
            "CAN'T TELL node01: 102 (app02) has no finished backup, and the task history reaches back "
            "only to 2026-12-16, less than 8 days (job backup-weekly)",
            "CAN'T TELL node01: 103 (app03) has no finished backup, and the task history reaches back "
            "only to 2026-12-16, less than 36 days (job backup-monthly)",
        ])

    def test_the_newest_backup_counts_and_long_lists_are_read_in_pages(self):
        tasks = [task(days, 101, 102) for days in range(1, 8)] + [task(20, 103)]
        with mock.patch.object(check, "PAGE", 3):
            api = FakeApi(tasks=tasks)
            code, lines = self.run_check(api)
        self.assertEqual(code, 0, lines)
        starts = [params["start"] for path, params in api.calls if (params or {}).get("typefilter") == "vzdump"]
        self.assertEqual(starts, [0, 3, 6])
        log_starts = [params["start"] for path, params in api.calls if path.endswith("/log")]
        self.assertIn(3, log_starts)

    def test_a_permanent_vm_in_no_job_is_reported_templates_and_listed_ones_are_not(self):
        # node02 lists 104 as not permanent; on node01 it is still a permanent VM in no job.
        vms = VMS + [{"vmid": 104, "name": "app04"}]
        code, lines = self.run_check(FakeApi(vms=vms))
        self.assertEqual(code, 1)
        self.assertEqual(lines, ["NO JOB node01: 104 (app04) is in no backup job and not listed as not permanent"])

    def test_a_backup_from_before_a_destroy_is_not_the_new_vms_own_unless_it_was_restored(self):
        api = FakeApi()  # the newest backup of 101 and 102 is two days old; both were destroyed after it
        api.others = [{"type": kind, "id": vm, "status": "OK", "starttime": int(NOW.timestamp()) - hours * 3600}
                      for kind, vm, hours in (("qmdestroy", "101", 9), ("qmdestroy", "102", 9), ("qmrestore", "102", 8))]
        code, lines = self.run_check(api)
        self.assertEqual((code, lines), (1, [
            "NOT ITS OWN node01: 101 (app01) has no finished backup of its own: the newest, of 2026-12-19, "
            "is of the VM 101 that was destroyed on 2026-12-21 (job backup-weekly)"]))
        self.assertIn("BACKUP node01: 101 (app01) 2026-12-19 12:10 UTC", self.dates)

    def test_a_listed_vm_that_is_gone_or_in_a_job_is_reported(self):
        config = dict(CONFIG, not_permanent=[{"node": "node01", "vmid": 190, "reason": "gone"},
                                             {"node": "node01", "vmid": 103, "reason": "now kept"}])
        vms = [vm for vm in VMS if vm["vmid"] != 190]
        code, lines = self.run_check(FakeApi(vms=vms), config)
        self.assertEqual(code, 1)
        self.assertEqual(lines, [
            "LISTED node01: 103 is listed as not permanent but is in job backup-monthly",
            "LISTED node01: 190 is listed as not permanent but no longer exists on the node",
        ])

    def test_a_job_that_differs_is_drift_but_an_unknown_schedule_is_not(self):
        jobs = [dict(LIVE_JOBS[0], vmid="101", enabled=0, **{"prune-backups": "keep-last=4"}), LIVE_JOBS[1],
                {"id": "backup-extra", "vmid": "190"}]
        code, lines = self.run_check(FakeApi(jobs=jobs))
        self.assertEqual(code, 1)
        self.assertEqual(lines, [
            "DRIFT node01: job backup-weekly vms is [101], configured [101, 102]",
            "DRIFT node01: job backup-weekly enabled is False, configured True",
            "DRIFT node01: job backup-weekly keep is 'keep-last=4', configured 'keep-last=3'",
            "DRIFT node01: job backup-extra is on the node but not configured",
        ])

    def test_a_configured_job_missing_on_the_node(self):
        code, lines = self.run_check(FakeApi(jobs=[LIVE_JOBS[0]]))
        self.assertIn("DRIFT node01: job backup-monthly is configured but not on the node", lines)
        self.assertEqual(code, 1)

    def test_bad_configuration_compares_nothing(self):
        twice = dict(CONFIG, jobs=CONFIG["jobs"] + [CONFIG["jobs"][0]])
        lacking = dict(CONFIG, jobs=[{"node": "node01", "id": "x"}])
        no_node = dict(CONFIG, not_permanent=[{"vmid": 190, "reason": "a test VM"}])
        listed_twice = dict(CONFIG, not_permanent=CONFIG["not_permanent"] + CONFIG["not_permanent"][:1])
        for config, message in ((twice, "listed twice"), (lacking, "lacks schedule"),
                                (no_node, "not_permanent[0] lacks node"), (listed_twice, "node01 190 twice")):
            with self.subTest(message=message):
                api = FakeApi()
                code, lines = self.run_check(api, config)
                self.assertEqual((code, api.calls), (2, []))
                self.assertIn(message, lines[0])

    def test_an_unknown_node_is_refused(self):
        lines = []
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "jobs.yaml"
            path.write_text(yaml.safe_dump(CONFIG))
            code = check.main(["node09"], api_factory=lambda node: FakeApi(), jobs_file=path, now=lambda: NOW,
                              out=lines.append, err=lines.append)
        self.assertEqual(code, 2)
        self.assertIn("no job is configured for node09", lines[0])


class ConfigurationTests(unittest.TestCase):
    def test_this_labs_jobs_load_and_no_vm_is_in_two_jobs_of_a_node(self):
        jobs = check.load(configuration.path(check.JOBS))
        for node, node_jobs in jobs["nodes"].items():
            with self.subTest(node=node):
                listed = [vm for job in node_jobs for vm in job["vms"]]
                self.assertEqual(len(listed), len(set(listed)))
                for job in node_jobs:
                    self.assertGreater(job["max_age_days"], 0)
                    self.assertTrue(job["storage"])
                for vmid in jobs["not_permanent"].get(node, {}):
                    self.assertNotIn(vmid, listed)


if __name__ == "__main__":
    unittest.main()
