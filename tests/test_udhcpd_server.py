"""The udhcpd_server role picks each server's part by hostname or label, and refuses bad ranges.

The role's own expressions, from its task file, are evaluated as a play would and
replayed through a real play at the end (tests/ansible_play.py).
"""

from pathlib import Path
import sys
import unittest

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ansible_play  # noqa: E402
from ansible_play import Templar  # noqa: E402

RECORDER = ansible_play.Recorder()
ROLE = Path(__file__).resolve().parents[1] / "orchestration/ansible/roles/udhcpd_server"
TASKS = {task["name"]: task for task in yaml.safe_load((ROLE / "tasks/main.yml").read_text())}
DEFAULTS = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
MERGE = TASKS["Merge udhcpd profile with base settings"]["ansible.builtin.set_fact"]["udhcpd_effective_config"]
VALIDATE = TASKS["Validate this server's range and reservations"]
OVERLAP = TASKS["Refuse dynamic ranges that overlap another server's"]


def lease(mac, ip):
    return {"mac": mac, "ip": ip}


@unittest.skipUnless(Templar, "ansible-core is needed")
class ProfileTests(unittest.TestCase):
    def effective(self, host, groups, profiles):
        variables = {**DEFAULTS, "inventory_hostname": host, "group_names": groups, "udhcpd_profile": host,
                     "udhcpd_profiles": profiles}
        return RECORDER.render(variables, MERGE.strip())

    def test_a_label_gives_its_hosts_their_part_and_the_host_profile_wins(self):
        profiles = {"dhcp_lan": {"range_start": "192.0.2.100", "range_end": "192.0.2.149", "domain": "lab.example.net"},
                    "dhcp-a": {"range_start": "192.0.2.100", "range_end": "192.0.2.124"}}
        config = self.effective("dhcp-a", ["dhcp_lan", "linux"], profiles)
        self.assertEqual((config["range_start"], config["range_end"]), ("192.0.2.100", "192.0.2.124"))
        self.assertEqual(config["domain"], "lab.example.net")
        self.assertEqual(config["router"], DEFAULTS["udhcpd_settings"]["router"])

    def test_a_host_in_no_labelled_group_keeps_the_defaults(self):
        config = self.effective("other", ["linux"], {"dhcp_lan": {"range_start": "192.0.2.100"}})
        self.assertEqual(config["range_start"], DEFAULTS["udhcpd_settings"]["range_start"])


@unittest.skipUnless(Templar, "ansible-core is needed")
class ValidationTests(unittest.TestCase):
    def valid(self, **changes):
        config = {**DEFAULTS["udhcpd_settings"], **changes}
        variables = {**VALIDATE["vars"], "udhcpd_effective_config": config}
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
                             "udhcpd_effective_config": {"range_start": "192.0.2.170", "range_end": "192.0.2.179"},
                                          "other": {"range_start": theirs[0], "range_end": theirs[1]}}
                self.assertEqual(RECORDER.condition(variables, condition), expected)


def tearDownModule():
    RECORDER.check()


if __name__ == "__main__":
    unittest.main()
