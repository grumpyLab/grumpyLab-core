"""The address plan: what is refused, what is only a warning (grumpyLab-core#432, #473, #474)."""

import contextlib
import copy
import io
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import address_plan  # noqa: E402
import checkout_paths  # noqa: E402

CONFIG = ROOT / "tests/config"
PLAN = {"segments": ["primary", "fs", "private", "dmz"], "ranges": [
    {"first": 1, "last": 5, "use": "Network devices"}, {"first": 11, "last": 19, "use": "Hypervisors", "files": ["hosts/hypervisors/*.yaml"]},
    {"first": 20, "last": 89, "use": "Machines"}, {"first": 170, "last": 189, "use": "DHCP", "dhcp": True, "segments": ["primary"]},
    {"first": 170, "last": 199, "use": "Printers", "segments": ["dmz"]}, {"first": 240, "last": 254, "use": "Firewalls"}]}


class AddressPlanTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "config"
        shutil.copytree(CONFIG, self.root)
        self.segments = yaml.safe_load((self.root / address_plan.SEGMENTS).read_text())
        self.plan = copy.deepcopy(PLAN)
        self.zone = self.root / "services/dns/zones/lab.example.net.yaml"
        self.before = self.check()[1]

    def check(self):
        (self.root / address_plan.SEGMENTS).write_text(yaml.safe_dump({**self.segments, "address_plan": self.plan}))
        return address_plan.validate(self.root)

    def record(self, name, address):
        records = yaml.safe_load(self.zone.read_text())
        self.zone.write_text(yaml.safe_dump({**records, name: {"ttl": 300, "type": "A", "values": [address]}}))

    def new_warnings(self):
        errors, warnings = self.check()
        self.assertEqual(errors, [])
        return [warning for warning in warnings if warning not in self.before]

    def test_without_a_plan_nothing_is_checked(self):
        self.record("new", "192.0.2.175")
        (self.root / address_plan.SEGMENTS).write_text(yaml.safe_dump(self.segments))
        self.assertEqual(address_plan.validate(self.root), ([], []))
        self.assertEqual(address_plan.validate(ROOT / "tests"), ([], []))  # no such file at all

    def test_a_fixed_address_in_a_dhcp_range_is_refused_wherever_it_stands(self):
        self.record("new", "192.0.2.175")
        self.assertIn("192.0.2.175 (new) is a fixed address, and DHCP hands it out too: 170-189, DHCP", self.check()[0])
        self.plan["outside"] = {"new": "somebody wanted it"}  # that is no reason for a conflict
        self.assertTrue(self.check()[0])
        self.record("new", "192.0.2.30")
        self.assertEqual(self.check()[0], [])
        for path, change in (("hosts/infra/infra-vms.yaml", lambda d: d["infra_vms"][0].update(service_addresses=["192.0.2.180"])),
                             ("metadata/inventory/private/hosts.yml", lambda d: d["all"].setdefault("hosts", {}).update(x1={"ansible_host": "192.0.2.181"}))):
            with self.subTest(path):
                old = (self.root / path).read_text()
                data = yaml.safe_load(old)
                change(data)
                (self.root / path).write_text(yaml.safe_dump(data))
                self.assertTrue(any("DHCP hands it out too" in error for error in self.check()[0]))
                (self.root / path).write_text(old)

    def test_core_and_configuration_in_two_folders(self):
        self.record("new", "192.0.2.175")
        found = self.check()
        self.assertTrue(found[0])
        self.assertEqual(address_plan.validate(checkout_paths.Tree(ROOT, self.root)), found)

    def test_the_same_octet_on_another_segment_is_no_dhcp(self):
        self.record("printer", "198.51.100.175")
        self.assertEqual(self.new_warnings(), [])

    def test_a_gap_is_named_as_one(self):
        self.record("new", "192.0.2.95")
        self.assertEqual(self.new_warnings(), ["192.0.2.95 (new) is in no range: 90-169 on primary is a gap of the plan"])
        self.record("new", "203.0.113.200")
        self.assertEqual(self.new_warnings(), ["203.0.113.200 (new) is in no range: 90-239 on private is a gap of the plan"])
        self.plan["outside"] = {"new": "it moves with the rebuild"}
        self.assertEqual(self.new_warnings(), [])
        self.record("elsewhere", "198.18.168.9")  # a segment that the plan doesn't cover
        self.assertEqual(self.new_warnings(), [])

    def test_a_machine_belongs_to_the_range_of_its_kind(self):
        path = self.root / "hosts/infra/infra-vms.yaml"
        data = yaml.safe_load(path.read_text())
        data["infra_vms"].append({"name": "infra09", "address": "192.0.2.15"})
        path.write_text(yaml.safe_dump(data))
        self.assertEqual(self.new_warnings(), ["192.0.2.15 (infra09) is in the range for Hypervisors (11-19) and is none by its host file"])
        self.plan["ranges"][2]["files"] = ["hosts/infra/*.yaml"]
        self.assertIn("192.0.2.15 (infra09) is in the range for Hypervisors (11-19) and is none by its host file; its kind has 20-89, Machines", self.check()[1])

    def test_a_plan_that_contradicts_itself_is_refused(self):
        for change, said in ((lambda p: p["ranges"].append({"first": 85, "last": 95, "use": "More"}), "85-95 on primary overlaps with 20-89"),
                             (lambda p: p["ranges"][0].update(first=6), "in that order"), (lambda p: p["ranges"][0].update(last=300), "in that order"),
                             (lambda p: p["ranges"][0].update(first=True), "in that order"), (lambda p: p["ranges"][0].pop("use"), "`use` says what it is for"),
                             (lambda p: p["ranges"][0].update(note="x"), "`use` says what it is for"), (lambda p: p["ranges"][3].update(dhcp="yes"), "true or false"),
                             (lambda p: p["ranges"][3].update(segments=["nowhere"]), "list some of"), (lambda p: p.update(segments=["nowhere"]), "network_segments"),
                             (lambda p: p["ranges"][1].update(files=["metadata/x.yaml"]), "under hosts/"), (lambda p: p.update(outside={"new": ""}), "with its reason"),
                             (lambda p: p.update(ranges={}), "expected `segments`"), (lambda p: p.update(range=[]), "expected `segments`")):
            with self.subTest(said):
                self.plan = copy.deepcopy(PLAN)
                change(self.plan)
                errors, warnings = self.check()
                self.assertTrue(any(said in error for error in errors), errors)
                self.assertEqual(warnings, [])

    def change(self, path, change):
        path = self.root / path
        data = yaml.safe_load(path.read_text())
        change(data)
        path.write_text(yaml.safe_dump(data))

    def refused(self, address):
        [error] = [error for error in address_plan.validate(self.root)[0] if error.startswith(address)]
        return error

    def test_one_address_on_two_machines_is_refused_with_or_without_a_plan(self):
        """In two host files, in a host file and the inventory, and in two entries of one file."""
        saved = {path: (self.root / path).read_text() for path in ("hosts/podman/hosts.yaml", "hosts/infra/infra-vms.yaml", str(address_plan.INVENTORY))}
        (self.root / address_plan.SEGMENTS).write_text(yaml.safe_dump(self.segments))
        self.assertEqual(address_plan.validate(self.root), ([], []))
        for path, change, machines in (
                ("hosts/podman/hosts.yaml", lambda d: d["podman_hosts"][0].update(address="192.0.2.61"), ("app01 (hosts/podman/hosts.yaml)", "workbench01 (hosts/agents/agent-vms.yaml")),
                (str(address_plan.INVENTORY), lambda d: d["all"].setdefault("hosts", {}).update(x1={"ansible_host": "192.0.2.61"}), ("x1 (metadata/inventory/private/hosts.yml)", "workbench01 (")),
                ("hosts/infra/infra-vms.yaml", lambda d: d["infra_vms"][1].update(address=d["infra_vms"][0]["address"]), ("infra01 (", "infra02 ("))):
            with self.subTest(path):
                self.change(path, change)
                error = self.refused("192.0.2.53" if "infra" in path and "hosts/" in path[:6] else "192.0.2.61")
                self.assertIn("is the fixed address of 2 machines", error)
                for machine in machines:
                    self.assertIn(machine, error)
                self.assertEqual(self.check()[0], [error])  # the same with a plan
                (self.root / address_plan.SEGMENTS).write_text(yaml.safe_dump(self.segments))
                (self.root / path).write_text(saved[path])

    def test_a_physical_dns_host_gets_no_address_of_any_other_machine(self):
        """core#459: hypervisors, agent hosts and container hosts count too, not only the VMs beside it."""
        for address in ("192.0.2.11", "192.0.2.61", "203.0.113.42", "192.0.2.2"):
            (self.root / "hosts/infra/infra-physical.yaml").write_text(yaml.safe_dump({"infra_physical_hosts": [{"name": "dns03", "address": address}]}))
            self.assertIn("dns03 (hosts/infra/infra-physical.yaml)", self.refused(address))

    def test_what_may_have_one_address(self):
        fixed = self.segments
        self.record("ns1", "192.0.2.61")  # one more name for workbench01
        self.change("hosts/agents/agent-vms.yaml", lambda d: d["agent_vms"][0].update(service_addresses=["192.0.2.61"]))  # the same machine
        self.change("hosts/podman/hosts.yaml", lambda d: d.update(allowed=[{"clients": ["192.0.2.61", "192.0.2.0/24"]}]))  # somebody else's
        self.assertEqual(self.check()[0], [])
        self.change("hosts/podman/hosts.yaml", lambda d: d["podman_hosts"][0].update(address="192.0.2.61"))
        self.assertTrue(self.check()[0])
        fixed["shared_addresses"] = {"192.0.2.61": "app01 takes it over"}
        self.assertEqual(self.check()[0], [])
        fixed["shared_addresses"]["192.0.2.62"] = "long gone"
        self.assertIn("metadata/networks/segments.yaml shared_addresses: 192.0.2.62 is on no two machines, so its line can go", self.check()[1])
        for wrong, said in (({"192.0.2.61": ""}, "with its reason"), (["192.0.2.61"], "with its reason"), ({"app01": "x"}, "'app01' is no IPv4 address")):
            fixed["shared_addresses"] = wrong
            self.assertTrue(any(said in error for error in self.check()[0]), said)

    def test_a_machines_own_name_points_to_one_of_its_addresses(self):
        for name, address in (("ns1", "192.0.2.61"), ("workbench01", "192.0.2.61")):  # a second name, and its own
            self.record(name, address)
            self.assertEqual(self.new_warnings(), [])
        self.record("app01", "192.0.2.61")
        [warning] = self.new_warnings()
        self.assertIn("services/dns/zones/lab.example.net.yaml: app01 points to 192.0.2.61 (workbench01), and the machine app01 has ", warning)

    def test_one_name_in_two_domains_is_two_machines(self):
        for name, others in (("workbench01.lab.example.net", 0), ("workbench01.other.example.net", 1)):
            self.change(str(address_plan.INVENTORY), lambda d: d["all"].setdefault("hosts", {}).update({name: {"ansible_host": "192.0.2.61"}}))
            self.assertEqual(len([error for error in self.check()[0] if "is the fixed address of 2 machines" in error]), others, name)

    def test_an_address_under_a_key_of_its_own_is_seen(self):
        self.change("hosts/podman/hosts.yaml", lambda d: d.update(ingress={"address": "192.0.2.175"}))
        self.assertIn("192.0.2.175 (ingress) is a fixed address, and DHCP hands it out too: 170-189, DHCP", self.check()[0])
        self.change("hosts/podman/hosts.yaml", lambda d: d.update(ingress={"address": "192.0.2.15"}))
        self.assertEqual(self.new_warnings(), [])  # it isn't the machine's own, so it says nothing of a kind

    def test_a_mistake_gets_a_sentence(self):
        old = self.segments["network_segments"]["private"]
        for wrong, said in (({}, "it has no cidr"), ({"cidr": "203.0.113.0/33"}, "'203.0.113.0/33' is no IPv4 network"), ("x", "it has no cidr")):
            self.segments["network_segments"]["private"] = wrong
            self.assertTrue(any(f"network_segments.private: {said}" in error or said in error for error in self.check()[0]), said)
        self.segments["network_segments"]["private"] = old
        (self.root / address_plan.SEGMENTS).write_text("- primary\n")
        self.assertEqual(address_plan.validate(self.root), (["metadata/networks/segments.yaml: expected a mapping, not a list"], []))
        self.zone.write_text("- www\n")
        self.assertIn("services/dns/zones/lab.example.net.yaml: a zone is a mapping of names to records, not a list", self.check()[0])

    def test_an_exception_for_nobody_is_mentioned(self):
        self.plan["outside"] = {"old-host": "it moves with the rebuild"}
        self.assertEqual(self.new_warnings(), ["metadata/networks/segments.yaml address_plan.outside: old-host has no fixed address any more, so its line can go"])

    def test_the_command_warns_and_fails(self):
        for address, code in (("192.0.2.95", 0), ("192.0.2.175", 1)):
            self.record("new", address)
            self.check()
            with mock.patch.object(address_plan, "tree", return_value=self.root), contextlib.redirect_stdout(io.StringIO()) as out, \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(address_plan.main(), code)
            self.assertIn(address, (err if code else out).getvalue())
        self.assertIn("\tpython3 scripts/address_plan.py\n", (ROOT / "Makefile").read_text())


if __name__ == "__main__":
    unittest.main()
