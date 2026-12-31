#!/usr/bin/env python3
"""Extra keys for Ansible's login (docs/specifications/access-specification.md#ansibles-login-and-rundeck), from
metadata/config/private/ansible-login-keys.yaml, which may be missing.

`validate(root)` returns the errors in the list. `python3 scripts/ansible_login_keys.py` prints
them and fails; `make config-check` runs it. No message quotes a key, in case it is a private one.
"""

from __future__ import annotations

import ipaddress
from pathlib import Path
import re
import sys

import yaml

from checkout_paths import tree, yaml_problem
from operators_config import inventory, key_problem

CONFIG = Path("metadata/config/private/ansible-login-keys.yaml")
FIELDS = {"name", "public_key", "address"}
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")


def address_problem(value) -> str | None:
    """Why this is not one host's address. sshd's from= would also take names, patterns and networks."""
    try:
        address = ipaddress.IPv4Address(value if isinstance(value, str) else "")
    except ValueError:
        return "must be exactly one IPv4 address: no list, network, name or pattern"
    if address.is_unspecified or address.is_loopback or address.is_multicast or address.is_link_local or address == ipaddress.IPv4Address("255.255.255.255"):
        return "must be a host's own address in the network"
    return None


def validate(root, data=None) -> list[str]:
    """The errors in the list, or in `data`, a changed one that isn't written yet."""
    path = root / CONFIG
    if data is None:
        if not path.exists():
            return []
        data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict) or set(data) - {"ansible_login_keys", "ansible_login_keys_not_on"} or not isinstance(data.get("ansible_login_keys"), list):
        return [f"{CONFIG.name}: expected one list, `ansible_login_keys` (ansible_login_keys: [] for none), and, if needed, `ansible_login_keys_not_on`"]
    errors: list[str] = []
    # A name that isn't a group would leave nobody out, and nothing would say so.
    left_out, groups = data.get("ansible_login_keys_not_on", []), inventory(root)
    if not isinstance(left_out, list) or not all(isinstance(name, str) for name in left_out):
        errors.append(f"{CONFIG.name} ansible_login_keys_not_on: must be a list of inventory groups")
    else:
        errors += [f"{CONFIG.name} ansible_login_keys_not_on: {name} is no group of the inventory" for name in left_out if name not in groups]
    names: set[str] = set()
    keys: set[str] = set()
    for index, entry in enumerate(data["ansible_login_keys"]):
        label = f"{CONFIG.name} ansible_login_keys[{index}]"
        if not isinstance(entry, dict):
            errors.append(f"{label}: must be a mapping")
            continue
        name = entry.get("name")
        if not isinstance(name, str) or not NAME.fullmatch(name):
            errors.append(f"{label}.name: must be a plain name, such as the host that has the key")
        elif name in names:
            errors.append(f"{label}.name: {name} is listed twice")
        else:
            names.add(name)
            label = f"{CONFIG.name} {name}"
        # An option has no place here: from= comes from the address, and the login needs no other.
        unknown = len(set(entry) - FIELDS)
        if unknown:
            errors.append(f"{label}: {unknown} field(s) too many; use only {', '.join(sorted(FIELDS))}")
        key = entry.get("public_key")
        problem = key_problem(key)
        if problem:
            errors.append(f"{label}.public_key: {problem}")
        elif key.split()[1] in keys:
            errors.append(f"{label}.public_key: the key is listed twice; each place has its own")
        else:
            keys.add(key.split()[1])
        problem = address_problem(entry.get("address"))
        if problem:
            errors.append(f"{label}.address: {problem}")
    return errors


def main() -> int:
    try:
        errors = validate(tree())
    except yaml.YAMLError as error:
        errors = [f"{CONFIG.name} is {yaml_problem(error)}"]
    for error in errors:
        print(f"ansible-login-keys: {error}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
