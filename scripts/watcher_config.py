"""Check the lab watcher's settings offline: metadata/config/private/watcher.yaml, against the inventory and the servers.

`validate(root)` returns the errors, none for a configuration without the file; `checks(root)` every check that
the watcher would make. The rules are in playbooks/filter_plugins/lab_watcher.py, which the converge uses too.
`make config-validate` runs this.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import yaml

from secrets_manager_catalog import catalog_keys

CATALOG = Path("metadata/config/shared/secrets-manager-catalog.yaml")
CONFIG = Path("metadata/config/private/watcher.yaml")
INVENTORY = Path("metadata/inventory/private/hosts.yml")
VMS = Path("hosts/infra/infra-vms.yaml")
DNS = Path("metadata/config/private/dns-server.yaml")

_spec = importlib.util.spec_from_file_location(
    "lab_watcher", Path(__file__).resolve().parents[1] / "orchestration/ansible/playbooks/filter_plugins/lab_watcher.py")
rules = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rules)


def _load(path) -> dict:
    return (yaml.safe_load(path.read_text()) or {}) if path.exists() else {}


def inventory(root) -> dict[str, dict[str, str]]:
    """group -> host -> address, child groups included, as Ansible sees them."""
    groups: dict[str, set] = {}
    children: dict[str, set] = {}
    addresses: dict[str, str] = {}

    def walk(name: str, group) -> None:
        group = group or {}
        mine = groups.setdefault(name, set())
        for host, values in (group.get("hosts") or {}).items():
            mine.add(host)
            if (values or {}).get("ansible_host"):
                addresses[host] = str(values["ansible_host"])
        for child, content in (group.get("children") or {}).items():
            children.setdefault(name, set()).add(child)
            walk(child, content)

    def members(name: str, seen: frozenset = frozenset()) -> set:
        below = (members(child, seen | {name}) for child in children.get(name, ()) if child not in seen)
        return groups.get(name, set()).union(*below)

    walk("all", _load(root / INVENTORY).get("all"))
    return {name: {host: addresses.get(host, "") for host in sorted(members(name))} for name in groups if name != "all"}


def _inputs(root) -> tuple:
    return (_load(root / CONFIG).get("watcher"), inventory(root), _load(root / VMS).get("infra_vms") or [],
            _load(root / DNS).get("outside_secondaries") or [])


def checks(root) -> list[dict]:
    return rules.watcher_checks(*_inputs(root))


def validate(root) -> list[str]:
    if not (root / CONFIG).exists():
        return []
    watcher, groups, vms, outside = _inputs(root)
    errors = rules.watcher_errors(watcher, groups, vms, outside)
    # make watcher-converge fetches the secret of this name, so it must be one that the catalog has.
    secret = (watcher.get("email") or {}).get("password_env") if not errors else None
    if secret and secret not in catalog_keys(root / CATALOG):
        errors.append(f"email.password_env: {secret} is not in the secrets catalog")
    if len(groups.get("lab_watcher") or {}) != 1:
        errors.append("the inventory needs a group lab_watcher with exactly one host")
    return [f"watcher.yaml: {error}" for error in errors]
