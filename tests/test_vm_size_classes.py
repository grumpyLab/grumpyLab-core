import copy
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import vm_size_classes  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
import configuration  # noqa: E402  (the configuration the tests are given)
import checkout_paths  # noqa: E402
# The core and the configuration given, for the scripts that read both.
TREE = checkout_paths.tree(ROOT, configuration.CONFIG)
INFRA = Path("hosts/infra/infra-vms.yaml")
VMS_TF = configuration.path("iac/terraform/environments/private/vms.tf")


def all_vms(root):
    return {vm["name"]: vm for path, key in vm_size_classes.VM_FILES.items()
            if (root / path).exists() for vm in yaml.safe_load((root / path).read_text())[key]}


class VmSizeClassTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        for path in (vm_size_classes.CLASSES, *vm_size_classes.VM_FILES):
            if configuration.path(path).exists():  # not every installation has every kind of VM
                (self.tmp / path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(configuration.path(path), self.tmp / path)
        self.classes = yaml.safe_load(configuration.path(vm_size_classes.CLASSES).read_text())
        self.infra = yaml.safe_load(configuration.path(INFRA).read_text())
        self.vm = self.infra["infra_vms"][0]

    def errors(self):
        (self.tmp / vm_size_classes.CLASSES).write_text(yaml.safe_dump(self.classes, sort_keys=False))
        (self.tmp / INFRA).write_text(yaml.safe_dump(self.infra))
        return "\n".join(vm_size_classes.validate(self.tmp))

    def test_repository_is_valid(self):
        self.assertEqual(vm_size_classes.validate(TREE), [])

    def test_classes_are_the_operators_figures(self):
        # The operator's figures. A change here needs a new operator decision.
        fields = ("cores", "memory_min_mb", "memory_mb", "disk_size", "swap_mb")
        figures = {name: tuple(sizes[f] for f in fields) for name, sizes in self.classes["size_classes"].items()}
        self.assertEqual(figures, {
            "small": (2, 1024, 2048, 32, 1024),
            "medium": (2, 2048, 4096, 32, 1024),
            "large": (4, 2048, 8192, 64, 2048),
            "xlarge": (6, 2048, 16384, 64, 2048),
        })

    def test_rejects_malformed_classes(self):
        good = copy.deepcopy(self.classes)
        small = self.classes["size_classes"]["small"]
        for change, text in (({"memory_min_mb": 4096}, "must not exceed memory_mb"),
                             ({"memory_min_mb": 0}, "memory_min_mb: must be an integer of 512"),
                             ({"cores": True}, "cores: must be an integer"),
                             ({"disk_size": "32"}, "disk_size: must be an integer"),
                             ({"disk": 32}, "set exactly")):
            with self.subTest(change):
                small.update(change)
                self.assertIn(text, self.errors())
                self.classes = copy.deepcopy(good)
                small = self.classes["size_classes"]["small"]
        self.classes = {"size_classes": {}}
        self.assertIn("at least one class", self.errors())

    def test_missing_class_file_is_an_error(self):
        (self.tmp / vm_size_classes.CLASSES).unlink()
        self.assertTrue(vm_size_classes.validate(self.tmp))

    def test_vm_must_name_a_known_class(self):
        for value in ("huge", None, ["small"]):
            self.vm["size_class"] = value
            self.assertIn(f"{self.vm['name']}.size_class: use one of small, medium, large, xlarge", self.errors())
        del self.vm["size_class"]
        self.assertIn(f"{self.vm['name']}.size_class", self.errors())

    def test_sizes_outside_the_class_are_rejected(self):
        self.vm["cores"] = 4
        self.assertIn(f"{self.vm['name']}.cores: sizes come from size_class", self.errors())

    def test_another_processor_type_needs_a_value_and_a_reason(self):
        for cpu, text in (("x86-64-v2-AES", "set exactly value and reason"), ({"value": "x86-64-v2-AES", "reason": ""}, "set exactly"), ({"value": "host", "reason": "x"}, "remove the exception")):
            self.vm["cpu_type"] = cpu
            self.assertIn(text, self.errors())
        self.vm["cpu_type"] = {"value": "x86-64-v2-AES", "reason": "x"}
        self.assertNotIn("cpu_type", self.errors())

    def test_override_needs_a_value_and_a_reason(self):
        for overrides, text in (
            ({"disk_size": 40}, "set exactly value and reason"),
            ({"disk_size": {"value": 40}}, "set exactly value and reason"),
            ({"disk_size": {"value": 40, "reason": " "}}, "reason: say why"),
            ({"disk_size": {"value": "40", "reason": "x"}}, "value: must be an integer"),
            ({"disk_size": {"value": 32, "reason": "x"}}, "equals class small"),
            ({"disk": {"value": 40, "reason": "x"}}, "unknown size field"),
            ({"memory_min_mb": {"value": 4096, "reason": "x"}}, "exceeds the maximum memory"),
            ([], "size_overrides: must map"),
            (None, "size_overrides: must map"),
        ):
            with self.subTest(overrides):
                self.vm["size_overrides"] = overrides
                self.assertIn(text, self.errors())

    def test_valid_override_wins_over_the_class(self):
        self.vm.update(size_class="xlarge", size_overrides={"cores": {"value": 4, "reason": "The node has 4 threads."}})
        self.assertEqual(self.errors(), "")
        sizes = vm_size_classes.resolve(self.vm, self.classes["size_classes"])
        self.assertEqual((sizes["cores"], sizes["memory_mb"]), (4, 16384))

    @configuration.real_configuration  # this installation's private root
    def test_terraform_passes_every_resolved_size_to_the_module(self):
        modules = re.findall(r'(?ms)^module "(\w+)" \{\n(.*?)^\}', VMS_TF.read_text())
        self.assertEqual(len(modules), 4)
        for name, body in modules:
            # A module without for_each sizes one host, which it names in the key.
            key = f'"{name}"' if "for_each" not in body else "each.key"
            for field in ("cores", "memory_mb", "memory_min_mb", "disk_size"):
                self.assertRegex(body, rf"(?m)^  {field} += local\.vm_sizes\[{re.escape(key)}\]\.{field}$", name)

    @unittest.skipUnless(shutil.which("terraform"), "terraform is in the toolbox image")
    @configuration.real_configuration  # this installation's private root
    def test_terraform_resolves_the_same_sizes(self):
        # Only the locals of vms.tf: no provider, state or variable is involved.
        block = re.search(r"(?ms)^locals \{\n.*?^\}\n", VMS_TF.read_text()).group(0)
        (self.tmp / "main.tf").write_text(f'locals {{\n  repo = "{configuration.CONFIG}"\n  core = "{ROOT}"\n}}\n{block}')
        result = subprocess.run(["terraform", f"-chdir={self.tmp}", "console"], input="jsonencode(local.vm_sizes)\n",
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        resolved = json.loads(json.loads(result.stdout))
        classes = vm_size_classes.load_classes(TREE)
        # Single-host modules (no for_each) are always sized; the other VMs only once enabled_vms lists them.
        single = {name for name, body in re.findall(r'(?ms)^module "(\w+)" \{\n(.*?)^\}', VMS_TF.read_text())
                  if "for_each" not in body}
        enabled = set(re.findall(r'"(\w+)"', re.search(r"(?m)^  enabled_vms = toset\((.*)\)$", block).group(1)))
        expected = {name: vm_size_classes.resolve(vm, classes) for name, vm in all_vms(TREE).items()
                    if name in enabled | single}
        self.assertEqual(resolved, expected)


class AutomationVmTests(unittest.TestCase):
    def test_their_file_is_known_and_checked_like_the_others(self):
        path = Path("hosts/automation/automation-vms.yaml")
        self.assertIn(f"{path}\toptional", (ROOT / "metadata/configuration-layout.tsv").read_text().splitlines())
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in (vm_size_classes.CLASSES, path):
            (root / name).parent.mkdir(parents=True)
        shutil.copy(configuration.path(vm_size_classes.CLASSES), root / vm_size_classes.CLASSES)
        (root / path).write_text("automation_vms: [{name: runner01, size_class: nosuchclass}]\n")
        self.assertIn(f"{path} runner01.size_class", "\n".join(vm_size_classes.validate(root)))


class NodeCapacityTests(unittest.TestCase):
    """Each VM's sizes fit its node; invented nodes."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        for path in (vm_size_classes.CLASSES, *vm_size_classes.VM_FILES):
            if configuration.path(path).exists():  # not every installation has every kind of VM
                (self.tmp / path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(configuration.path(path), self.tmp / path)
        self.infra = yaml.safe_load(configuration.path(INFRA).read_text())
        self.vm = self.infra["infra_vms"][0]
        self.vm.update(node="node01", size_class="large")
        self.vm.pop("size_overrides", None)
        self.nodes = {"hypervisors": [{"name": "node01", "capacity": {"cpu_threads": 2, "memory_mb": 16384}},
                                      {"name": "node02", "capacity": {"cpu_threads": None, "memory_mb": None}}]}

    def errors(self):
        (self.tmp / INFRA).write_text(yaml.safe_dump(self.infra))
        path = self.tmp / vm_size_classes.HYPERVISORS
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(self.nodes))
        return "\n".join(vm_size_classes.validate(self.tmp))

    def test_a_vm_with_more_vcpus_than_its_node_is_refused(self):
        self.assertIn("4 vCPUs exceed node01's 2 CPU threads", self.errors())

    def test_an_override_that_fits_passes(self):
        self.vm["size_overrides"] = {"cores": {"value": 2, "reason": "node01 has two threads"}}
        self.assertEqual(self.errors(), "")

    def test_an_override_that_still_does_not_fit_is_refused(self):
        self.vm["size_overrides"] = {"cores": {"value": 3, "reason": "not enough"}}
        self.assertIn("3 vCPUs exceed node01's 2 CPU threads", self.errors())

    def test_more_memory_than_the_node_has_is_refused(self):
        self.nodes["hypervisors"][0]["capacity"] = {"cpu_threads": 8, "memory_mb": 4096}
        self.assertIn("8192 MB of memory exceed node01's 4096 MB", self.errors())
        self.vm["size_overrides"] = {"memory_mb": {"value": 4096, "reason": "a small node"}}
        self.assertEqual(self.errors(), "")

    def test_an_unknown_capacity_is_pending_not_checked(self):
        self.vm["node"] = "node02"
        self.assertEqual(self.errors(), "")
        self.assertEqual(len(vm_size_classes.pending(self.tmp)), 2)
        self.assertIn("node02.capacity.cpu_threads (DISCOVER", vm_size_classes.pending(self.tmp)[0])

    def test_a_node_without_capacity_data_is_an_error(self):
        self.nodes["hypervisors"][0].pop("capacity")
        self.assertIn("node01.capacity: set exactly cpu_threads, memory_mb", self.errors())
        self.nodes["hypervisors"][0]["capacity"] = {"cpu_threads": 0, "memory_mb": None}
        self.assertIn("cpu_threads: must be a positive integer", self.errors())

    def test_every_node_in_the_repository_records_its_capacity(self):
        capacities, errors, _ = vm_size_classes.node_capacity(TREE)
        self.assertEqual(errors, [])
        self.assertTrue(capacities)


if __name__ == "__main__":
    unittest.main()
