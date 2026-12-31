#!/usr/bin/env python3
"""Root's public keys (docs/specifications/access-specification.md#roots-own-keys), from metadata/config/private/root-keys.yaml, which
may be missing.

`validate(root)` returns the errors in the list. `python3 scripts/root_keys_config.py` prints them and fails;
`make config-check` runs it. No message quotes a refused value of any field, in case somebody pasted a private key there.
"""

from __future__ import annotations

from pathlib import Path
import re
import sys

import yaml

from ansible_login_keys import NAME, address_problem
from checkout_paths import tree, yaml_problem
from operators_config import inventory, key_problem, where

CONFIG = Path("metadata/config/private/root-keys.yaml")
FIELDS = {"name", "owner", "public_key", "addresses", "hosts"}


# What an armored or a bare private key looks like, in a field that is for words. A public key in it doesn't belong there either.
LONG = re.compile(r"PRIVATE|[A-Za-z0-9+/=]{40,}")


def entry_problems(entry) -> list[tuple[str, str]]:
    """(field, what is wrong with it) for what a host needs: the name, the key and the addresses. No message quotes a value."""
    if not isinstance(entry, dict):
        return [("", "must be a mapping")]
    problems = []
    if not isinstance(entry.get("name"), str) or not NAME.fullmatch(entry["name"]) or LONG.search(entry["name"]):
        problems.append(("name", "must be the short name of the host that has the private half"))
    key = entry.get("public_key")
    if problem := key_problem(key):
        problems.append(("public_key", problem))
    elif LONG.search(" ".join(key.split()[2:])):
        problems.append(("public_key", "the words after the key hold something like another key; if it is a private one, make a new pair"))
    if "owner" in entry and isinstance(entry["owner"], str) and LONG.search(entry["owner"]):
        problems.append(("owner", "holds something like a key; if it is a private one, make a new pair"))
    addresses = entry.get("addresses")
    if not isinstance(addresses, list) or not addresses:
        problems.append(("addresses", "list each address that the key comes from; without one it would be accepted from everywhere"))
    else:
        problems += [(f"addresses[{place}]", problem) for place, address in enumerate(addresses) if (problem := address_problem(address))]
        if len(set(map(str, addresses))) < len(addresses):
            problems.append(("addresses", "an address is listed twice"))
    return problems


def list_problems(entries) -> list[str]:
    """What is wrong with the list by itself. The converge asks this too, since it doesn't run make config-check first."""
    if not isinstance(entries, list):
        return ["root_keys must be a list; write `root_keys: []` for none"]
    errors: list[str] = []
    seen: dict[str, set] = {"name": set(), "public_key": set()}
    for index, entry in enumerate(entries):
        found = entry_problems(entry)
        if isinstance(entry, dict):
            if unknown := len(set(entry) - FIELDS):
                found.append(("", f"{unknown} field(s) too many; use only {', '.join(sorted(FIELDS))}"))
            if not isinstance(entry.get("owner"), str) or not entry["owner"].strip():
                found.append(("owner", "say who works with this key"))
            hosts = entry.get("hosts")
            if not isinstance(hosts, list) or not hosts or not all(isinstance(host, str) for host in hosts):
                found.append(("hosts", "list inventory hosts or groups"))
            for field, said in (("name", "the name is listed twice"), ("public_key", "the key is listed twice")):
                if field not in {place for place, _ in found}:
                    value = entry[field].split()[1] if field == "public_key" else entry[field]
                    if value in seen[field]:
                        found.append((field, said))
                    seen[field].add(value)
        errors += [f"root_keys[{index}]{'.' if field else ''}{field}: {problem}" for field, problem in found]
    return errors


def read(text: str) -> list[dict]:
    """The list from the file's text. ValueError says what is wrong, by the entry's place from 0 and the field, without any value."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as error:
        problem = f"is {yaml_problem(error)}"
        # Not `from error`: its text has the line that can't be read.
        raise ValueError(f"{CONFIG.name} {problem}") from None
    if not isinstance(data, dict) or set(data) != {"root_keys"} or not isinstance(data["root_keys"], list):
        raise ValueError(f"{CONFIG.name}: expected one list, `root_keys` (root_keys: [] for none)")
    if errors := list_problems(data["root_keys"]):
        raise ValueError("; ".join(f"{CONFIG.name} {error}" for error in errors))
    return data["root_keys"]


def validate(root) -> list[str]:
    path = root / CONFIG
    if not path.exists():
        return []
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict) or set(data) != {"root_keys"} or not isinstance(data["root_keys"], list):
        return [f"{CONFIG.name}: expected one list, `root_keys` (root_keys: [] for none)"]
    errors = [f"{CONFIG.name} {error}" for error in list_problems(data["root_keys"])]
    groups = inventory(root)
    known = set(groups) | {host for hosts in groups.values() for host in hosts}
    managed = groups.get("managed_linux", set())
    for index, entry in enumerate(data["root_keys"]):
        hosts = entry.get("hosts") if isinstance(entry, dict) else None
        if not isinstance(hosts, list) or not all(isinstance(host, str) for host in hosts):
            continue
        label = f"{CONFIG.name} root_keys[{index}].hosts"
        errors += [f"{label}[{place}]: is not in the inventory" for place, host in enumerate(hosts) if host not in known]
        reached = where({"hosts": [host for host in hosts if host in known]}, groups)
        if reached - managed:
            errors.append(f"{label}: {', '.join(sorted(reached - managed))} not in managed_linux, so the base never runs there")
    return errors


def main() -> int:
    try:
        errors = validate(tree())
    except yaml.YAMLError as error:
        errors = [f"{CONFIG.name}, or the inventory it is compared with, is {yaml_problem(error)}"]
    for error in errors:
        print(f"root-keys: {error}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
