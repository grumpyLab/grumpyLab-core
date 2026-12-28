"""What the hosts need of the services' entries (docs/technical-specification.md#the-pod-layout)."""

from __future__ import annotations

import re

PARTS = ("config", "secrets", "data", "cache", "export", "tmp")
REASONS = ("cannot-run-from-nas", "runs-without-nas")
NUMBERS = range(70500, 71000)
KEYS = {"name", "host", "uid", "dns_name", "unit", "parts", "local", "cache_max_gb", "tmp_max_gb", "twice_is_harmless", "database", "own_address",
        "runs_as_root", "started_by", "makes_secrets", "host_files"}
# Why a service may have an address of its own: something points to a number, a firewall rule is for it alone, or two need the same port.
ADDRESS_REASONS = ("something-points-to-the-number", "a-firewall-rule-for-it-alone", "the-same-port-as-another")
NAME = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?")


def place_of(part: str, entry: dict) -> str:
    """Which of the three folders a part is in: its name says it, unless the entry has a reason for a local one."""
    if part == "cache":
        return "scratch"
    return "local" if entry.get("runs_as_root") or part in ("secrets", "tmp") or part in (entry.get("local") or {}) else "pods"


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


def root_errors(entry: dict) -> list[str]:
    """A container that runs as root: only local parts, for that reason, and nothing that belongs to an account."""
    errors = [f"{key} is not for a container that runs as root" for key in ("uid", "local", "cache_max_gb", "tmp_max_gb") if key in entry]
    if not isinstance(entry["runs_as_root"], str) or not entry["runs_as_root"].strip():
        errors.append("runs_as_root is the reason, in words")
    if set(entry.get("parts") or []) & {"cache", "tmp", "export"}:
        errors.append("a container that runs as root has config, secrets and data only, all local")
    return errors


# Where private keys or other secrets lie on a host. No container reads such a folder, nor one above it, nor what is in it.
CLOSED = ("/etc/letsencrypt", "/etc/ssl/private", "/etc/pki/tls/private", "/etc/pki/CA/private", "/etc/ssh", "/etc/shadow", "/etc/gshadow", "/etc/sudoers", "/etc/ldap", "/etc/sssd",
          "/etc/pve", "/etc/bind", "/etc/named", "/etc/wireguard", "/etc/ipsec.d", "/etc/krb5.keytab", "/etc/grumpylab", "/etc/cert_get_put", "/etc/containers", "/etc/lab-watcher-tls",
          "/root", "/home", "/var/lib", "/var/backups", "/run", "/proc", "/sys", "/dev", "/local", "/vol", "/srv")


def closed(path: str) -> str:
    """The folder with secrets that this path is in, or holds."""
    path = path.rstrip("/")
    return next((folder for folder in CLOSED if f"{path}/".startswith(f"{folder}/") or f"{folder}/".startswith(f"{path}/")), "")


def reach_errors(entry: dict) -> list[str]:
    """What a container may do beyond its parts, each with the reason in words."""
    errors, files = [], entry.get("host_files")
    if "started_by" in entry and entry["started_by"] != "timer":
        errors.append("started_by is timer, or not there")
    if "makes_secrets" in entry and ("secrets" not in entry["parts"] or not isinstance(entry["makes_secrets"], str) or not entry["makes_secrets"].strip()):
        errors.append("makes_secrets is the reason why it writes in secrets/store/, and it needs secrets/")
    if files is not None and (not isinstance(files, dict) or not all(
            isinstance(path, str) and re.fullmatch(r"(/[\w.-]+)+", path) and "/.." not in path and isinstance(why, str) and why.strip() for path, why in files.items())):
        errors.append("host_files names each folder of the host that the container reads, with the reason")
    else:
        errors += [f"host_files: {path} is, or holds, {folder}, where keys or other secrets lie" for path in files or {} if (folder := closed(path))]
    return errors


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
        root = "runs_as_root" in entry
        if missing := sorted(({"host", "parts"} if root else {"host", "uid", "dns_name", "parts"}) - set(entry)):
            errors.append(f"{where}: {', '.join(missing)} is missing")
            continue
        if not root:
            if entry["uid"] not in NUMBERS or entry["uid"] in numbers:
                errors.append(f"{where}: uid is a number from {NUMBERS[0]} to {NUMBERS[-1]} that no other service has")
            numbers.add(entry["uid"])
        parts, local = entry["parts"], entry.get("local") or {}
        if not isinstance(parts, list) or not parts or set(parts) - set(PARTS) or len(set(parts)) != len(parts):
            errors.append(f"{where}: parts is a list of {', '.join(PARTS)}")
            continue
        errors += [f"{where}: {error}" for error in (*(root_errors(entry) if root else []), *reach_errors(entry))]
        for part, why in ({} if root else local).items():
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
        if "pods" not in shares and (far := [part for part in parts if part != "export" and place_of(part, entry) == "pods"]):
            errors.append(f"{where}: {', '.join(far)} belongs on /vol/pods, and there is no share for it")
    if "scratch" in shares and "pods" not in shares:
        errors.append("the share for /vol/pods is missing")
    if set(shares) - {"pods", "scratch"} or any(set(share) != {"server", "export"} for share in shares.values()):
        errors.append("the shares are pods and scratch, each with server and export")
    return errors


def has_a_note(entry: dict, shares: dict) -> bool:
    """Root has no rights on the share, and without a share there is no place for one: then the entry's host alone decides."""
    return "pods" in shares and "runs_as_root" not in entry


def pod_layout_settings(services: list, shares: dict, host: str, moves: dict | None = None) -> dict:
    """The file that the programs on the host read: its own services only."""
    here = {entry["name"] for entry in services if entry["host"] == host}
    return {"host": host, "shares": sorted(shares), "moves": {name: move for name, move in (moves or {}).items() if name in here}, "services": {entry["name"]: {
        "name": entry.get("dns_name", ""), "unit": entry.get("unit", entry["name"]), "uid": entry.get("uid", 0),
        "note": has_a_note(entry, shares), "timer": entry.get("started_by") == "timer",
        # Without the share there is no export/, and so no copy of its database: `status` says it.
        "parts": {part: place_of(part, entry) for part in entry["parts"] if part != "export" or "pods" in shares},
        "no_copy": "database" in entry and "pods" not in shares,
        "reasons": {part: why["reason"] for part, why in (entry.get("local") or {}).items()},
        "twice_is_harmless": bool(entry.get("twice_is_harmless", False)),
    } for entry in services if entry["host"] == host}}


def gone(before: dict, now: dict) -> list[str]:
    """The units of the services that this host had and has no more."""
    return sorted(entry["unit"] for name, entry in (before.get("services") or {}).items() if name not in now["services"])


def mount_unit(path: str) -> str:
    """The name that systemd wants for a mount unit: a hyphen inside a name is written as \\x2d."""
    return "-".join(part.replace("-", "\\x2d") for part in path.strip("/").split("/")) + ".mount"


class FilterModule:
    def filters(self):
        return {"pod_layout_errors": pod_layout_errors, "pod_layout_settings": pod_layout_settings, "pod_layout_mount_unit": mount_unit, "pod_layout_gone": gone}
