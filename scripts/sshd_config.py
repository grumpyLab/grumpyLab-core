"""sshd's settings and root's listed keys, from metadata/config/private/sshd.yaml
(docs/specifications/access-specification.md#ssh-settings). `validate(root)` returns the errors; `make config-check` runs it.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from agent_access_config import ROOT_KEYS_FORM, jump_hosts, read_mappings, root_keys
from ansible_login_keys import address_problem
from operators_config import inventory, key_problem

CONFIG = Path("metadata/config/private/sshd.yaml")
ACCESS = Path("metadata/config/private/agent-access.yaml")
YES_NO = (True, False, "yes", "no", None)
OPTIONS = {"PasswordAuthentication": YES_NO, "KbdInteractiveAuthentication": YES_NO,
           "PermitRootLogin": (*YES_NO, "prohibit-password")}
FIELDS = {"name", "public_key", "addresses", "hosts"}


def jump_host_names(root) -> set[str]:
    try:
        return {host.split(".")[0] for host in jump_hosts(read_mappings((root / ACCESS).read_text()))} if (root / ACCESS).exists() else set()
    except ValueError:  # config-check says what is wrong with them
        return set()


def read_alike(text: str, keys: list) -> bool:
    """Whether the sudo grant, which has no PyYAML, reads the same list."""
    try:
        return root_keys(text) == keys
    except ValueError:
        return False


def validate(root) -> list[str]:
    path = root / CONFIG
    if not path.exists():
        return []
    text = path.read_text()
    data = yaml.safe_load(text)
    levels, keys = (data.get("sshd"), data.get("root_keys")) if isinstance(data, dict) else (None, None)
    if not isinstance(levels, dict) or not isinstance(keys, list) or set(data) != {"sshd", "root_keys"} or set(levels) - {"all", "groups", "hosts"}:
        return [f"{CONFIG.name}: expected `sshd` with all, groups and hosts, and the list `root_keys` (root_keys: [] for none)"]
    groups = inventory(root)
    names = {"groups": set(groups), "hosts": {host for hosts in groups.values() for host in hosts}}
    errors = []
    places = [("all", levels.get("all"))]
    for level, known in names.items():
        for name, values in (levels.get(level) or {}).items():
            places.append((f"{level}.{name}", values))
            errors += [] if name in known else [f"{CONFIG.name} sshd.{level}: {name} is not in the inventory"]
    for place, values in places:
        errors += [f"{CONFIG.name} sshd.{place}: {option} with this value isn't one of the settings"
                   for option, value in (values or {}).items() if option not in OPTIONS or value not in OPTIONS[option]]
    for index, entry in enumerate(keys):
        label = f"{CONFIG.name} root_keys[{index}]"  # never a value: it could be a private key in the wrong field
        if not isinstance(entry, dict) or set(entry) != FIELDS or not str(entry["name"]).replace("-", "").isalnum():
            errors.append(f"{label}: needs exactly {', '.join(sorted(FIELDS))}, and a plain name")
            continue
        if entry["name"] not in names["hosts"] | jump_host_names(root):
            errors.append(f"{label}.name: neither a host of the inventory nor a listed jump host; it names the host that holds the private half")
        if problem := key_problem(entry["public_key"]):
            errors.append(f"{label}.public_key: {problem}")
        addresses = entry["addresses"] if isinstance(entry["addresses"], list) else []
        if not 1 <= len(addresses) <= 2 or any(address_problem(address) for address in addresses):
            errors.append(f"{label}.addresses: list one or two hosts' own IPv4 addresses")
        if not isinstance(entry["hosts"], list) or not entry["hosts"] or set(map(str, entry["hosts"])) - names["groups"] - names["hosts"]:
            errors.append(f"{label}.hosts: list hosts or groups of the inventory")
    return errors or ([] if read_alike(text, keys) else [f"{CONFIG.name}: {ROOT_KEYS_FORM}"])
