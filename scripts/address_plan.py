#!/usr/bin/env python3
"""An installation's address plan (docs/data-specification.md#address-plan): what the last octet of an address says.

`address_plan` in metadata/networks/segments.yaml is optional. `validate(root)` returns (errors, warnings):
a plan that contradicts itself and a fixed address that DHCP also hands out are errors; an address in no range,
or a machine outside the range of its kind, is a warning. `make config-check` runs `python3 scripts/address_plan.py`.
"""

from __future__ import annotations

import ipaddress
from pathlib import Path, PurePosixPath
import sys

import yaml

from checkout_paths import tree, yaml_problem

SEGMENTS = Path("metadata/networks/segments.yaml")
INVENTORY = Path("metadata/inventory/private/hosts.yml")
ZONES = "services/dns/zones/*.yaml"
HOSTS = "hosts/**/*.yaml"
FIELDS = {"first", "last", "use", "segments", "dhcp", "files"}
# Where a host file keeps a machine's own addresses.
ADDRESS_FIELDS = ("address", "ansible_endpoint", "storage_address", "service_addresses")


def _load(path: Path) -> dict:
    return (yaml.safe_load(path.read_text()) or {}) if path.exists() else {}


def _addresses(value) -> list[ipaddress.IPv4Address]:
    found = []
    for item in value if isinstance(value, list) else [value]:
        try:
            found.append(ipaddress.IPv4Address(str(item).split("/")[0]))
        except ValueError:
            continue
    return found


def fixed_addresses(root) -> dict[ipaddress.IPv4Address, dict[str, set]]:
    """address -> {"names": who has it, "files": the host files that describe it}."""
    found: dict = {}

    def add(value, name, file=None) -> None:
        for address in _addresses(value):
            entry = found.setdefault(address, {"names": set(), "files": set()})
            entry["names"].add(str(name))
            if file:
                entry["files"].add(file)

    base = (root / SEGMENTS).parents[2]  # the configuration's folder: `root` may be a checkout_paths.Tree of two
    for path in sorted(base.glob(ZONES)):
        for name, entry in _load(path).items():
            for record in entry if isinstance(entry, list) else [entry]:
                if isinstance(record, dict) and record.get("type") == "A":
                    add(record.get("values") or record.get("value"), name)

    def inventory(node) -> None:
        for key, value in node.items() if isinstance(node, dict) else ():
            if isinstance(value, dict) and "ansible_host" in value:
                add(value["ansible_host"], key)
            inventory(value)

    inventory(_load(root / INVENTORY))

    def machines(node, file) -> None:
        if isinstance(node, dict):
            if isinstance(node.get("name"), str):
                for field in ADDRESS_FIELDS:
                    if node.get(field):
                        add(node[field], node["name"], file)
            node = list(node.values())
        for item in node if isinstance(node, list) else ():
            machines(item, file)

    for path in sorted(base.glob(HOSTS)):
        machines(_load(path), path.relative_to(base).as_posix())
    return found


def _plan_errors(plan, networks: dict) -> list[str]:
    where = f"{SEGMENTS} address_plan"
    if not isinstance(plan, dict) or set(plan) - {"segments", "ranges", "outside"} or not isinstance(plan.get("ranges"), list):
        return [f"{where}: expected `segments`, `ranges` (a list) and, if needed, `outside`"]
    errors = []
    covered = plan.get("segments")
    if not isinstance(covered, list) or not covered or set(map(str, covered)) - set(networks):
        return [f"{where}.segments: list segments of network_segments"]
    for name in covered:
        if ipaddress.IPv4Network(networks[name]["cidr"]).prefixlen != 24:
            errors.append(f"{where}.segments: {name} is no /24, so its last octet isn't the host's number")
    if not isinstance(plan.get("outside", {}), dict) or not all(isinstance(why, str) and why.strip() for why in plan.get("outside", {}).values()):
        errors.append(f"{where}.outside: give each name with its reason")
    taken: dict[str, dict[int, str]] = {str(name): {} for name in covered}
    for index, entry in enumerate(plan["ranges"]):
        label = f"{where}.ranges[{index}]"
        if not isinstance(entry, dict) or set(entry) - FIELDS or not str(entry.get("use") or "").strip():
            errors.append(f"{label}: use {', '.join(sorted(FIELDS))}; `use` says what it is for")
            continue
        first, last = entry.get("first"), entry.get("last")
        if type(first) is not int or type(last) is not int or not 0 < first <= last < 255:
            errors.append(f"{label}: first and last must be 1 to 254, in that order")
            continue
        if not isinstance(entry.get("dhcp", False), bool):
            errors.append(f"{label}.dhcp: must be true or false")
        if not isinstance(entry.get("files", []), list) or not all(isinstance(file, str) and file.startswith("hosts/") for file in entry.get("files", [])):
            errors.append(f"{label}.files: list paths or patterns under hosts/")
        own = entry.get("segments", covered)
        if not isinstance(own, list) or not own or set(map(str, own)) - set(taken):
            errors.append(f"{label}.segments: list some of address_plan.segments")
            continue
        for name in own:
            clash = sorted({taken[name][octet] for octet in range(first, last + 1) if octet in taken[name]})
            if clash:
                errors.append(f"{label}: {first}-{last} on {name} overlaps with {', '.join(clash)}")
            taken[name].update({octet: f"{first}-{last}" for octet in range(first, last + 1)})
    return errors


def _gap(octet: int, ranges: list[dict]) -> str:
    """The whole gap around an octet, such as 90-109."""
    inside = {number for entry in ranges for number in range(entry["first"], entry["last"] + 1)}
    first = last = octet
    while first - 1 > 0 and first - 1 not in inside:
        first -= 1
    while last + 1 < 255 and last + 1 not in inside:
        last += 1
    return f"{first}-{last}"


def _claims(entry: dict, files: set) -> bool:
    return any(PurePosixPath(file).match(pattern) for file in files for pattern in entry.get("files", []))


def validate(root) -> tuple[list[str], list[str]]:
    data = _load(root / SEGMENTS)
    plan = data.get("address_plan")
    if plan is None:
        return [], []
    networks = data.get("network_segments") or {}
    errors, warnings = _plan_errors(plan, networks), []
    if errors:
        return errors, []
    segments = {name: ipaddress.IPv4Network(networks[name]["cidr"]) for name in plan["segments"]}
    outside = plan.get("outside", {})
    for address, entry in sorted(fixed_addresses(root).items()):
        segment = next((name for name, network in segments.items() if address in network), None)
        if segment is None:
            continue
        octet, who = int(address) & 255, f"{address} ({', '.join(sorted(entry['names']))})"
        ranges = [item for item in plan["ranges"] if segment in item.get("segments", plan["segments"])]
        own = next((item for item in ranges if item["first"] <= octet <= item["last"]), None)
        if own and own.get("dhcp"):
            errors.append(f"{who} is a fixed address, and DHCP hands it out too: {own['first']}-{own['last']}, {own['use']}")
            continue
        if entry["names"] & set(outside):
            continue
        if own is None:
            warnings.append(f"{who} is in no range: {_gap(octet, ranges)} on {segment} is a gap of the plan")
            continue
        kind = [item for item in ranges if _claims(item, entry["files"])]
        if entry["files"] and own not in kind and (kind or own.get("files")):
            belongs = f"; its kind has {kind[0]['first']}-{kind[0]['last']}, {kind[0]['use']}" if kind else ""
            warnings.append(f"{who} is in the range for {own['use']} ({own['first']}-{own['last']}) and is none by its host file{belongs}")
    return errors, warnings


def main() -> int:
    try:
        errors, warnings = validate(tree())
    except yaml.YAMLError as error:
        errors, warnings = [f"{SEGMENTS}, or a file with addresses, is {yaml_problem(error)}"], []
    for warning in warnings:
        print(f"address-plan: WARNING: {warning}")
    for error in errors:
        print(f"address-plan: {error}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
