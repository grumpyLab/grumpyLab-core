"""What the hosts need of the services' entries (docs/technical-specification.md#the-pod-layout)."""

from __future__ import annotations

import re

PARTS = ("config", "secrets", "data", "cache", "export", "tmp")
REASONS = ("cannot-run-from-nas", "runs-without-nas")
NUMBERS = range(70500, 71000)
KEYS = {"name", "host", "uid", "dns_name", "unit", "parts", "local", "cache_max_gb", "tmp_max_gb", "twice_is_harmless", "database", "own_address"}
# Why a service may have an address of its own: something points to a number, a firewall rule is for it alone, or two need the same port.
ADDRESS_REASONS = ("something-points-to-the-number", "a-firewall-rule-for-it-alone", "the-same-port-as-another")
NAME = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?")


def place_of(part: str, entry: dict) -> str:
    """Which of the three folders a part is in: its name says it, unless the entry has a reason for a local one."""
    if part == "cache":
        return "scratch"
    return "local" if part in ("secrets", "tmp") or part in (entry.get("local") or {}) else "pods"


def database_errors(database: object, parts: list) -> list[str]:
    """A database that has to be kept has a copy in export/, made by its own tool, wherever it lies."""
    if database is None:
        return []
    if not isinstance(database, dict) or set(database) != {"part", "copied_with"} or database["part"] not in parts or not database["copied_with"]:
        return ["database names the part it is in, and copied_with, its own tool that makes the copy"]
    return [] if "export" in parts else ["it has a database, and no export/ for its copy"]


def address_errors(own: object) -> list[str]:
    if own is None:
        return []
    if not isinstance(own, dict) or set(own) != {"address", "reason"} or own["reason"] not in ADDRESS_REASONS:
        return [f"own_address is an address and its reason: {', '.join(ADDRESS_REASONS)}"]
    return []


def pod_layout_errors(services: list, shares: dict) -> list[str]:
    """What would make the role write something wrong. The whole check of a configuration is make config-check's."""
    errors, names, numbers = [], set(), set()
    for entry in services:
        name = str(entry.get("name"))
        where = f"service {name}"
        if not NAME.fullmatch(name) or name in names:
            errors.append(f"{where}: its name is one label of small letters, digits and hyphens, and is there once")
        names.add(name)
        if unknown := sorted(set(entry) - KEYS):
            errors.append(f"{where}: unknown {', '.join(unknown)}")
        if missing := sorted({"host", "uid", "dns_name", "parts"} - set(entry)):
            errors.append(f"{where}: {', '.join(missing)} is missing")
            continue
        if entry["uid"] not in NUMBERS or entry["uid"] in numbers:
            errors.append(f"{where}: uid is a number from {NUMBERS[0]} to {NUMBERS[-1]} that no other service has")
        numbers.add(entry["uid"])
        parts, local = entry["parts"], entry.get("local") or {}
        if not isinstance(parts, list) or not parts or set(parts) - set(PARTS) or len(set(parts)) != len(parts):
            errors.append(f"{where}: parts is a list of {', '.join(PARTS)}")
            continue
        for part, why in local.items():
            if part not in parts or part in ("cache", "secrets", "tmp", "export") or not isinstance(why, dict) or why.get("reason") not in REASONS:
                errors.append(f"{where}: local names a part and its reason, {' or '.join(REASONS)}; cache, secrets, tmp and export have their place")
            elif why["reason"] == REASONS[0] and not why.get("proof"):
                errors.append(f"{where}: {part} can't run from network storage: the proof is missing")
        for part in ("cache", "tmp"):
            limit = entry.get(f"{part}_max_gb")
            if (part in parts) != (isinstance(limit, int) and not isinstance(limit, bool) and limit > 0):
                errors.append(f"{where}: {part}_max_gb is its limit in whole GB, there exactly when it has a {part}/")
        errors += [f"{where}: {error}" for error in (*database_errors(entry.get("database"), parts), *address_errors(entry.get("own_address")))]
        if "cache" in parts and "scratch" not in shares:
            errors.append(f"{where}: it has a cache/, and there is no share for it")
    if services and "pods" not in shares:
        errors.append("the share for /vol/pods is missing; every service has its note there")
    if set(shares) - {"pods", "scratch"} or any(set(share) != {"server", "export"} for share in shares.values()):
        errors.append("the shares are pods and scratch, each with server and export")
    return errors


def pod_layout_settings(services: list, shares: dict, host: str) -> dict:
    """The file that the program on the host reads: its own services only."""
    return {"host": host, "shares": sorted(shares), "services": {entry["name"]: {
        "name": entry["dns_name"], "unit": entry.get("unit", entry["name"]), "uid": entry["uid"],
        "parts": {part: place_of(part, entry) for part in entry["parts"]},
        "reasons": {part: why["reason"] for part, why in (entry.get("local") or {}).items()},
        "twice_is_harmless": bool(entry.get("twice_is_harmless", False)),
    } for entry in services if entry["host"] == host}}


def mount_unit(path: str) -> str:
    """The name that systemd wants for a mount unit: a hyphen inside a name is written as \\x2d."""
    return "-".join(part.replace("-", "\\x2d") for part in path.strip("/").split("/")) + ".mount"


class FilterModule:
    def filters(self):
        return {"pod_layout_errors": pod_layout_errors, "pod_layout_settings": pod_layout_settings, "pod_layout_mount_unit": mount_unit}
