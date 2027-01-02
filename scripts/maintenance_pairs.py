"""Check the hosts that serve together (docs/specifications/orchestration-specification.md#reboots-and-patch-rounds).

`validate(folder)` returns the errors, none for a configuration without the file: a maintenance run refuses to start then.
`make config-check` runs this, so that a renamed host or a new server doesn't silently leave its pair.
"""

from __future__ import annotations

from pathlib import Path

import yaml

FILE = "metadata/config/private/maintenance.yaml"
INVENTORY = "metadata/inventory/private/hosts.yml"
SERVERS = "hosts/infra/infra-vms.yaml"


def _load(path: Path):
    return yaml.safe_load(path.read_text()) if path.is_file() else None


def _hosts(group) -> set[str]:
    group = group or {}
    return set(group.get("hosts") or {}).union(*(_hosts(child) for child in (group.get("children") or {}).values()))


def validate(folder: Path) -> list[str]:
    settings = _load(folder / FILE)
    if settings is None:
        return []
    pairs = (settings.get("maintenance") or {}).get("pairs") if isinstance(settings, dict) else None
    if not isinstance(pairs, list) or not all(isinstance(pair, list) and len({str(name) for name in pair}) > 1 for pair in pairs):
        return [f"{FILE}: maintenance.pairs must be a list, each entry a list of two or more host names"]
    days = settings["maintenance"].get("pause_days", 3)
    if isinstance(days, bool) or not isinstance(days, (int, float)) or days < 0:
        return [f"{FILE}: maintenance.pause_days must be a number of days, 0 or more"]
    known = _hosts((_load(folder / INVENTORY) or {}).get("all"))
    errors = [f"{FILE}: {name} is not a host of the inventory" for name in sorted({str(name) for pair in pairs for name in pair} - known)]
    serving: dict[str, set[str]] = {}
    for server in (_load(folder / SERVERS) or {}).get("infra_vms") or []:
        for role in server.get("roles") or []:
            serving.setdefault(role.partition("-")[0], set()).add(server["name"])  # dns-primary and dns-secondary serve together
    return errors + [f"{FILE}: {', '.join(sorted(names))} serve {role} together ({SERVERS}), but no pair has them all"
                     for role, names in sorted(serving.items()) if len(names & known) > 1 and not any(names & known <= set(pair) for pair in pairs)]
