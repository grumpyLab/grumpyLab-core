"""A Terraform root holds no fact, and a module no size (docs/specifications/infrastructure-as-code-specification.md#where-a-value-comes-from)."""

from pathlib import Path
import re
import tempfile
import unittest

import yaml

from configuration import CONFIG, ROOT, TEST_DATA, real_configuration

ROOTS = "iac/terraform/environments"
FACTS = {"an address": r"\b(?!0\.0\.0\.0\b)\d{1,3}(?:\.\d{1,3}){3}\b", "a VM's number": r"\b(?:vm_?id|template_vm_id)\s*=\s*\d+"}
# What a root that is older than the rule may keep, each until its step of the plan on core#643.
KEEPS = {("private/main.tf", "an address"): "step 1: lists that nothing reads go", ("private/network.tf", "an address"): "step 1",
         ("private/vms.tf", "an address"): "step 3: no VM has a block of its own", ("private/vms.tf", "a VM's number"): "step 3",
         ("private/vms.tf", "a host's name"): "steps 3 and 4: whether a VM is built is a field of its entry"}
# Each call passes these, so that no value has a second home.
PASSED = {"cores", "memory_mb", "disk_size", "vm_name", "node_name", "ipv4_address", "ipv4_gateway", "dns_servers", "search_domain", "cloud_init_user"}


def host_names(config):
    """Every host of the inventories but the nodes: Terraform needs a provider for each node, written out by name."""
    found = set()

    def walk(group):
        for key, value in group.items() if isinstance(group, dict) else ():
            found.update(value or {} if key == "hosts" else ())
            walk(value)
    for path in (config / "metadata/inventory").glob("*/hosts.yml"):
        walk(yaml.safe_load(path.read_text()))
    nodes = {node["name"] for path in (config / "hosts/hypervisors").glob("*.yaml") for node in (yaml.safe_load(path.read_text()) or {}).get("hypervisors") or []}
    return found - nodes


def code(text):
    """A file of Terraform without its comments; a # in quotes isn't one."""
    return re.sub(r'("(?:\\.|[^"\\\n])*")|/\*.*?\*/|(?:#|//)[^\n]*', lambda match: match[1] or "", text, flags=re.S)


def facts(config):
    """(file, kind) of each fact that is written in a root. The value isn't shown."""
    names = "|".join(map(re.escape, sorted(host_names(config))))
    kinds = {**FACTS, **({"a host's name": rf'"(?:{names})"'} if names else {})}
    files = [path for path in sorted((config / ROOTS).glob("*/*.tf")) if path.is_file()]
    return {(str(path.relative_to(config / ROOTS)), kind) for path in files for kind, pattern in kinds.items() if re.search(pattern, code(path.read_text()))}


class TerraformFacts(unittest.TestCase):
    def test_the_test_data_s_roots_hold_no_fact_and_a_mistake_is_found(self):
        self.assertEqual(facts(TEST_DATA), set())
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("metadata", "hosts"):
                (Path(tmp) / name).symlink_to(TEST_DATA / name)
            root = Path(tmp) / ROOTS / "private"
            root.mkdir(parents=True)
            (root / "a.tf").write_text('# 192.0.2.9\nurl = "https://example.net/#192.0.2.53"\n')
            (root / "b.tf").write_text("vm_id = 1053  # a number\n")
            (root / "c.tf").write_text('vm_name = "infra01"\nnode = "node01"\n')
            (root / "d.tf").write_text('/* "infra01"\n192.0.2.53 */ cidr = "0.0.0.0/0"  # vm_id = 1053\n')
            self.assertEqual(facts(Path(tmp)), {("private/a.tf", "an address"), ("private/b.tf", "a VM's number"), ("private/c.tf", "a host's name")})

    @real_configuration
    def test_the_configuration_s_roots_hold_no_new_fact(self):
        self.assertEqual(sorted(facts(CONFIG) - set(KEEPS)), [], "read it from hosts/ or metadata/")

    def test_a_module_has_no_default_for_a_size_or_a_name(self):
        # memory_min_mb still has one: a root that doesn't balloon leaves it out.
        found = {(path.parent.name, name) for path in (ROOT / "iac/terraform/modules").glob("*/*.tf")
                 for name, block in re.findall(r'(?ms)^variable "(\w+)" \{\n(.*?)^\}', path.read_text()) if re.search(r"(?m)^  default\s*=", block)}
        self.assertIn(("proxmox-vm", "on_boot"), found)  # it reads the defaults that are there
        self.assertEqual(sorted(name for _, name in found if name in PASSED), [])


if __name__ == "__main__":
    unittest.main()
