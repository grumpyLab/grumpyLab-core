"""The udhcpd_server role picks each server's part by hostname or label, and refuses bad ranges.

The role's own expressions, from its task file, are evaluated as a play would and
replayed through a real play at the end (tests/ansible_play.py).
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ansible_play  # noqa: E402
from ansible_play import Templar  # noqa: E402

RECORDER = ansible_play.Recorder()
ROLE = Path(__file__).resolve().parents[1] / "orchestration/ansible/roles/udhcpd_server"
TASKS = {task["name"]: task for task in yaml.safe_load((ROLE / "tasks/main.yml").read_text())}
DEFAULTS = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
MERGE = TASKS["Merge udhcpd profile with base settings"]["ansible.builtin.set_fact"]["udhcpd_server_effective_config"]
VALIDATE = TASKS["Validate this server's range and reservations"]
OVERLAP = TASKS["Refuse dynamic ranges that overlap another server's"]


def lease(mac, ip):
    return {"mac": mac, "ip": ip}


@unittest.skipUnless(Templar, "ansible-core is needed")
class ProfileTests(unittest.TestCase):
    def effective(self, host, groups, profiles):
        variables = {**DEFAULTS, "inventory_hostname": host, "group_names": groups, "udhcpd_server_profile": host,
                     "udhcpd_server_profiles": profiles}
        return RECORDER.render(variables, MERGE.strip())

    def test_a_label_gives_its_hosts_their_part_and_the_host_profile_wins(self):
        profiles = {"dhcp_lan": {"range_start": "192.0.2.100", "range_end": "192.0.2.149", "domain": "lab.example.net"},
                    "dhcp-a": {"range_start": "192.0.2.250", "range_end": "192.0.3.3"}}
        config = self.effective("dhcp-a", ["dhcp_lan", "linux"], profiles)
        self.assertEqual((config["range_start"], config["range_end"]), ("192.0.2.250", "192.0.3.3"))
        conf = RECORDER.render({"udhcpd_server_effective_config": config}, (ROLE / "templates/udhcpd.conf.j2").read_text())
        self.assertIn("max_leases\t10\n", conf)  # 250 to 255 and 0 to 3
        self.assertEqual(config["domain"], "lab.example.net")
        self.assertEqual(config["router"], DEFAULTS["udhcpd_server_settings"]["router"])

    def test_a_host_in_no_labelled_group_keeps_the_defaults(self):
        config = self.effective("other", ["linux"], {"dhcp_lan": {"range_start": "192.0.2.100"}})
        self.assertEqual(config["range_start"], DEFAULTS["udhcpd_server_settings"]["range_start"])


@unittest.skipUnless(Templar, "ansible-core is needed")
class ValidationTests(unittest.TestCase):
    def valid(self, **changes):
        config = {**DEFAULTS["udhcpd_server_settings"], **changes}
        variables = {**VALIDATE["vars"], "udhcpd_server_effective_config": config}
        return RECORDER.condition(variables, " and ".join(f"({c})" for c in VALIDATE["ansible.builtin.assert"]["that"]))

    def test_a_good_server_passes(self):
        self.assertTrue(self.valid(static_leases=[lease("02:00:00:00:00:01", "192.0.2.20"),
                                                  lease("02:00:00:00:00:02", "192.0.2.21")]))

    def test_bad_ranges_and_reservations_are_refused(self):
        cases = {
            "start after end": {"range_start": "192.0.2.180", "range_end": "192.0.2.170"},
            "reserved inside the range": {"static_leases": [lease("02:00:00:00:00:01", "192.0.2.175")]},
            "an address twice": {"static_leases": [lease("02:00:00:00:00:01", "192.0.2.20"),
                                                   lease("02:00:00:00:00:02", "192.0.2.20")]},
            "a MAC twice, in either case": {"static_leases": [lease("02:00:00:00:00:0a", "192.0.2.20"),
                                                              lease("02:00:00:00:00:0A", "192.0.2.21")]},
        }
        for name, changes in cases.items():
            with self.subTest(name):
                self.assertFalse(self.valid(**changes))

    def test_overlapping_servers_are_refused_and_split_ranges_pass(self):
        condition = OVERLAP["ansible.builtin.assert"]["that"][0]
        for theirs, expected in ((("192.0.2.180", "192.0.2.189"), True), (("192.0.2.175", "192.0.2.185"), False)):
            with self.subTest(theirs=theirs):
                variables = {**OVERLAP["vars"], "item": "other",
                             "udhcpd_server_effective_config": {"range_start": "192.0.2.170", "range_end": "192.0.2.179"}, "other": {"range_start": theirs[0], "range_end": theirs[1]}}
                self.assertEqual(RECORDER.condition(variables, condition), expected)


def tearDownModule():
    RECORDER.check()


@unittest.skipUnless(shutil.which("ansible-playbook"), "needs ansible-playbook")
class CheckModeTests(unittest.TestCase):
    """grumpyLab-core#162: a check run on a host without udhcpd skips the service instead of failing."""

    def test_a_fresh_host_previews_without_the_service(self):
        tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        names = [t["name"] for t in tasks]
        self.assertLess(names.index("Read the installed packages (check mode)"), names.index("Ensure udhcpd service state"))
        # package_facts needs the host's package manager, which this test host may lack:
        # the service task runs alone, with no packages known, as on a fresh host.
        steps = [t for t in tasks if t["name"] == "Ensure udhcpd service state"]
        with tempfile.TemporaryDirectory() as folder:
            play = [{"hosts": "localhost", "gather_facts": False, "tasks": steps, "vars": {
                "udhcpd_server_manage": True, "udhcpd_server_service_name": "udhcpd-not-installed",
                "udhcpd_server_package_name": "udhcpd-not-installed", "udhcpd_server_effective_config": {"enabled": True}}}]
            path = Path(folder) / "play.yml"
            path.write_text(json.dumps(play))
            (Path(folder) / "ansible.cfg").write_text("[defaults]\n")
            run = subprocess.run(["ansible-playbook", "--check", "-i", "localhost,", "-c", "local", str(path)],
                                 cwd=folder, capture_output=True, text=True,
                                 env={**os.environ, "ANSIBLE_CONFIG": str(Path(folder) / "ansible.cfg"),
                                      "ANSIBLE_NOCOLOR": "1"})
        shown = " ".join((run.stdout + run.stderr).split())
        self.assertEqual(run.returncode, 0, shown)
        self.assertRegex(shown, r"TASK \[Ensure udhcpd service state\] \*+ skipping")

    def test_the_restart_handler_has_the_same_condition(self):
        [handler] = yaml.safe_load((ROLE / "handlers/main.yml").read_text())
        self.assertIn("not ansible_check_mode or udhcpd_server_package_name in ansible_facts.packages", handler["when"])


if __name__ == "__main__":
    unittest.main()
