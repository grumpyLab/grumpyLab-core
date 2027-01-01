"""An installation's own values and rules, checked by make config-check.

The core's tests run on invented test data, so they can't hold one installation
to its decisions. Two kinds of check do, on the configuration given:

- Pins (scripts/expected_values.py): the values an installation lists in
  metadata/config/private/expected-values.yaml, such as its DNS servers' addresses.
- Rules: what every installation's configuration must satisfy, such as every
  template target having images and an identity.

Each runs twice: on the test data here, so that make check in a core alone runs the
code, and marked real_configuration, so that make config-check runs it on an
installation.
"""

import functools
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock

import yaml

import configuration

ROOT = configuration.ROOT
sys.path.insert(0, str(ROOT / "scripts"))
import checkout_paths  # noqa: E402
import dns_server_config  # noqa: E402
import expected_values  # noqa: E402
from proxmox_config import Config  # noqa: E402

# The variables an installation's old settings name for the update key.
TSIG = {"name_env": "INTERNAL_DNS_KEY_NAME", "secret_env": "INTERNAL_DNS_KEY_SECRET",
        "algorithm_env": "INTERNAL_DNS_KEY_ALGORITHM"}
CATALOG = "metadata/config/shared/secrets-manager-catalog.yaml"
BASE = "converge-base.yml"
NOT_LINUX = ("opnsense", "synology")
AGENT_POOL = "agent-hosts"
AGENT_POOL_RIGHTS = ("/pool", f"/pool/{AGENT_POOL}")  # rights on /pool reach every pool


def write(folder: Path, relative: str, data) -> None:
    path = folder / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else yaml.safe_dump(data))


class LookupTests(unittest.TestCase):
    DATA = {"vms": [{"name": "a", "id": 1}, {"name": "b", "id": 2}], "flag": False}

    def test_keys_indexes_and_picks(self):
        self.assertEqual(expected_values.lookup(self.DATA, ["vms", {"name": "b"}, "id"]), 2)
        self.assertEqual(expected_values.lookup(self.DATA, ["vms", 0, "name"]), "a")
        self.assertEqual(expected_values.lookup(self.DATA, ["flag"]), False)
        self.assertEqual(expected_values.lookup(self.DATA, []), self.DATA)

    def test_what_isnt_there_is_missing(self):
        for key in (["nothing"], ["vms", 5], ["vms", {"name": "c"}], ["flag", "deeper"], ["vms", True],
                    ["vms", {"name": "a", "id": 1}]):
            with self.subTest(key=key), self.assertRaises(expected_values.Missing):
                expected_values.lookup(self.DATA, key)

    def test_a_pick_that_matches_two_items_is_missing(self):
        with self.assertRaises(expected_values.Missing):
            expected_values.lookup({"vms": [{"n": 1}, {"n": 1}]}, ["vms", {"n": 1}])


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.config = Path(self.enterContext(tempfile.TemporaryDirectory()))
        write(self.config, "hosts/vms.yaml", {"vms": [{"name": "a", "address": "192.0.2.5"}]})

    def check(self, *pins, raw=None):
        write(self.config, expected_values.FILE, raw if raw is not None else {"pins": list(pins)})
        return expected_values.check(self.config)

    def test_an_installation_without_the_file_pins_nothing(self):
        self.assertEqual(expected_values.check(self.config), [])

    def test_a_pin_that_holds_and_one_that_doesnt(self):
        key = ["vms", {"name": "a"}, "address"]
        self.assertEqual(self.check({"file": "hosts/vms.yaml", "key": key, "value": "192.0.2.5", "why": "x"}), [])
        [problem] = self.check({"file": "hosts/vms.yaml", "key": key, "value": "192.0.2.6"})
        self.assertIn("expected '192.0.2.6', found '192.0.2.5'", problem)

    def test_the_reason_is_shown_when_there_is_one(self):
        address = {"file": "hosts/vms.yaml", "key": ["vms", 0, "address"], "value": "192.0.2.6"}
        there = {"file": "hosts/vms.yaml", "key": ["vms"], "absent": True}
        for pin, message in ((address, "expected '192.0.2.6', found '192.0.2.5'"), (there, "is there, expected to be absent")):
            with self.subTest(message):
                [problem] = self.check(pin)
                self.assertTrue(problem.endswith(message), problem)
                [problem] = self.check({**pin, "why": "decided on\n  the ticket"})
                self.assertTrue(problem.endswith(f"{message} (why it is pinned: decided on the ticket)"), problem)

    def test_a_missing_file_key_or_fact_fails(self):
        problems = self.check({"file": "hosts/gone.yaml", "key": ["x"], "value": 1},
                              {"file": "hosts/vms.yaml", "key": ["gone"], "value": 1},
                              {"fact": "no.such.fact", "value": 1})
        self.assertEqual(len(problems), 3, problems)
        self.assertIn("gone.yaml not found", problems[0])
        self.assertIn("no key 'gone'", problems[1])
        self.assertIn("unknown fact", problems[2])

    def test_malformed_pins_fail(self):
        problems = self.check({"file": "hosts/vms.yaml"},
                              {"file": "hosts/vms.yaml", "fact": "dns.reverse_ptr_count", "value": 1},
                              {"file": "hosts/vms.yaml", "value": 1, "typo": 2},
                              {"file": "hosts/vms.yaml", "args": ["x"], "value": 1},
                              "a string")
        self.assertEqual(len(problems), 5, problems)
        self.assertIn("unknown field(s) typo", problems[2])
        self.assertIn("args go with a fact", problems[3])

    def test_what_must_not_be_there(self):
        def absent(*key, file="hosts/vms.yaml", **fields):
            return self.check({"file": file, "key": list(key), "absent": True, **fields})

        write(self.config, "hosts/zone.yaml", {"infra01": {"type": "A"}, "groups": {"old": {}}})
        self.assertEqual(absent("old-dns-a", file="hosts/zone.yaml", why="retired"), [])
        self.assertEqual(absent("groups", "older", file="hosts/zone.yaml"), [])
        for key in (["infra01"], ["groups", "old"]):  # an empty value is there too
            [problem] = absent(*key, file="hosts/zone.yaml")
            self.assertIn("is there, expected to be absent", problem)
        # What it can't know must not look like success.
        for problem, text in ((absent("x", file="hosts/gone.yaml"), "gone.yaml not found"),
                              (absent("grups", "old", file="hosts/zone.yaml"), "no key 'grups'"),
                              (absent("vms", {"name": "b"}), "a key in a mapping"),
                              (absent("groups", {"name": "b"}, file="hosts/zone.yaml"), "write it in quotes"),
                              (absent(), "goes with a key"),
                              (absent("x", value=1), "a value or absent"),
                              (self.check({"file": "hosts/zone.yaml", "key": ["x"], "absent": False}), "absent is true")):
            with self.subTest(text=text):
                self.assertEqual(len(problem), 1)
                self.assertIn(text, problem[0])

    def test_nearly_the_same_key_is_not_absent(self):
        write(self.config, "hosts/zone.yaml", "old-dns-a: {}\n17: {}\n'18': {}\n")

        def absent(key):
            return self.check({"file": "hosts/zone.yaml", "key": [key], "absent": True})

        for key in ("Old-DNS-A", "old-dns-a ", " old-dns-a", "17", 18):
            with self.subTest(key=key):
                [problem] = absent(key)
                self.assertIn("nearly the same key", problem)
        self.assertEqual(absent("old-dns-b"), [])
        # Written in the file's comment and in the script: a real typo can't be told from a name that is gone.
        self.assertEqual(absent("old-dns-aa"), [])

    def test_a_key_that_yaml_reads_as_something_else_is_not_absent(self):
        for text, key in (("no: {}\n", "no"), ("on: {}\n", "on"), ("2031-04-05: {}\n", "2031-04-05"), ("~: {}\n", "null")):
            write(self.config, "hosts/zone.yaml", text)
            with self.subTest(text=text):
                [problem] = self.check({"file": "hosts/zone.yaml", "key": [key], "absent": True})
                self.assertIn("can't tell", problem)
        write(self.config, "hosts/zone.yaml", "'no': {}\n")
        for pin in ("{file: hosts/zone.yaml, key: [no], absent: true}", "{file: hosts/zone.yaml, key: [~], absent: true}"):
            with self.subTest(pin=pin):
                [problem] = self.check(raw=f"pins: [{pin}]\n")
                self.assertIn("write it in quotes", problem)

    def test_a_key_is_a_flat_list(self):
        for pin in ({"value": 1}, {"absent": True}):
            for key in ("vms", 0, {"name": "a"}, None, ["vms", ["name"]], [["vms"], "x"]):
                with self.subTest(pin=pin, key=key):
                    [problem] = self.check({"file": "hosts/vms.yaml", "key": key, **pin})
                    self.assertIn("key is a list", problem)

    def test_a_file_with_two_documents_gives_a_message(self):
        write(self.config, "hosts/two.yaml", "a: 1\n---\nb: 2\n")
        for pin in ({"value": 1}, {"absent": True}):
            [problem] = self.check({"file": "hosts/two.yaml", "key": ["c"], **pin})
            self.assertIn("two.yaml is not one valid YAML document", problem)
        [problem] = self.check(raw="pins: []\n---\npins: []\n")
        self.assertIn("not one valid YAML document", problem)

    def test_a_file_outside_the_configuration_is_refused(self):
        for path in ("../core/Makefile", "/etc/passwd"):
            with self.subTest(path=path):
                [problem] = self.check({"file": path, "value": 1})
                self.assertIn("not the path of a file inside the configuration", problem)

    def test_the_file_has_one_key(self):
        for raw in ({"pins": [], "other": 1}, ["a list"], {"pins": "not a list"}):
            with self.subTest(raw=raw):
                self.assertEqual(len(self.check(raw=raw)), 1)
        self.assertEqual(self.check(raw=""), [])

    def test_a_playbook_name_is_a_name(self):
        [problem] = self.check({"fact": "ansible.play_hosts", "args": ["../../Makefile"], "value": []})
        self.assertIn("no playbook", problem)


class PlayHostsTests(unittest.TestCase):
    PLAYBOOK = "converge-proxmox-node.yml"
    NODES = ["node01", "node02", "node03"]

    def test_the_playbook_reads_the_configuration_given_whatever_the_environment_says(self):
        for value in (None, str(self.enterContext(tempfile.TemporaryDirectory()))):
            environ = {k: v for k, v in os.environ.items() if k != checkout_paths.CONFIG_VARIABLE}
            if value:
                environ[checkout_paths.CONFIG_VARIABLE] = value
            with self.subTest(variable=value), mock.patch.dict(os.environ, environ, clear=True):
                self.assertEqual(expected_values.play_hosts(configuration.TEST_DATA, self.PLAYBOOK), self.NODES)

    def test_only_limit_and_tags_reach_ansible(self):
        self.assertEqual(expected_values.play_hosts(configuration.TEST_DATA, self.PLAYBOOK, "--limit", "node02"),
                         ["node02"])
        self.assertEqual(expected_values.play_options(("--limit=node02", "--tags", "base")),
                         ["--limit", "node02", "--tags", "base"])
        for args in (("-i", "/etc/hosts"), ("-e", "@/etc/passwd"), ("--extra-vars=x=1"), ("--limit",),
                     ("--limit", "-i"), ("--limit=",), ("--list-tasks",)):
            with self.subTest(args=args), self.assertRaises(expected_values.Missing):
                expected_values.play_options(args if isinstance(args, tuple) else (args,))


class PinTests(unittest.TestCase):
    def test_the_test_data_holds_its_pins(self):
        self.assertEqual(expected_values.check(configuration.TEST_DATA), [])

    @configuration.real_configuration
    def test_this_installation_holds_its_pins(self):
        self.assertEqual(expected_values.check(configuration.CONFIG), [])


class Rules:
    """What every configuration must satisfy. A subclass sets `config`."""

    config: Path

    def path(self, relative: str) -> Path:
        return checkout_paths.tree(ROOT, self.config) / relative

    def load(self, relative: str):
        return yaml.safe_load(self.path(relative).read_text())

    def test_the_dns_configuration_has_no_errors(self):
        # It also refuses a zone record that reuses an infra VM's address.
        errors, _ = dns_server_config.validate(self.config)
        self.assertEqual(errors, [])

    def test_the_infra_vm_file_has_the_terraform_shape(self):
        vms = self.load("hosts/infra/infra-vms.yaml")["infra_vms"]
        self.assertIsInstance(vms, list)
        for vm in vms:
            self.assertEqual([k for k in dns_server_config.VM_KEYS if k not in vm], [], vm.get("name"))
            self.assertIn(vm["pool"], dns_server_config.POOLS)
            self.assertIsInstance(vm.get("protection", True), bool)
            self.assertIsInstance(vm["roles"], list)

    def test_every_template_target_has_images_and_an_identity(self):
        config = Config(ROOT, self.config)
        for name in config.target_names():
            with self.subTest(target=name):
                target = config.target(name)
                self.assertTrue(target.images)
                self.assertTrue(target.identity.secret_env)

    def test_each_proxmox_tokens_secret_is_in_the_catalog(self):
        catalog = {key["name"] for key in self.load(CATALOG)["keys"]}
        targets = self.load("metadata/config/private/proxmox-access.yaml")["pve_access_targets"]
        for target, data in targets.items():
            for name, identity in (data.get("identities") or {}).items():
                self.assertIn(identity["secret_env"], catalog, f"{name} on {target}")

    def test_the_update_key_is_the_primarys_own(self):
        # Or, until the installation's settings have changed, the variables named before, with the secret in the catalog.
        key = self.load("metadata/config/private/dns-server.yaml")["profiles"]["production"]["update_key"]
        catalog = {entry["name"] for entry in self.load(CATALOG)["keys"]}
        if key.get("generate"):
            self.assertEqual(set(key), {"generate", "name", "algorithm"})
            self.assertNotIn(TSIG["secret_env"], catalog)
        else:
            self.assertEqual(key, TSIG)
            self.assertIn(TSIG["secret_env"], catalog)

    def test_the_private_root_has_no_literal_domain_or_infra_address(self):
        root = self.path("iac/terraform/environments/private")
        main = re.sub(r" +=", " =", (root / "main.tf").read_text())  # terraform fmt aligns the equals signs
        self.assertIn("insecure = false", main)
        self.assertNotIn("insecure = true", main)
        vms = (root / "vms.tf").read_text()
        services = self.load("metadata/config/shared/defaults/services.yaml")
        domain = next(iter(services.values()))["private_domain"]
        infra = self.load("hosts/infra/infra-vms.yaml")["infra_vms"]
        for literal in (f'"{domain}"', *(f'"{vm["address"]}"' for vm in infra if vm.get("address"))):
            self.assertNotIn(literal, vms)

    def test_the_base_reaches_every_managed_linux_host(self):
        groups = self.load(expected_values.INVENTORY)["all"]["children"]
        linux = {host for name, group in groups.items() if name not in NOT_LINUX
                 for host in (group or {}).get("hosts") or {}}
        self.assertEqual(set(expected_values.play_hosts(self.config, BASE)), linux)

    def agent_vms(self):
        path = self.path("hosts/agents/agent-vms.yaml")  # optional: an installation may have no agent VMs
        return (yaml.safe_load(path.read_text()) or {}).get("agent_vms") or [] if path.is_file() else []

    def test_agent_vms_are_protected_and_alone_in_their_pool(self):
        # docs/specifications/technical-specification.md#agent-hosts-pool
        for vm in self.agent_vms():
            self.assertEqual((vm["pool"], vm["protection"]), (AGENT_POOL, True), vm["name"])
        infra = self.load("hosts/infra/infra-vms.yaml")["infra_vms"]
        self.assertEqual([vm["name"] for vm in infra if vm["pool"] == AGENT_POOL], [])

    def test_only_terraform_has_rights_on_the_agent_vms_pool(self):
        # An agent that could write to its own host's pool could change the host it runs on.
        targets = self.load("metadata/config/private/proxmox-access.yaml")["pve_access_targets"]
        holders = {name for target in targets.values() for name, identity in (target.get("identities") or {}).items()
                   for acl in identity.get("acls") or [] if acl["path"].rstrip("/") in AGENT_POOL_RIGHTS}
        self.assertLessEqual(holders, {"terraform"})

    def test_agent_vms_have_one_address_everywhere(self):
        groups = self.load(expected_values.INVENTORY)["all"]["children"]
        zone_name = self.load("metadata/config/shared/defaults/dns.yaml")["dns_defaults"]["private_zone"].rstrip(".")
        zone = self.load(f"services/dns/zones/{zone_name}.yaml")
        for vm in self.agent_vms():
            with self.subTest(vm=vm["name"]):
                # A host may be in several groups, and any of its entries can be the one Ansible uses.
                entries = {name: (group["hosts"][vm["name"]] or {}).get("ansible_host") for name, group in groups.items()
                           if vm["name"] in ((group or {}).get("hosts") or {})}
                self.assertIn("agent_hosts", entries)
                self.assertEqual({a for a in entries.values() if a}, {vm["address"]}, entries)
                self.assertLessEqual({value for record in dns_server_config._entries(zone.get(vm["name"])) if record["type"] in
                                      ("A", "CNAME") for value in record.get("values") or [record["value"]]}, {vm["address"]})


class TestDataRules(Rules, unittest.TestCase):
    config = configuration.TEST_DATA


class AgentVmRulesTests(unittest.TestCase):
    """The rules for agent VMs refuse what they are there for."""

    VMS, INFRA = "hosts/agents/agent-vms.yaml", "hosts/infra/infra-vms.yaml"
    ACCESS = "metadata/config/private/proxmox-access.yaml"

    def refuses(self, rule, relative, edit):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "config"
            shutil.copytree(configuration.TEST_DATA, config, ignore=shutil.ignore_patterns(".terraform"))
            data = yaml.safe_load((config / relative).read_text())
            edit(data)
            write(config, relative, data)
            rules = type("Edited", (Rules, unittest.TestCase), {"config": config})(rule)
            result = unittest.TestResult()
            rules.run(result)
            self.assertEqual((len(result.failures), result.errors), (1, []), (rule, relative))

    def test_pool_and_protection(self):
        rule = "test_agent_vms_are_protected_and_alone_in_their_pool"
        self.refuses(rule, self.VMS, lambda data: data["agent_vms"][0].update(protection=False))
        self.refuses(rule, self.VMS, lambda data: data["agent_vms"][0].update(pool="foundation"))
        self.refuses(rule, self.INFRA, lambda data: data["infra_vms"][0].update(pool=AGENT_POOL))

    def test_rights_on_the_pool(self):
        for path in AGENT_POOL_RIGHTS:
            self.refuses("test_only_terraform_has_rights_on_the_agent_vms_pool", self.ACCESS, lambda data, path=path: [
                target["identities"]["template-builder"]["acls"].append({"path": path, "role": "PVEVMUser"})
                for target in data["pve_access_targets"].values() if "template-builder" in target["identities"]])

    def test_addresses(self):
        rule = "test_agent_vms_have_one_address_everywhere"
        self.refuses(rule, self.VMS, lambda data: data["agent_vms"][0].update(address="192.0.2.99"))
        for group in ("agent_hosts", "cloud_vms"):
            self.refuses(rule, expected_values.INVENTORY, lambda data, group=group:
                         data["all"]["children"][group]["hosts"]["workbench01"].update(ansible_host="192.0.2.99"))
        self.refuses(rule, "services/dns/zones/lab.example.net.yaml",
                     lambda data: data.update(workbench01=[{"type": "TXT", "value": "x"}, {"type": "A", "value": "192.0.2.99"}]))


class InstallationRules(unittest.TestCase):
    config = configuration.CONFIG

    path, load, agent_vms = Rules.path, Rules.load, Rules.agent_vms


def _marked(rule):
    # A new function each time: marking the rule itself would mark the test data's copy too.
    @functools.wraps(rule)
    def check(self):
        return rule(self)
    return configuration.real_configuration(check)


# make config-check finds the checks by their mark, on the test method itself.
for _name in [name for name in vars(Rules) if name.startswith("test_")]:
    setattr(InstallationRules, _name, _marked(getattr(Rules, _name)))


if __name__ == "__main__":
    unittest.main()
