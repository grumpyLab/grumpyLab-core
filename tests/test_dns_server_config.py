from pathlib import Path
import shutil
import sys
import tempfile
import unittest

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import dns_server_config  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
# The tests' own invented configuration (tests/config), never this installation's.
CONFIG = ROOT / "tests/config"


class DnsServerConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / dns_server_config.CONFIG).parent.mkdir(parents=True)
        zone = self.tmp / "services/dns/zones/lab.example.net.yaml"
        zone.parent.mkdir(parents=True)
        shutil.copy(CONFIG / "services/dns/zones/lab.example.net.yaml", zone)
        self.data = yaml.safe_load((CONFIG / dns_server_config.CONFIG).read_text())
        for path in (dns_server_config.VMS, dns_server_config.SEGMENTS, dns_server_config.DOMAIN_DEFAULTS):
            (self.tmp / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(CONFIG / path, self.tmp / path)
        self.vms = yaml.safe_load((CONFIG / dns_server_config.VMS).read_text())

    def validate(self):
        (self.tmp / dns_server_config.CONFIG).write_text(yaml.safe_dump(self.data))
        (self.tmp / dns_server_config.VMS).write_text(yaml.safe_dump(self.vms))
        return dns_server_config.validate(self.tmp)

    def place_vms(self):
        for vm, node, address in zip(self.vms["infra_vms"], ("node01", "node02"),
                                     ("192.0.2.53", "192.0.2.54")):
            vm.update(node=node, address=address, vmid=1000 + int(address.rsplit(".", 1)[1]), name_confirmed=True)

    def test_test_config_has_no_errors(self):
        errors, pending = dns_server_config.validate(CONFIG)
        self.assertEqual(errors, [])
        self.assertIsInstance(pending, list)

    def test_unknown_production_values_are_pending(self):
        production = self.data["profiles"]["production"]
        production.update(soa_rname=None, recursion=None, forwarders=None, validate_clients=[])
        for vm in self.vms["infra_vms"]:
            vm.update(address=None, vmid=None)
        errors, pending = self.validate()
        self.assertEqual(errors, [])
        # 4 profile items, and address and VMID for each of the 2 VMs (names
        # and nodes are decided).
        self.assertEqual(len(pending), 8)
        self.assertTrue(any("infra01.address" in item and "DECIDE" in item for item in pending))
        self.vms["infra_vms"][1]["name_confirmed"] = False
        _, pending = self.validate()
        self.assertTrue(any("infra02.name is a proposal" in item for item in pending))
        self.assertTrue(any("soa_rname" in item and "DISCOVER" in item for item in pending))

    def test_set_production_values_clear_pending(self):
        self.data["profiles"]["production"].update(
            soa_rname="hostmaster.example.", recursion=False, validate_clients=["client"])
        self.place_vms()
        errors, pending = self.validate()
        self.assertEqual((errors, pending), ([], []))

    def test_decisions_are_set(self):
        # The decisions' shape: addresses .53/.54 (VMID 1000 + last octet), recursion,
        # and all four internal segments as query sources.
        placed = {vm["name"]: (vm["address"], vm["vmid"]) for vm in self.vms["infra_vms"]}
        self.assertEqual(placed, {"infra01": ("192.0.2.53", 1053), "infra02": ("192.0.2.54", 1054)})
        production = self.data["profiles"]["production"]
        self.assertIs(production["recursion"], True)
        self.assertEqual(production["query_sources"],
                         ["10.20.30.0/24"])
        # The SOA contact, and no forwarders.
        self.assertEqual(production["soa_rname"], "hostmaster.example.net.")
        self.assertEqual(production["forwarders"], [])
        _, pending = dns_server_config.validate(CONFIG)
        self.assertFalse(any("soa_rname" in item or "forwarders" in item for item in pending))
        self.assertFalse(any(".address" in item or ".vmid" in item or "recursion is not set" in item
                             or "query_sources" in item for item in pending))

    def test_zone_records_do_not_use_infra_vm_addresses(self):
        # The zone copy must not reuse the infra VMs' addresses.
        errors, _ = dns_server_config.validate(CONFIG)
        self.assertFalse(any("uses the address of infra VM" in e for e in errors))
        zone = self.tmp / "services/dns/zones/lab.example.net.yaml"
        records = yaml.safe_load(zone.read_text())
        records["stale"] = {"ttl": 3600, "type": "A", "value": "192.0.2.53"}
        records["multi"] = {"ttl": 3600, "type": "A", "values": ["192.0.2.99", "192.0.2.54"]}
        records["infra01"] = {"ttl": 3600, "type": "A", "value": "192.0.2.53"}
        zone.write_text(yaml.safe_dump(records))
        errors, _ = self.validate()
        clashes = sorted(e for e in errors if "uses the address of infra VM" in e)
        self.assertEqual(len(clashes), 2, clashes)
        self.assertIn("'multi' A 192.0.2.54", clashes[0])
        self.assertIn("'stale' A 192.0.2.53", clashes[1])

    def test_recursion_is_never_open(self):
        production = self.data["profiles"]["production"]
        production.update(recursion=True, forwarders=[],
                          query_sources=["10.20.30.0/24", "0.0.0.0/0", "198.51.100.0/24"])
        errors, _ = self.validate()
        self.assertTrue(any("no open resolver" in e and "0.0.0.0/0" in e and "198.51.100.0/24" in e
                            for e in errors))
        production["recursion"] = False
        errors, _ = self.validate()
        self.assertFalse(any("open resolver" in e for e in errors))

    def test_forwarders_pending_only_with_recursion(self):
        production = self.data["profiles"]["production"]
        production.update(recursion=True, forwarders=None)
        errors, pending = self.validate()
        self.assertEqual(errors, [])
        self.assertTrue(any("forwarders" in item and "DISCOVER" in item for item in pending))
        for value in ([], ["192.0.2.1"]):
            production["forwarders"] = value
            errors, pending = self.validate()
            self.assertEqual(errors, [])
            self.assertFalse(any("forwarders" in item for item in pending))
        production.update(recursion=False, forwarders=None)
        errors, pending = self.validate()
        self.assertEqual(errors, [])
        self.assertFalse(any("forwarders" in item for item in pending))

    def test_dnssec_policy(self):
        production = self.data["profiles"]["production"]
        for policy in dns_server_config.DNSSEC_POLICIES:
            production["dnssec_policy"] = policy
            errors, _ = self.validate()
            self.assertEqual(errors, [], policy)
        self.data["profiles"]["sandbox"]["dnssec_policy"] = "fast"
        errors, _ = self.validate()
        self.assertTrue(any("sandbox.dnssec_policy: use none, default, insecure" in e for e in errors))
        self.data["profiles"]["sandbox"]["dnssec_policy"] = "default"
        # Two primaries would each sign with their own keys.
        self.vms["infra_vms"][1]["roles"] = ["dns-primary"]
        errors, _ = self.validate()
        self.assertTrue(any("exactly one dns-primary VM" in e and "not 2" in e for e in errors))
        production["dnssec_policy"] = "none"
        errors, _ = self.validate()
        self.assertFalse(any("dnssec_policy" in e for e in errors))

    def test_rejects_malformed_values(self):
        production = self.data["profiles"]["production"]
        production.update(address="192.0.2.53", soa_rname="no-dot", query_sources=["300.0.0.0/8"],
                          recursion=False, forwarders=["192.0.2.1"])
        errors, _ = self.validate()
        joined = "\n".join(errors)
        for field in ("address: servers and peers belong in", "soa_rname", "query_sources",
                      "forwarders: set only with recursion"):
            self.assertIn(field, joined)

    def test_rejects_bad_vm_placement_and_roles(self):
        self.place_vms()
        first, second = self.vms["infra_vms"]
        first["address"] = "203.0.113.53"
        second.update(node=first["node"], vmid=first["vmid"], pool="shared",
                      roles=["dns-secondary", "dhcp"])
        errors, _ = self.validate()
        joined = "\n".join(errors)
        for text in ("outside segment primary", "shares a Proxmox node", "vmid: 1053 is used",
                     "unknown role 'dhcp'", "pool: use foundation or production"):
            self.assertIn(text, joined)
        first["roles"] = ["ldap"]
        errors, _ = self.validate()
        self.assertTrue(any("dns-primary role" in error for error in errors))

    def test_vm_file_has_the_terraform_shape(self):
        # vms.tf (private root) reads infra_vms as a list with these keys.
        data = yaml.safe_load((CONFIG / dns_server_config.VMS).read_text())
        self.assertIsInstance(data["infra_vms"], list)
        for vm in data["infra_vms"]:
            self.assertEqual([k for k in dns_server_config.VM_KEYS if k not in vm], [], vm.get("name"))
            self.assertIn(vm["pool"], dns_server_config.POOLS)
            self.assertIsInstance(vm.get("protection", True), bool)
            self.assertIsInstance(vm["roles"], list)
        self.assertEqual([vm["name"] for vm in data["infra_vms"]], ["infra01", "infra02"])

    def test_infra_vms_must_be_a_list(self):
        for value in (None, {"infra01": {}}):
            self.vms["infra_vms"] = value
            errors, _ = self.validate()
            self.assertTrue(any("must be a list" in error for error in errors), value)
        self.vms["infra_vms"] = []
        errors, _ = self.validate()
        self.assertEqual(errors, [])

    def test_service_names_follow_roles(self):
        self.place_vms()
        names = dns_server_config.service_names(self.vms["infra_vms"], dns_server_config.private_domain(CONFIG))
        self.assertEqual(names["ns1"], {"type": "A", "value": "192.0.2.53", "vm": "infra01"})
        self.assertEqual(names["ns2"]["value"], "192.0.2.54")
        self.assertEqual(names["ldap01"], {"type": "CNAME", "value": "infra01.lab.example.net.", "vm": "infra01"})
        self.assertEqual(names["ldap02"]["vm"], "infra02")
        # The secondary listed first still becomes ns2: primaries come first.
        names = dns_server_config.service_names(list(reversed(self.vms["infra_vms"])), dns_server_config.private_domain(CONFIG))
        self.assertEqual(names["ns1"]["vm"], "infra01")

    def test_service_addresses_carry_the_ns_names(self):
        self.place_vms()
        first, second = self.vms["infra_vms"]
        first["service_addresses"] = ["192.0.2.11"]
        errors, _ = self.validate()
        self.assertEqual([e for e in errors if "service_addresses" in e or "service address" in e], [])
        names = dns_server_config.service_names(self.vms["infra_vms"], dns_server_config.private_domain(CONFIG))
        self.assertEqual(names["ns1"], {"type": "A", "value": "192.0.2.11", "vm": "infra01"})
        self.assertEqual(names["ns2"]["value"], "192.0.2.54")  # no service address: the VM's own

    def test_rejects_bad_service_addresses(self):
        self.place_vms()
        first, second = self.vms["infra_vms"]
        first["service_addresses"] = ["192.0.2.11", "not-an-ip", "203.0.113.5", "192.0.2.54"]
        second["service_addresses"] = ["192.0.2.11"]
        errors, _ = self.validate()
        joined = "\n".join(errors)
        for text in ("invalid IPv4 address 'not-an-ip'", "203.0.113.5 is outside segment",
                     "192.0.2.11 is used by another VM", "service address 192.0.2.54 is also a VM's own address"):
            self.assertIn(text, joined)
        first["service_addresses"] = "192.0.2.11"
        errors, _ = self.validate()
        self.assertTrue(any("must be a list" in e for e in errors))

    def test_outside_secondaries(self):
        self.place_vms()
        self.data["outside_secondaries"] = [{"name": "old-ns3", "address": "192.168.4.13",
                                             "reason": "hardware; a managed server replaces it"}]
        errors, _ = self.validate()
        self.assertEqual(errors, [])
        self.vms["infra_vms"][0]["service_addresses"] = ["192.0.2.11"]
        self.data["outside_secondaries"] = [
            {"name": "Bad_Name", "address": "192.0.2.53", "reason": ""},
            {"name": "dup", "address": "203.0.113.5", "reason": "x", "until": "later"},
            {"name": "dup", "address": "192.0.2.11", "reason": "x"},
            {"name": "ip", "address": "not-an-ip", "reason": "x"},
            "old-ns3",
        ]
        errors, _ = self.validate()
        joined = "\n".join(errors)
        for text in ("[0].name: 'Bad_Name' must be a host name", "[0].reason: say why",
                     "192.0.2.53 belongs to a VM", "[1]: unknown keys until",
                     "203.0.113.5 must be inside RFC 1918", "[2].name: dup is listed twice",
                     "192.0.2.11 belongs to a VM", "invalid IPv4 address 'not-an-ip'", "[4]: must be a mapping"):
            self.assertIn(text, joined)
        self.data["outside_secondaries"] = {"name": "old-ns3"}
        errors, _ = self.validate()
        self.assertIn("outside_secondaries: must be a list ([] or left out when none)", errors)

    def test_rejects_bad_reverse_zones(self):
        self.data["reverse_zones"] = {"from": "nope.example", "networks": ["192.0.2.0/25", "192.0.0.0/16"],
                                      "ptr_names": {"192.0.2.53": "infra01"}}
        errors, _ = self.validate()
        joined = "\n".join(errors)
        for text in ("reverse_zones.from", "must be a /8, /16 or /24", "overlaps", "absolute name"):
            self.assertIn(text, joined)

    def test_the_production_key_is_the_primarys_own_or_named_as_before(self):
        production = self.data["profiles"]["production"]
        self.assertTrue(production["update_key"]["generate"])
        production["update_key"] = {"name_env": "A_NAME", "secret_env": "A_SECRET", "algorithm_env": "AN_ALGORITHM"}
        self.assertEqual(self.validate()[0], [])
        production["update_key"]["secret"] = "c2VjcmV0"
        self.assertTrue(any("never values" in error for error in self.validate()[0]))
        production["update_key"] = {"generate": True, "name": "k", "algorithm": "hmac-sha256", "secret": "c2VjcmV0"}
        self.assertTrue(any("never values" in error for error in self.validate()[0]))
        production["update_key"] = {"generate": True, "name": "a b", "algorithm": "hmac-md5"}
        self.assertEqual(len(self.validate()[0]), 2)

    def test_the_transfer_key_is_named_and_never_given(self):
        production = self.data["profiles"]["production"]
        self.assertEqual(self.validate()[0], [])  # optional
        production["transfer_key"] = {"name": "grumpylab-transfer", "algorithm": "hmac-sha256"}
        self.assertEqual(self.validate()[0], [])
        for wrong, text in (({"secret": "c2VjcmV0"}, "never values"), ({"name": "a b"}, "invalid key name"),
                            ({"algorithm": "hmac-md5"}, "use hmac-sha"), ({"name": production["update_key"]["name"]}, "the update key has that name")):
            with self.subTest(wrong=wrong):
                production["transfer_key"] = {"name": "grumpylab-transfer", "algorithm": "hmac-sha256", **wrong}
                self.assertTrue(any(text in error for error in self.validate()[0]), self.validate()[0])
        production["transfer_key"] = {"name": "grumpylab-transfer", "algorithm": "hmac-sha256"}
        # Two primaries would each make a key of their own.
        self.vms["infra_vms"][1]["roles"] = ["dns-primary"]
        self.assertTrue(any("transfer_key: needs exactly one dns-primary VM" in error for error in self.validate()[0]))
        self.vms["infra_vms"][1]["roles"] = ["dns-secondary"]
        self.data["profiles"]["sandbox"]["transfer_key"] = production["transfer_key"]
        self.assertTrue(any("only production has one" in error for error in self.validate()[0]))

    def test_octodns_signs_with_the_primarys_key(self):
        provider = {"class": "octodns_bind.Rfc2136Provider", "host": "192.0.2.53", "key_name": "grumpylab-update",
                    "key_algorithm": "hmac-sha256", "key_secret": "env/INTERNAL_DNS_KEY_SECRET"}
        config = self.tmp / dns_server_config.OCTODNS
        for change, wrong in (({}, None), ({"key_name": "other"}, "key_name"), ({"key_algorithm": None}, "key_algorithm"),
                              ({"key_secret": "env/SOMETHING_ELSE"}, "key_secret")):
            with self.subTest(change=change):
                config.write_text(yaml.safe_dump({"providers": {"live": {**provider, **change}, "files": {"class": "x"}}}))
                errors, _ = self.validate()
                self.assertEqual([error.split(":")[0] for error in errors],
                                 [f"services/dns/config.yaml live.{wrong}"] if wrong else [])

    def test_rejects_unsupported_record_types_and_unknown_names(self):
        zone = self.tmp / "services/dns/zones/lab.example.net.yaml"
        records = yaml.safe_load(zone.read_text())
        records["weird"] = {"type": "NAPTR", "value": "x"}
        zone.write_text(yaml.safe_dump(records))
        self.data["validate_names"] = ["no-such-name"]
        errors, _ = self.validate()
        joined = "\n".join(errors)
        self.assertIn("NAPTR", joined)
        self.assertIn("no-such-name", joined)

    def test_outside_names_are_checked_with_recursion(self):
        self.data["validate_outside_names"] = ["example.com", "bad name; id", "ns1.lab.example.net"]
        self.data["validate_broken_dnssec_name"] = None
        errors, _ = self.validate()
        joined = "\n".join(errors)
        self.assertIn("'bad name; id' must be a public DNS name", joined)
        self.assertIn("ns1.lab.example.net is in a zone these servers answer themselves", joined)
        self.assertIn("validate_broken_dnssec_name: None", joined)
        self.data["validate_outside_names"] = ["example.com"]
        errors, _ = self.validate()
        self.assertTrue(any("list several public names" in error for error in errors))
        self.data["profiles"]["production"]["recursion"] = False
        errors, _ = self.validate()
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
