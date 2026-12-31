"""The sandbox host's isolated test network (docs/specifications/technical-specification.md#sandbox-test-network)."""

from __future__ import annotations

from pathlib import Path
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ANSIBLE = ROOT / "orchestration/ansible"


class TestNetworkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tasks = {t["name"]: t for t in yaml.safe_load((ANSIBLE / "roles/sandbox_host/tasks/main.yml").read_text())}
        cls.task = cls.tasks["Define the isolated test network for sandbox guests"]
        cls.block = cls.task["ansible.builtin.blockinfile"]

    def test_the_bridge_has_no_port_and_no_address(self):
        lines = [line.strip() for line in self.block["block"].splitlines()]
        self.assertIn("iface {{ sandbox_host_test_bridge }} inet manual", lines)
        self.assertIn("bridge-ports none", lines)
        self.assertFalse([line for line in lines if line.startswith(("address", "gateway"))])
        self.assertNotIn("MASQUERADE", self.block["block"])

    def test_it_reaches_neither_the_host_nor_another_network(self):
        for closed in ("net.ipv4.conf.{{ sandbox_host_test_bridge }}.forwarding=0",
                       "net.ipv6.conf.{{ sandbox_host_test_bridge }}.disable_ipv6=1",
                       "|| iptables -I INPUT -i {{ sandbox_host_test_bridge }} -j DROP"):
            self.assertIn(closed, self.block["block"])

    def test_the_hosts_own_bridges_are_refused(self):
        that = " ".join(self.tasks["Validate sandbox host inputs"]["ansible.builtin.assert"]["that"])
        for bridge in ("sandbox_host_nat.bridge", "ansible_facts.default_ipv4.interface"):
            self.assertIn(f"sandbox_host_test_bridge != {bridge}", that)

    def test_a_reload_adds_no_second_drop_rule_and_all_go_with_the_bridge(self):
        rule = "INPUT -i {{ sandbox_host_test_bridge }} -j DROP"
        lines = [line.strip() for line in self.block["block"].splitlines() if "iptables" in line]
        self.assertEqual(lines, [
            f"post-up   iptables -C {rule} 2>/dev/null || iptables -I {rule}",
            f"post-down while iptables -D {rule} 2>/dev/null; do :; done"])

    def test_a_reload_adds_no_second_nat_rule_and_all_go_with_the_bridge(self):
        nat = self.tasks["Define the NAT bridge for sandbox guests"]["ansible.builtin.blockinfile"]["block"]
        rule = "POSTROUTING -s {{ sandbox_host_nat.cidr }} -o {{ ansible_facts.default_ipv4.interface }} -j MASQUERADE"
        self.assertEqual([line.strip() for line in nat.splitlines() if "iptables" in line], [
            f"post-up   iptables -t nat -C {rule} 2>/dev/null || iptables -t nat -A {rule}",
            f"post-down while iptables -t nat -D {rule} 2>/dev/null; do :; done"])

    def test_it_has_its_own_marker_and_goes_with_the_setting(self):
        nat = self.tasks["Define the NAT bridge for sandbox guests"]["ansible.builtin.blockinfile"]
        self.assertNotEqual(self.block["marker"], nat["marker"])
        self.assertIn("'absent'", self.block["state"])

    def test_the_network_is_applied_when_either_block_changes(self):
        when = self.tasks["Apply network configuration"]["when"]
        self.assertEqual(when, "sandbox_host_bridge is changed or sandbox_host_test_network is changed")

    def test_the_playbook_passes_the_setting(self):
        play = (ANSIBLE / "playbooks/converge-sandbox-host.yml").read_text()
        self.assertIn("sandbox_host_test_bridge: \"{{ inner.test_bridge | default('') }}\"", play)


if __name__ == "__main__":
    unittest.main()
