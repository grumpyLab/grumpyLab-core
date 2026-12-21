"""The alias checks and comparison behind opnsense-aliases.yml (core#89)."""

import importlib.util
import unittest

import yaml

import configuration

ROOT = configuration.ROOT
spec = importlib.util.spec_from_file_location(
    "opnsense_aliases", ROOT / "orchestration/ansible/playbooks/filter_plugins/opnsense_aliases.py")
aliases = importlib.util.module_from_spec(spec)
spec.loader.exec_module(aliases)

POLICY = yaml.safe_load((configuration.TEST_DATA / "metadata/config/private/firewall-policy.yaml").read_text())["aliases"]


def alias(**fields):
    return {"name": "dns_servers", "type": "host", "content": ["192.0.2.10"], **fields}


class ErrorTests(unittest.TestCase):
    def test_the_test_data_is_valid(self):
        self.assertEqual(aliases.opnsense_alias_errors(POLICY), [])

    def test_each_mistake_is_named(self):
        cases = {
            "must be a letter or _": alias(name="9dns"),
            "32 at most": alias(name="a" * 33),
            "appears twice": None,
            "type must be one of": alias(type="url"),
            "at least one entry": alias(content=[]),
            "not an address or a host name": alias(content=["192.0.2.300"]),
            "no host bits set": alias(type="network", content=["203.0.113.5/24"]),
            "not a port or a range": alias(type="port", content=["ldap"]),
            "runs backwards": alias(type="port", content=["9000:8000"]),
            "outside 1-65535": alias(type="port", content=["70000"]),
            "lists an entry twice": alias(content=["192.0.2.10", "192.0.2.10"]),
            "unknown keys": alias(enabled=True),
        }
        for message, entry in cases.items():
            with self.subTest(message=message):
                given = [alias(), alias(name="DNS_servers")] if entry is None else [entry]
                errors = aliases.opnsense_alias_errors(given)
                self.assertTrue(any(message in error for error in errors), errors)

    def test_host_names_and_ranges_are_accepted(self):
        good = [alias(content=["dns1.lab.example.net", "2001:db8::1"]),
                alias(name="web_ports", type="port", content=["443", "8000:8080"])]
        self.assertEqual(aliases.opnsense_alias_errors(good), [])

    def test_a_list_is_required(self):
        self.assertEqual(aliases.opnsense_alias_errors({"name": "x"}), ["aliases: must be a list"])


class DiffTests(unittest.TestCase):
    def row(self, **fields):
        return {"name": "dns_servers", "type": "host", "content": "192.0.2.10", "description": "", "enabled": "1",
                **fields}

    def test_the_same_alias_in_any_of_the_assumed_formats_is_no_difference(self):
        wanted = [alias(content=["192.0.2.10", "192.0.2.11"])]
        for content in ("192.0.2.10,192.0.2.11", "192.0.2.11\n192.0.2.10", ["192.0.2.11", "192.0.2.10"]):
            for kind in ("host", "Host(s)"):
                with self.subTest(content=content, kind=kind):
                    self.assertEqual(aliases.opnsense_alias_diff(wanted, [self.row(content=content, type=kind)]),
                                     {"missing": [], "different": []})

    def test_missing_and_different_fields_are_reported(self):
        wanted = [alias(content=["192.0.2.10", "192.0.2.11"], description="DNS"), alias(name="other")]
        rows = [self.row(type="network", content="192.0.2.10,192.0.2.99", enabled="0")]
        self.assertEqual(aliases.opnsense_alias_diff(wanted, rows), {"missing": ["other"], "different": [
            {"name": "dns_servers", "fields": ["type: network here, host wanted", "content: 192.0.2.99 not wanted",
                                               "content: 192.0.2.11 missing", "description differs", "disabled"]}]})

    def test_aliases_the_configuration_does_not_name_are_left_out(self):
        rows = [self.row(), self.row(name="bogons", type="URL Table (IPs)", content="")]
        self.assertEqual(aliases.opnsense_alias_diff([alias()], rows), {"missing": [], "different": []})


if __name__ == "__main__":
    unittest.main()
