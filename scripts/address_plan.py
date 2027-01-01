#!/usr/bin/env python3
"""An installation's address plan (docs/specifications/data-specification.md#address-plan): what the last octet of an address says.

`address_plan` in metadata/networks/segments.yaml is optional. `validate(root)` returns (errors, warnings):
a plan that contradicts itself and a fixed address that DHCP also hands out are errors; an address in no range,
or a machine outside the range of its kind, is a warning. With or without a plan, one fixed address on two machines
is an error, and a machine's own name that points to an address which it doesn't have is a warning. `make config-check` runs `python3 scripts/address_plan.py`.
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
# Where a host file keeps a machine's own addresses, at any depth. Addresses under other keys are somebody else's: a client of
# an export, a gateway, a name server.
ADDRESS_FIELDS = ("address", "addresses", "ansible_endpoint", "storage_address", "service_addresses")


def _load(path: Path) -> dict:
    return (yaml.safe_load(path.read_text()) or {}) if path.exists() else {}


def _addresses(value) -> list[ipaddress.IPv4Address]:
    """The hosts' addresses in a value, also in a list or a mapping; 192.0.2.11/24 is one, the network 192.0.2.0/24 isn't."""
    if isinstance(value, (list, dict)):
        return [address for item in (value.values() if isinstance(value, dict) else value) if isinstance(item, (str, list)) for address in _addresses(item)]
    try:
        interface = ipaddress.IPv4Interface(str(value))
    except ValueError:
        return []
    return [] if interface.network.prefixlen < 31 and interface.ip == interface.network.network_address else [interface.ip]


def fixed_addresses(root) -> tuple[dict[ipaddress.IPv4Address, dict], list[str], list[str]]:
    """address -> {"names": who has it, "files": the host files that say its kind, "machines": machine -> its files}, what can't be read,
    and the machines' own names that point elsewhere.

    A name in a zone alone is no machine: many names may point to one. An entry in a host file or the inventory is one."""
    found: dict = {}
    errors: list[str] = []
    records: list[tuple] = []  # (the zone's file, the name in it, its address)
    own: dict[str, set] = {}  # a machine's name, as it is written -> all addresses at or below that name

    def add(value, name, file, machine=False, kind=False) -> None:
        for address in _addresses(value):
            entry = found.setdefault(address, {"names": set(), "files": set(), "machines": {}})
            entry["names"].add(str(name))
            if machine:
                entry["machines"].setdefault(str(name).lower(), set()).add(file)
            if kind:
                entry["files"].add(file)

    base = (root / SEGMENTS).parents[2]  # the configuration's folder: `root` may be a checkout_paths.Tree of two
    for path in sorted(base.glob(ZONES)):
        zone = _load(path)
        if not isinstance(zone, dict):
            errors.append(f"{path.relative_to(base).as_posix()}: a zone is a mapping of names to records, not a {type(zone).__name__}")
            continue
        for name, entry in zone.items():
            for record in entry if isinstance(entry, list) else [entry]:
                if isinstance(record, dict) and record.get("type") == "A":
                    value = record.get("values") or record.get("value")
                    add(value, name, path.name)
                    records += [(path, str(name).lower(), address) for address in _addresses(value)]

    def inventory(node) -> None:
        for key, value in node.items() if isinstance(node, dict) else ():
            if isinstance(value, dict) and "ansible_host" in value:
                add(value["ansible_host"], key, INVENTORY.as_posix(), machine=True)
                own.setdefault(str(key).lower(), set()).update(_addresses(value["ansible_host"]))
            inventory(value)

    inventory(_load(root / INVENTORY))

    def machines(node, file, owner, names=()) -> None:
        """`owner` is the nearest `name` around an address, or without one the key that it stands under. An address that doesn't stand
        at the name itself, such as one that a firewall pair answers for another machine, doesn't say what kind of machine it is."""
        if isinstance(node, dict):
            named = isinstance(node.get("name"), str)
            owner, names = (node["name"], (*names, node["name"].lower())) if named else (owner, names)
            for key, value in node.items():
                if key in ADDRESS_FIELDS:
                    add(value, owner or file, file, machine=True, kind=named)
                    for name in names:
                        own.setdefault(name, set()).update(_addresses(value))
                machines(value, file, owner or str(key), names)
        for item in node if isinstance(node, list) else ():
            machines(item, file, owner, names)

    for path in sorted(base.glob(HOSTS)):
        machines(_load(path), path.relative_to(base).as_posix(), None)
    elsewhere = []
    for path, name, address in records:
        has = own.get(name, set()) | own.get(f"{name}.{path.stem}".lower(), set())
        if has and address not in has:
            others = ", ".join(sorted(found[address]["machines"]))
            elsewhere.append(f"{path.relative_to(base).as_posix()}: {name} points to {address}{f' ({others})' if others else ''}, "
                             f"and the machine {name} has {', '.join(map(str, sorted(has)))}")
    return found, errors, elsewhere


def _distinct(machines: dict[str, set]) -> dict[str, set]:
    """Who shares an address: a name without a domain is the machine with that name and a domain, if there is one."""
    whole = {name.split(".")[0] for name in machines if "." in name}
    found = {name: set(files) for name, files in machines.items() if name not in whole}
    for short in whole & set(machines):
        for name in found:
            if name.startswith(f"{short}."):
                found[name] |= machines[short]
    return found


def _shared(data: dict, fixed: dict) -> tuple[list[str], list[str]]:
    """One address on two machines is an outage as soon as both run, unless `shared_addresses` says why it is right."""
    where, shared = f"{SEGMENTS} shared_addresses", data.get("shared_addresses") or {}
    if not isinstance(shared, dict) or not all(isinstance(why, str) and why.strip() for why in shared.values()):
        return [f"{where}: give each address with its reason"], []
    errors, warnings, allowed = [], [], {}
    for text in shared:
        try:
            allowed[ipaddress.IPv4Address(str(text))] = text
        except ValueError:
            errors.append(f"{where}: {text!r} is no IPv4 address")
    several = {address: machines for address, entry in fixed.items() if len(machines := _distinct(entry["machines"])) > 1}
    for address, machines in sorted(several.items()):
        if address not in allowed:
            who = "; ".join(f"{name} ({', '.join(sorted(files))})" for name, files in sorted(machines.items()))
            errors.append(f"{address} is the fixed address of {len(machines)} machines: {who}. Correct one, or give the reason in {where}")
    warnings += [f"{where}: {address} is on no two machines, so its line can go" for address in sorted(set(allowed) - set(several))]
    return errors, warnings


def _plan_errors(plan, networks: dict) -> list[str]:
    where = f"{SEGMENTS} address_plan"
    if not isinstance(plan, dict) or set(plan) - {"segments", "ranges", "outside"} or not isinstance(plan.get("ranges"), list):
        return [f"{where}: expected `segments`, `ranges` (a list) and, if needed, `outside`"]
    errors = []
    covered = plan.get("segments")
    if not isinstance(covered, list) or not covered or set(map(str, covered)) - set(networks):
        return [f"{where}.segments: list segments of network_segments"]
    for name in covered:
        cidr = networks[name].get("cidr") if isinstance(networks[name], dict) else None
        try:
            ipaddress.IPv4Network(str(cidr))
        except ValueError:
            errors.append(f"{SEGMENTS} network_segments.{name}: " + (f"cidr {cidr!r} is no IPv4 network" if cidr else "it has no cidr, which the plan needs"))
            continue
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
    if not isinstance(data, dict):
        return [f"{SEGMENTS}: expected a mapping, not a {type(data).__name__}"], []
    fixed, unread, elsewhere = fixed_addresses(root)
    errors, warnings = _shared(data, fixed)
    errors, warnings = unread + errors, elsewhere + warnings
    plan = data.get("address_plan")
    if plan is None:
        return errors, warnings
    networks = data.get("network_segments") or {}
    wrong = _plan_errors(plan, networks)
    if wrong:
        return errors + wrong, []
    segments = {name: ipaddress.IPv4Network(networks[name]["cidr"]) for name in plan["segments"]}
    outside = plan.get("outside", {})
    gone = sorted(set(outside) - {name for entry in fixed.values() for name in entry["names"]})
    warnings += [f"{SEGMENTS} address_plan.outside: {name} has no fixed address any more, so its line can go" for name in gone]
    for address, entry in sorted(fixed.items()):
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
