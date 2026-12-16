from pathlib import Path
import sys
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "orchestration/ansible/playbooks/filter_plugins"))
import dns_reverse  # noqa: E402

# The tests' own invented configuration (tests/config), never this installation's.
CONFIG = ROOT / "tests/config"

RECORDS = {
    "": [{"type": "NS", "values": ["ns1.example.test.", "ns2.example.test."]},
         {"type": "A", "value": "10.0.1.1"}],
    "infra01": {"type": "A", "value": "10.0.1.11"},
    "ns1": {"type": "A", "value": "10.0.1.11"},
    "infra02": {"type": "A", "values": ["10.0.1.12", "10.0.2.12"]},
    "www": {"type": "CNAME", "value": "infra01.example.test."},
    "outside": {"type": "A", "value": "192.0.2.1"},
}


class ReverseZoneTests(unittest.TestCase):
    def zones(self, networks, ptr_names=None):
        return {z["name"]: z for z in dns_reverse.octodns_reverse_zones(
            RECORDS, "example.test", networks, ptr_names, "zones/example.test.yaml")}

    def test_builds_ptr_records_per_network(self):
        zones = self.zones(["10.0.1.0/24", "10.0.2.0/24"])
        one = zones["1.0.10.in-addr.arpa"]["records"]
        self.assertEqual(one["11"], {"type": "PTR", "value": "infra01.example.test."})
        self.assertEqual(one["12"]["value"], "infra02.example.test.")
        self.assertEqual(one["1"]["value"], "example.test.")
        self.assertEqual(one[""]["type"], "NS")
        self.assertNotIn("outside", str(one))
        self.assertEqual(zones["2.0.10.in-addr.arpa"]["records"]["12"]["value"], "infra02.example.test.")
        self.assertIn("zones/example.test.yaml", zones["1.0.10.in-addr.arpa"]["source"])

    def test_override_and_wider_networks(self):
        zones = self.zones(["10.0.0.0/16"], {"10.0.1.11": "ns1.example.test."})
        records = zones["0.10.in-addr.arpa"]["records"]
        self.assertEqual(records["11.1"]["value"], "ns1.example.test.")
        self.assertEqual(records["12.2"]["value"], "infra02.example.test.")

    def test_rejects_non_octet_networks(self):
        with self.assertRaises(ValueError):
            dns_reverse.reverse_name("10.0.1.0/25")

    def test_zone_ptrs_use_the_ns_names(self):
        config = yaml.safe_load((CONFIG / "metadata/config/private/dns-server.yaml").read_text())
        forward = next(z for z in config["zones"] if z["name"] == config["reverse_zones"]["from"])
        records = yaml.safe_load((CONFIG / forward["source"]).read_text())
        zones = {z["name"]: z for z in dns_reverse.octodns_reverse_zones(
            records, forward["name"], config["reverse_zones"]["networks"], config["reverse_zones"]["ptr_names"])}
        # ptr_names gives the nsN names; other shared addresses keep the host.
        self.assertEqual(zones["2.0.192.in-addr.arpa"]["records"]["31"]["value"], "ns1.lab.example.net.")
        self.assertEqual(zones["2.0.192.in-addr.arpa"]["records"]["32"]["value"], "ns2.lab.example.net.")
        self.assertEqual(zones["100.51.198.in-addr.arpa"]["records"]["53"]["value"], "ns3.lab.example.net.")
        ptrs = sum(len(z["records"]) - 1 for z in zones.values())
        # The test zone's ten addresses in the four networks; 127.0.0.1 is outside.
        self.assertEqual(ptrs, 10)


if __name__ == "__main__":
    unittest.main()
