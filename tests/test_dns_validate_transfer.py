"""Render the refused-transfer check in validate-dns-server.yml with Ansible's
templating, so it is exercised without a server: dig's answer to a refused
AXFR is only comments, and any record means the zone was transferred."""

from pathlib import Path
import unittest

import yaml

try:
    from ansible.parsing.dataloader import DataLoader
    from ansible.template import Templar, trust_as_template
except ImportError:  # pragma: no cover - the toolbox has ansible-core 2.19+
    Templar = None

PLAYBOOK = Path(__file__).resolve().parents[1] / "orchestration/ansible/playbooks/validate-dns-server.yml"


@unittest.skipUnless(Templar, "ansible-core is needed")
class RefusedTransferTests(unittest.TestCase):
    def setUp(self):
        plays = yaml.safe_load(PLAYBOOK.read_text())
        [play] = [play for play in plays if play.get("hosts") == "dns_clients"]
        self.tasks = {task["name"]: task for task in play["tasks"]}
        [self.that] = self.tasks["Assert each transfer is refused"]["ansible.builtin.assert"]["that"]

    def refused(self, *lines):
        variables = {"item": {"stdout_lines": list(lines)}}
        templar = Templar(loader=DataLoader(), variables=variables)
        return templar.template(trust_as_template("{{ " + self.that + " }}"))

    def test_only_comments_is_a_refusal(self):
        self.assertTrue(self.refused())
        self.assertTrue(self.refused("; Transfer failed."))
        self.assertTrue(self.refused("", "  ; Transfer failed.", ""))

    def test_any_record_is_a_transfer(self):
        self.assertFalse(self.refused("zone.example. 300 IN SOA ns1.zone.example. admin.zone.example. 1 2 3 4 5"))
        self.assertFalse(self.refused("; Transfer failed.", "a.zone.example. 300 IN A 192.0.2.1"))

    def test_every_zone_is_asked_for_from_the_client(self):
        task = self.tasks["Ask for each zone's transfer, as a non-peer"]
        self.assertIn("AXFR", task["ansible.builtin.command"])
        self.assertIn("dns_server_target", task["ansible.builtin.command"])
        self.assertEqual(task["loop"], "{{ dns_server_zones }}")


if __name__ == "__main__":
    unittest.main()
