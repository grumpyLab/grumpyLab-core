"""The host firewall of RedHat-family hosts (firewalld_firewall), and the DNS playbook's choice between it and UFW."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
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

    def test_the_default_zone_is_checked_before_anything_changes(self):
        stop = self.names.index("Stop if the rules would go into another zone")
        self.assertEqual(self.names[stop - 2:stop + 1], ["See whether firewalld runs", "Read the default zone", "Stop if the rules would go into another zone"])
        changing = ("ansible.posix.firewalld", "ansible.builtin.template", "ansible.builtin.systemd_service")
        self.assertGreater(min(n for n, task in enumerate(self.tasks) if any(key in task for key in changing)), self.names.index("Stop if an interface or a source is in another zone"))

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


@unittest.skipUnless(shutil.which("ansible-playbook"), "needs Ansible (run in the toolbox)")
class RunningFirewallTests(unittest.TestCase):
    """The tasks between the start and the rules, in a real play; firewall-cmd is a stand-in that notes its reloads."""

    ZONES = "drop (active)\n  target: DROP\n  interfaces: {}\n  sources: {}\n  services: \n\npublic (default, active)\n  target: default\n  interfaces: eth0\n  sources: 192.0.2.0/24\n"

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.tmp / "firewall-cmd").write_text(
            f'#!/bin/sh\ncd {self.tmp}\ncase "$*" in\n  --reload) echo reload >> reloads;;\n'
            "  --get-default-zone) cat zone;;\n  --list-all-zones) cat zones;;\n  --permanent*) cat zones-kept;;\n  *--get-entries) test -e entries || exit 1; cat entries;;\nesac\n")
        (self.tmp / "firewall-cmd").chmod(0o755)
        (self.tmp / "firewall-offline-cmd").write_text(f"#!/bin/sh\ncase $1 in --list-all-zones) cat {self.tmp}/zones-stopped;; *) cat {self.tmp}/zone-stopped;; esac\n")
        (self.tmp / "firewall-offline-cmd").chmod(0o755)
        (self.tmp / "zone-stopped").write_text("public\n")
        (self.tmp / "zone").write_text("public\n")
        for name in ("zones", "zones-kept", "zones-stopped"):
            (self.tmp / name).write_text(self.ZONES.format("", ""))
        tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        names = [task["name"] for task in tasks]
        self.zone = tasks[names.index("Read the default zone"):names.index("Stop if an interface or a source is in another zone") + 1]
        next(task for task in self.zone if "network's settings" in task["name"])["ansible.builtin.command"]["argv"][3:] = [str(self.tmp / "network")]
        self.tasks = self.zone + tasks[names.index("Read the sets before the rules name them"):names.index("Open each port to its sources")]

    def play(self, sources=("192.0.2.0/24", "198.51.100.7", "192.0.2.0/24"), zone="public", runs=True, tasks=None):
        (self.tmp / "play.yml").write_text(yaml.safe_dump([{
            "hosts": "two", "connection": "local", "gather_facts": False, "tasks": tasks or self.tasks,
            "vars": {"firewalld_firewall_zone": zone, "firewalld_firewall_state": {"rc": 0 if runs else 252},
                     "firewalld_firewall_sources": [{"name": "dns", "sources": list(sources), "ports": []}]}}]))
        (self.tmp / "ansible.cfg").write_text("[defaults]\n")
        done = subprocess.run(["ansible-playbook", "-i", "two,", "play.yml"], cwd=self.tmp, capture_output=True, text=True, check=False,
                              env={**os.environ, "PATH": f"{self.tmp}:{os.environ['PATH']}", "ANSIBLE_NOCOLOR": "1",
                                   "ANSIBLE_CONFIG": str(self.tmp / "ansible.cfg")})
        reloads = self.tmp / "reloads"
        return done.returncode, " ".join(done.stdout.split()), len(reloads.read_text().split()) if reloads.exists() else 0

    def test_a_set_that_runs_as_written_needs_no_reload(self):
        (self.tmp / "entries").write_text("198.51.100.7\n192.0.2.0/24\n")
        code, said, reloads = self.play()
        self.assertEqual((code, reloads), (0, 0), said)
        self.assertIn("changed=0", said)

    def test_a_set_that_firewalld_has_not_read_is_loaded(self):
        # Unknown, with a source too many (it would keep its access), and with one too few.
        for running in (None, "192.0.2.0/24\n198.51.100.7\n203.0.113.9\n", "192.0.2.0/24\n", ""):
            with self.subTest(running=running):
                (self.tmp / "reloads").unlink(missing_ok=True)
                (self.tmp / "entries").unlink(missing_ok=True)
                if running is not None:
                    (self.tmp / "entries").write_text(running)
                code, said, reloads = self.play()
                self.assertEqual((code, reloads), (0, 1), said)

    def test_another_default_zone_stops_it(self):
        (self.tmp / "entries").write_text("192.0.2.0/24\n198.51.100.7\n")
        (self.tmp / "zone").write_text("internal\n")
        code, said, _ = self.play()
        self.assertNotEqual(code, 0)
        self.assertIn("the default zone of two is internal", said)
        for name in ("zones", "zones-kept"):
            (self.tmp / name).write_text(self.ZONES.format("", "").replace("public", "internal"))
        self.assertEqual(self.play(zone="internal")[0], 0)

    def test_a_stopped_firewalld_is_asked_through_its_settings(self):
        (self.tmp / "zone-stopped").write_text("drop\n")
        code, said, _ = self.play(runs=False, tasks=self.zone)
        self.assertNotEqual(code, 0)
        self.assertIn("the default zone of two is drop", said)
        self.assertEqual(self.play(runs=True, tasks=self.zone)[0], 0)
        (self.tmp / "zone-stopped").write_text("public\n")
        self.assertEqual(self.play(runs=False, tasks=self.zone)[0], 0)

    def test_an_interface_or_a_source_in_another_zone_stops_it(self):
        for name, runs, text, said in (("network", True, "[connection]\nzone = drop\n", "settings name drop."),
                                       ("zones", True, self.ZONES.format("eth1", ""), "drop has the interfaces: eth1."),
                                       ("zones-kept", True, self.ZONES.format("", "192.0.2.9"), "drop has the sources: 192.0.2.9."),
                                       ("zones-stopped", False, self.ZONES.format("eth0", ""), "drop has the interfaces: eth0.")):
            with self.subTest(name=name):
                (self.tmp / name).write_text(text)
                code, shown, _ = self.play(runs=runs, tasks=self.zone)
                self.assertNotEqual(code, 0)
                self.assertIn(said, shown)


class DnsPlaybookTests(unittest.TestCase):
    def setUp(self):
        self.roles = {role["role"]: role for role in yaml.safe_load(CONVERGE.read_text())[-1]["roles"]}

    def test_newer_package_lists_are_no_change(self):
        tasks = yaml.safe_load((ROOT / "orchestration/ansible/roles/bind9_server/tasks/main.yml").read_text())
        [task] = [task for task in tasks if task["name"] == "Refresh the package lists (Debian)"]
        self.assertIs(task["changed_when"], False)

    def test_each_family_gets_its_own_firewall(self):
        self.assertEqual(self.roles["ufw_firewall"]["when"], "ansible_facts.os_family == 'Debian'")
        self.assertEqual(self.roles["firewalld_firewall"]["when"], "ansible_facts.os_family == 'RedHat'")

    def test_both_open_dns_to_the_same_sources(self):
        [entry] = self.roles["firewalld_firewall"]["firewalld_firewall_sources"]
        self.assertIn("dns_server_ufw_rules", entry["sources"])
        self.assertEqual(self.roles["ufw_firewall"]["ufw_firewall_rules"], "{{ dns_server_ufw_rules }}")
        self.assertEqual(entry["ports"], [{"port": 53, "proto": "tcp"}, {"port": 53, "proto": "udp"}])


if __name__ == "__main__":
    unittest.main()
