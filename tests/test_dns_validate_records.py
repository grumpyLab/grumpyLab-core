"""The secondary's records check in validate-dns-server.yml: equal serials with other records fail, and the message is all that shows (core#264)."""

import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
PLAYBOOK = ROOT / "orchestration/ansible/playbooks/validate-dns-server.yml"
SOA = "zone.example.\tIN\tSOA\tns1.zone.example. admin.zone.example. 7 3600 600 86400 300"
SHARED = [SOA, "a.zone.example.\t\tIN\tA\t192.0.2.1", "z.zone.example. IN\tTXT\t\"shared\"", SOA]


@unittest.skipUnless(shutil.which("ansible-playbook"), "needs Ansible (run in the toolbox)")
class RecordsCheck(unittest.TestCase):
    def check(self, primary, secondary, rc=0, stderr=""):
        """The task itself in a real play, on answers as dig gives them; two zones, and a primary that didn't answer."""
        [task] = [task for play in yaml.safe_load(PLAYBOOK.read_text()) for task in play.get("tasks") or []
                  if task.get("name") == "Assert the secondary serves its primaries' records"]
        other = [SOA.replace("zone.example", "other.example")]

        def answer(zone, lines, code=0, said=""):
            return {"item": {"item": [{"name": zone}, "192.0.2.53"], "rc": 0}, "rc": code, "stdout_lines": lines, "stdout": "\n".join(lines), "stderr": said}
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "play.yml").write_text(yaml.safe_dump([{
                "hosts": "two", "connection": "local", "gather_facts": False, "tasks": [task],
                "vars": {"dns_server_my_role": "secondary",
                         "dns_server_axfr": {"results": [{"item": {"name": "zone.example"}, "stdout_lines": secondary}, {"item": {"name": "other.example"}, "stdout_lines": other}]},
                         "dns_server_primary_axfr": {"results": [
                             {"item": {"item": [{"name": "zone.example"}, "192.0.2.54"], "rc": 9}, "skipped": True},
                             answer("zone.example", primary, rc, stderr), answer("other.example", other)]}}}], sort_keys=False))
            done = subprocess.run(["ansible-playbook", "-i", "two,", "play.yml"], cwd=tmp, capture_output=True, text=True, check=False,
                                  env={**os.environ, "ANSIBLE_NOCOLOR": "1", "ANSIBLE_CONFIG": str(ROOT / "orchestration/ansible/ansible.cfg")})
        return done.returncode, done.stdout

    def test_the_same_records_pass_whatever_their_order_and_spacing(self):
        code, said = self.check(SHARED, [SOA, "z.zone.example.\tIN TXT \"shared\"", "a.zone.example. IN A 192.0.2.1", SOA])
        self.assertEqual(code, 0, said)
        self.assertRegex(said, r"skipping: .*\(item=zone.example @192.0.2.54\)")

    def test_other_records_under_the_same_serial_fail_and_are_named_on_each_side(self):
        code, said = self.check([*SHARED, "new.zone.example. IN A 192.0.2.7"], [*SHARED, "old.zone.example. IN A 192.0.2.7"])
        self.assertNotEqual(code, 0, said)
        self.assertIn("zone.example: primary 192.0.2.53 serves other records. Only on the primary: new.zone.example. IN A 192.0.2.7. "
                      "Only here: old.zone.example. IN A 192.0.2.7", " ".join(said.split()))
        # Nothing of the zone itself around it: the message would be lost in a long one.
        self.assertNotIn("shared", said)
        self.assertLess(len(re.findall(r"^", said, re.M)), 40, said)

    def test_a_transfer_that_failed_or_is_empty_is_no_match(self):
        code, said = self.check([], SHARED, rc=9, stderr="; Transfer failed.")
        self.assertNotEqual(code, 0)
        self.assertIn("primary 192.0.2.53 failed the transfer (exit 9): ; Transfer failed.", " ".join(said.split()))
        self.assertNotEqual(self.check([], [])[0], 0)


if __name__ == "__main__":
    unittest.main()
