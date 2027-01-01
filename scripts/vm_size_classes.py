"""Validate the VM size classes and how host data uses them
(docs/specifications/infrastructure-as-code-specification.md#where-a-value-comes-from).

`validate(root)`, for a checkout or a checkout_paths.Tree, returns errors for
metadata/virtual-machines/size-classes.yaml and for every VM in VM_FILES. `resolve(vm, classes)` gives a VM's sizes: its class with
its overrides applied, as local.vm_sizes does in the private Terraform root.

Each VM's sizes must also fit its node: no more vCPUs than the node has CPU
threads (Proxmox won't start such a VM) and no more maximum memory than the
node has. The node's capacity is in HYPERVISORS; until it is known, the check
waits and `pending(root)` names what is missing. A VM that doesn't fit is
refused unless its size_overrides, each with its reason, bring it within.
"""

from __future__ import annotations

from pathlib import Path

import yaml

CLASSES = Path("metadata/virtual-machines/size-classes.yaml")
# Host data whose VMs the private Terraform root sizes by class: file -> list key.
VM_FILES = {
    Path("hosts/agents/agent-vms.yaml"): "agent_vms",
    Path("hosts/automation/automation-vms.yaml"): "automation_vms",
    Path("hosts/infra/infra-vms.yaml"): "infra_vms",
    Path("hosts/podman/hosts.yaml"): "podman_hosts",
}
# The nodes the VMs run on, and what each can hold: capacity.cpu_threads and capacity.memory_mb.
HYPERVISORS = Path("hosts/hypervisors/proxmox-standalone-nodes.yaml")
CAPACITY = ("cpu_threads", "memory_mb")
# Every class sets exactly these; the value is the lowest one a class may set.
MINIMUMS = {"cores": 1, "memory_mb": 512, "memory_min_mb": 512, "disk_size": 8, "swap_mb": 0}
# An override may also turn a feature off (memory_min_mb 0: no balloon device).
OVERRIDE_MINIMUMS = {**MINIMUMS, "memory_min_mb": 0}


def _is_size(value, low: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= low


def _class_errors(classes) -> list[str]:
    if not isinstance(classes, dict) or not classes:
        return [f"{CLASSES}: size_classes must map at least one class name to its sizes"]
    errors = []
    for name, sizes in classes.items():
        where = f"{CLASSES} {name}"
        if not isinstance(sizes, dict) or set(sizes) != set(MINIMUMS):
            errors.append(f"{where}: set exactly {', '.join(MINIMUMS)}")
            continue
        bad = [f for f, low in MINIMUMS.items() if not _is_size(sizes[f], low)]
        errors += [f"{where}.{f}: must be an integer of {MINIMUMS[f]} or more" for f in bad]
        if not bad and sizes["memory_min_mb"] > sizes["memory_mb"]:
            errors.append(f"{where}.memory_min_mb: must not exceed memory_mb")
    return errors


def resolve(vm: dict, classes: dict) -> dict:
    overrides = vm.get("size_overrides") or {}
    return {**classes[vm["size_class"]], **{field: entry["value"] for field, entry in overrides.items()}}


def _vm_errors(where: str, vm: dict, classes: dict) -> list[str]:
    errors = [f"{where}.{field}: sizes come from size_class; use size_overrides with a reason to depart from it"
              for field in MINIMUMS if field in vm]
    # Another form would give the node's own type without a word, and so restart the VM.
    if "cpu_type" in vm:
        cpu = vm["cpu_type"]
        if not isinstance(cpu, dict) or set(cpu) != {"value", "reason"} or not all(isinstance(text, str) and text.strip() for text in cpu.values()):
            errors.append(f"{where}.cpu_type: set exactly value and reason, each a text; without it the VM has its node's own type")
        elif cpu["value"] == "host":
            errors.append(f"{where}.cpu_type: host is what every VM has; remove the exception")
    size_class = vm.get("size_class")
    if not isinstance(size_class, str) or size_class not in classes:
        return errors + [f"{where}.size_class: use one of {', '.join(classes)}"]
    overrides = vm.get("size_overrides", {})
    if not isinstance(overrides, dict):
        return errors + [f"{where}.size_overrides: must map a size field to its value and reason"]
    usable = True
    for field, entry in overrides.items():
        label = f"{where}.size_overrides.{field}"
        if field not in OVERRIDE_MINIMUMS:
            errors.append(f"{label}: unknown size field (use {', '.join(OVERRIDE_MINIMUMS)})")
            usable = False
            continue
        if not isinstance(entry, dict) or set(entry) != {"value", "reason"}:
            errors.append(f"{label}: set exactly value and reason")
            usable = False
            continue
        if not isinstance(entry["reason"], str) or not entry["reason"].strip():
            errors.append(f"{label}.reason: say why the VM departs from its class")
        if not _is_size(entry["value"], OVERRIDE_MINIMUMS[field]):
            errors.append(f"{label}.value: must be an integer of {OVERRIDE_MINIMUMS[field]} or more")
            usable = False
        elif entry["value"] == classes[size_class][field]:
            errors.append(f"{label}: equals class {size_class}; remove the override")
    if usable:
        sizes = resolve(vm, classes)
        if sizes["memory_min_mb"] > sizes["memory_mb"]:
            errors.append(f"{where}: the balloon minimum ({sizes['memory_min_mb']}) exceeds "
                          f"the maximum memory ({sizes['memory_mb']})")
    return errors


def load_classes(root: Path) -> dict:
    data = yaml.safe_load((root / CLASSES).read_text()) if (root / CLASSES).exists() else None
    return data.get("size_classes") if isinstance(data, dict) else None


def node_capacity(root: Path) -> tuple[dict[str, dict], list[str], list[str]]:
    """({node: {field: value}} with the known fields only, errors, pending) from HYPERVISORS."""
    if not (root / HYPERVISORS).exists():
        return {}, [], []
    data = yaml.safe_load((root / HYPERVISORS).read_text()) or {}
    capacities, errors, pending = {}, [], []
    for node in data.get("hypervisors") or []:
        if not isinstance(node, dict) or not node.get("name"):
            continue
        where = f"{HYPERVISORS} {node['name']}.capacity"
        capacity = node.get("capacity")
        if not isinstance(capacity, dict) or set(capacity) != set(CAPACITY):
            errors.append(f"{where}: set exactly {', '.join(CAPACITY)} (null until known)")
            continue
        known = {}
        for field in CAPACITY:
            value = capacity[field]
            if value is None:
                pending.append(f"{where}.{field} (DISCOVER: read it on the node; VM sizes are not checked against it)")
            elif not _is_size(value, 1):
                errors.append(f"{where}.{field}: must be a positive integer, or null until known")
            else:
                known[field] = value
        capacities[node["name"]] = known
    return capacities, errors, pending


def pending(root: Path) -> list[str]:
    return node_capacity(root)[2]


def _fit_errors(where: str, vm: dict, sizes: dict, capacities: dict) -> list[str]:
    capacity = capacities.get(vm.get("node"))
    if not capacity:
        return []
    node, errors = vm["node"], []
    if "cpu_threads" in capacity and sizes["cores"] > capacity["cpu_threads"]:
        errors.append(f"{where}: {sizes['cores']} vCPUs exceed {node}'s {capacity['cpu_threads']} CPU threads, "
                      "and Proxmox won't start it; set size_overrides.cores with a reason, or use another node")
    if "memory_mb" in capacity and sizes["memory_mb"] > capacity["memory_mb"]:
        errors.append(f"{where}: {sizes['memory_mb']} MB of memory exceed {node}'s {capacity['memory_mb']} MB; "
                      "set size_overrides.memory_mb with a reason, or use another node")
    return errors


def validate(root: Path) -> list[str]:
    classes = load_classes(root)
    errors = _class_errors(classes)
    if errors:
        return errors
    capacities, errors, _ = node_capacity(root)
    for path, key in VM_FILES.items():
        if not (root / path).exists():
            continue
        vms = (yaml.safe_load((root / path).read_text()) or {}).get(key)
        if not isinstance(vms, list):
            errors.append(f"{path}: {key} must be a list")
            continue
        for vm in vms:
            if not isinstance(vm, dict):
                errors.append(f"{path}: each VM must be a mapping")
                continue
            where = f"{path} {vm.get('name') or '?'}"
            vm_errors = _vm_errors(where, vm, classes)
            errors += vm_errors
            if not vm_errors:
                errors += _fit_errors(where, vm, resolve(vm, classes), capacities)
    return errors
