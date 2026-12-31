#!/usr/bin/env python3
"""The operators: people with their own login on managed hosts
(docs/specifications/access-specification.md#operators), from metadata/config/private/operators.yaml.

`validate(root)` returns the errors in the list; `without_operator(root)` the managed
hosts where no person can log in, which is a warning. `python3 scripts/operators_config.py`
prints both and fails on errors; `make config-check` runs it.
"""

from __future__ import annotations

import base64
import binascii
from pathlib import Path
import re
import sys

import yaml

from checkout_paths import tree, yaml_problem

CONFIG = Path("metadata/config/private/operators.yaml")
INVENTORY = Path("metadata/inventory/private/hosts.yml")
AGENTS = Path("metadata/config/private/agent-access.yaml")
FIELDS = {"name", "uid", "gid", "shell", "groups", "public_keys", "state", "hosts"}
NAME = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
# Accounts that are never a person's: the system's, and those other roles manage.
RESERVED_NAMES = {"root", "agent", "agent-ro", "agent-rw", "nobody"}
# An operator keeps the ID they already have. 1000 is cloud-init's login; the rest of the
# gaps belong to the distribution, systemd and subordinate IDs.
ID_RANGES = ((1001, 59999), (65536, 99999))
# Each of these is another way to root, without sudo's password.
ROOT_GROUPS = {"root", "docker", "lxd", "incus", "incus-admin", "libvirt", "kvm", "disk", "shadow", "podman"}
# Each type, and of how many fields its public half consists.
KEY_TYPES = {"ssh-ed25519": 2, "sk-ssh-ed25519@openssh.com": 3, "ecdsa-sha2-nistp256": 3, "ecdsa-sha2-nistp384": 3,
             "ecdsa-sha2-nistp521": 3, "sk-ecdsa-sha2-nistp256@openssh.com": 4, "ssh-rsa": 3}


def load(root) -> list:
    path = root / CONFIG
    if not path.exists():
        return []
    return (yaml.safe_load(path.read_text()) or {}).get("operators") or []


def inventory(root) -> dict[str, set[str]]:
    """Each inventory group with its hosts, child groups included."""
    path = root / INVENTORY
    if not path.exists():
        return {}
    children = ((yaml.safe_load(path.read_text()) or {}).get("all") or {}).get("children") or {}

    def hosts(name: str, seen: tuple = ()) -> set[str]:
        group = children.get(name) or {}
        found = set(group.get("hosts") or {})
        for child in group.get("children") or {}:
            if child not in seen:
                found |= hosts(child, (*seen, name))
        return found

    return {name: hosts(name) for name in children}


def other_logins(root) -> set[str]:
    """The logins that belong to Ansible, at any level of the inventory, and to the agents."""
    found = set(RESERVED_NAMES)

    def walk(node) -> None:
        if isinstance(node, dict):
            found.update(str(node[key]) for key in ("ansible_user", "ansible_ssh_user", "remote_user") if node.get(key))
            for value in node.values():
                walk(value)

    folder = (root / INVENTORY).parent
    for path in sorted(folder.rglob("*.y*ml")) if folder.is_dir() else []:
        walk(yaml.safe_load(path.read_text()))
    if (root / AGENTS).exists():
        found |= set((yaml.safe_load((root / AGENTS).read_text()) or {}).get("agent_access_public_keys") or {})
    return found


def key_problem(key) -> str | None:
    """Why this is not one plain public key; never quotes it, in case it is a private one."""
    if not isinstance(key, str) or "PRIVATE" in key or "\n" in key.strip():
        return "is not a public key"
    parts = key.split()
    if len(parts) < 2 or parts[0] not in KEY_TYPES:
        return "must start with its type (no options before it), such as ssh-ed25519"
    try:
        blob = base64.b64decode(parts[1], validate=True)
    except (binascii.Error, ValueError):
        return "is damaged"
    fields = []  # each with its length in front; a key cut short doesn't end where a field does
    while blob:
        length = int.from_bytes(blob[:4], "big")
        if len(blob) < 4 + length:
            return "is damaged"
        fields.append(blob[4:4 + length])
        blob = blob[4 + length:]
    # A form with one more field than the public key has can hold the private half.
    return None if fields and fields[0] == parts[0].encode() and len(fields) == KEY_TYPES[parts[0]] else "is damaged"


def where(operator: dict, groups: dict[str, set[str]]) -> set[str]:
    """The hosts an operator's entry names, directly or by group."""
    return {host for name in operator.get("hosts") or [] for host in groups.get(name, {name})}


def validate(root) -> list[str]:
    path = root / CONFIG
    if not path.exists():
        return []
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict) or set(data) != {"operators"} or not isinstance(data["operators"], list):
        return [f"{CONFIG.name}: expected one list, `operators` (operators: [] for none)"]
    groups, taken = inventory(root), other_logins(root)
    known = set(groups) | {host for hosts in groups.values() for host in hosts}
    managed, agents = groups.get("managed_linux", set()), groups.get("agent_hosts", set())
    errors: list[str] = []
    seen: dict[str, set] = {"name": set(), "uid": set(), "gid": set()}
    for index, entry in enumerate(data["operators"]):
        label = f"{CONFIG.name} operators[{index}]"
        if not isinstance(entry, dict):
            errors.append(f"{label}: must be a mapping")
            continue
        name = entry.get("name")
        if not isinstance(name, str) or not NAME.fullmatch(name):
            errors.append(f"{label}.name: must be a plain login name")
        elif name in taken:
            errors.append(f"{label}.name: {name} is the system's, Ansible's or an agent's login, never a person's")
        else:
            label = f"{CONFIG.name} {name}"
        unknown = sorted(str(field) for field in set(entry) - FIELDS)
        if unknown:  # a password has no place here, whatever it is called
            errors.append(f"{label}: unknown fields {', '.join(unknown)} (use {', '.join(sorted(FIELDS))})")
        state = entry.get("state", "present")
        if state not in ("present", "absent"):
            errors.append(f"{label}.state: must be present or absent")
        for field in ("uid", "gid"):
            value = entry.get(field)
            if type(value) is not int or not any(low <= value <= high for low, high in ID_RANGES):
                errors.append(f"{label}.{field}: must be in " + " or ".join(f"{a}-{b}" for a, b in ID_RANGES))
        for field, used in seen.items():
            if entry.get(field) is not None and entry[field] in used:
                errors.append(f"{label}.{field}: {entry[field]} is used twice")
            used.add(entry.get(field))
        if not re.fullmatch(r"/[A-Za-z0-9/_.-]+", str(entry.get("shell", "/bin/bash"))):
            errors.append(f"{label}.shell: must be a full path")
        wanted = entry.get("groups", [])
        if not isinstance(wanted, list) or not all(isinstance(g, str) and NAME.fullmatch(g) for g in wanted):
            errors.append(f"{label}.groups: must be a list of group names")
        elif ROOT_GROUPS & set(wanted):
            errors.append(f"{label}.groups: {', '.join(sorted(ROOT_GROUPS & set(wanted)))} gives root without a password; use sudo")
        keys = entry.get("public_keys", [])
        if not isinstance(keys, list) or (state == "present" and not keys):
            errors.append(f"{label}.public_keys: list at least one public key; without one nobody can log in")
        else:
            errors += [f"{label}.public_keys[{i}]: {problem}" for i, key in enumerate(keys) if (problem := key_problem(key))]
        hosts = entry.get("hosts")
        if not isinstance(hosts, list) or not hosts or not all(isinstance(host, str) for host in hosts):
            errors.append(f"{label}.hosts: list inventory hosts or groups")
            continue
        errors += [f"{label}.hosts: {host} is not in the inventory" for host in hosts if host not in known]
        reached = where({"hosts": [host for host in hosts if host in known]}, groups)
        if reached - managed:
            errors.append(f"{label}.hosts: {', '.join(sorted(reached - managed))} not in managed_linux, so the base never runs there")
        if state == "present" and reached & agents:
            errors.append(f"{label}.hosts: {', '.join(sorted(reached & agents))}: no person logs in on an agent host")
    return errors


def without_operator(root) -> list[str]:
    """Managed hosts, the agent hosts aside, where no operator has a login."""
    groups = inventory(root)
    covered = {host for entry in load(root) if entry.get("state", "present") == "present" for host in where(entry, groups)}
    return sorted(groups.get("managed_linux", set()) - groups.get("agent_hosts", set()) - covered)


def main() -> int:
    root = tree()
    try:
        errors = validate(root)
    except yaml.YAMLError as error:
        errors = [f"{CONFIG.name}, or a file it is compared with, is {yaml_problem(error)}"]
    for error in errors:
        print(f"operators: {error}", file=sys.stderr)
    if errors:
        return 1
    missing = without_operator(root)
    if missing:
        print(f"operators: WARNING: no person can log in on {', '.join(missing)} ({CONFIG})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
