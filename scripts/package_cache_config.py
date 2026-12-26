"""Check the package cache's settings offline: metadata/config/private/package-cache.yaml, against the distributions that the
installation has and the ports in podman/services.yaml.

`validate(folder)` returns the errors, none for a configuration without the file. The rules are in
playbooks/filter_plugins/package_cache.py, which the converge uses too. `make config-check` runs this.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import yaml

CORE = Path(__file__).resolve().parents[1]
CONFIG = "metadata/config/private/package-cache.yaml"
SERVICES = "metadata/config/private/podman/services.yaml"
INVENTORY = "metadata/inventory/private/hosts.yml"
CATALOG = CORE / "metadata/virtual-machines/images/cloud-images.yaml"

_spec = importlib.util.spec_from_file_location("package_cache", CORE / "orchestration/ansible/playbooks/filter_plugins/package_cache.py")
rules = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rules)


def _load(path: Path) -> dict:
    data = yaml.safe_load(path.read_text()) if path.is_file() else {}
    return data if isinstance(data, dict) else {}


def group_has_hosts(inventory: dict, wanted: str) -> bool:
    def walk(name: str, body, inside: bool) -> bool:
        body, inside = body or {}, inside or name == wanted
        return bool(inside and body.get("hosts")) or any(walk(child, below, inside) for child, below in (body.get("children") or {}).items())
    return walk("all", inventory.get("all"), False)


def maintained(folder: Path) -> list[str]:
    """The image catalog's distributions, and Proxmox VE where the inventory has its nodes."""
    return sorted(_load(CATALOG).get("distributions") or {}) + (["proxmox"] if group_has_hosts(_load(folder / INVENTORY), "proxmox") else [])


def validate(folder: Path) -> list[str]:
    if not (folder / CONFIG).is_file():
        return []
    published = _load(folder / SERVICES).get("podman_container_ports") or []
    return [f"package-cache.yaml: {error}" for error in rules.package_cache_errors(_load(folder / CONFIG).get("package_cache"), maintained(folder), published)]
