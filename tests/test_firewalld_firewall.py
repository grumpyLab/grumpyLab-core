"""The host firewall of RedHat-family hosts (firewalld_firewall), and the DNS playbook's choice between it and UFW."""

from pathlib import Path
import unittest
import xml.etree.ElementTree as ET

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "orchestration/ansible/roles/firewalld_firewall"
CONVERGE = ROOT / "orchestration/ansible/playbooks/converge-dns-server.yml"


def ipset(sources) -> ET.Element:
    text = (ROLE / "templates/ipset.xml.j2").read_text()
    env = jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True)
    return ET.fromstring(env.from_string(text).render(ansible_managed="managed", item={"name": "dns", "sources": sources}).encode())


class RoleTests(unittest.TestCase):
    def setUp(self):
        self.tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        self.names = [task["name"] for task in self.tasks]
        self.by_name = dict(zip(self.names, self.tasks))
        self.defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())

    def test_a_set_holds_each_source_once(self):
        root = ipset(["192.0.2.0/24", "198.51.100.7", "192.0.2.0/24"])
        self.assertEqual([entry.text for entry in root.findall("entry")], ["192.0.2.0/24", "198.51.100.7"])
        self.assertEqual((root.get("type"), root.find("option").get("value")), ("hash:net", "inet"))

    def test_ssh_is_open_before_the_firewall_starts(self):
        self.assertEqual(self.defaults["firewalld_firewall_services"], ["ssh"])
        self.assertIn("'ssh' in firewalld_firewall_services", self.by_name["Check the settings"]["ansible.builtin.assert"]["that"])
        self.assertLess(self.names.index("Keep the open services open"),
                        self.names.index("Start firewalld, now and at every boot"))

    def test_firewalld_reads_the_sets_before_a_rule_names_one(self):
        order = ["Write each set of sources", "Start firewalld, now and at every boot",
                 "Read the sets before the rules name them", "Open each port to its sources"]
        self.assertEqual([name for name in self.names if name in order], order)
        self.assertEqual(self.by_name["Write each set of sources"]["notify"], "Reload firewalld")
        handlers = yaml.safe_load((ROLE / "handlers/main.yml").read_text())
        self.assertEqual([handler["name"] for handler in handlers], ["Reload firewalld"])

    def test_what_the_role_opens_and_closes_outlives_a_reboot(self):
        changes = [task["ansible.posix.firewalld"] for task in self.tasks if "ansible.posix.firewalld" in task]
        self.assertEqual([change["state"] for change in changes], ["enabled", "enabled", "disabled"])
        self.assertTrue(all(change["permanent"] is True for change in changes))

    def test_every_other_service_is_closed(self):
        loop = self.by_name["Close every other service"]["loop"]
        self.assertIn("difference(firewalld_firewall_services)", loop)


class DnsPlaybookTests(unittest.TestCase):
    def setUp(self):
        self.roles = {role["role"]: role for role in yaml.safe_load(CONVERGE.read_text())[-1]["roles"]}

    def test_each_family_gets_its_own_firewall(self):
        self.assertEqual(self.roles["ufw_firewall"]["when"], "ansible_facts.os_family == 'Debian'")
        self.assertEqual(self.roles["firewalld_firewall"]["when"], "ansible_facts.os_family == 'RedHat'")

    def test_both_open_dns_to_the_same_sources(self):
        [entry] = self.roles["firewalld_firewall"]["firewalld_firewall_sources"]
        self.assertIn("dns_server_ufw_rules", entry["sources"])
        self.assertEqual(self.roles["ufw_firewall"]["ufw_rules"], "{{ dns_server_ufw_rules }}")
        self.assertEqual(entry["ports"], [{"port": 53, "proto": "tcp"}, {"port": 53, "proto": "udp"}])


if __name__ == "__main__":
    unittest.main()
