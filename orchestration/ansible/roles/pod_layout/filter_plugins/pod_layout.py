"""What the hosts need of the services' entries (docs/specifications/technical-specification.md#the-pod-layout)."""

from __future__ import annotations

import posixpath
import re

PARTS = ("config", "secrets", "data", "cache", "export", "tmp")
REASONS = ("cannot-run-from-nas", "runs-without-nas")
NUMBERS = range(70500, 71000)
KEYS = {"name", "host", "uid", "dns_name", "unit", "parts", "local", "cache_max_gb", "tmp_max_gb", "twice_is_harmless", "database", "own_address",
        "runs_as_root", "started_by", "makes_secrets", "host_files"}
# Why a service may have an address of its own: something points to a number, a firewall rule is for it alone, or two need the same port.
ADDRESS_REASONS = ("something-points-to-the-number", "a-firewall-rule-for-it-alone", "the-same-port-as-another")
NAME = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?")
# The three base folders where an installation sets none (podman_pod_folders). Role, programs, checks and validation get them from
# here, and no other file writes them out (tests/test_pod_folders.py).
FOLDERS = {"pods": "/vol/pods", "scratch": "/vol/scratch", "local": "/local/pods"}
# The system's own: no base folder is there. Below /var is what the system and its services keep, Podman's own storage among it.
SYSTEMS = ("/etc", "/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32", "/boot", "/efi", "/dev", "/proc", "/sys", "/run", "/tmp", "/var", "/root", "/home")


def pod_folders(given: dict | None) -> dict:
    """The three base folders of this installation."""
    return {**FOLDERS, **(given or {})}


# How often a host tries again where an installation doesn't say it (podman_pod_try_again_seconds), and what it may say.
TRY_AGAIN, TRY_AGAIN_LIMITS = 600, (60, 3600)


def interval_errors(seconds: object) -> list[str]:
    least, most = TRY_AGAIN_LIMITS
    right = seconds is None or isinstance(seconds, int) and not isinstance(seconds, bool) and least <= seconds <= most
    return [] if right else [f"podman_pod_try_again_seconds is a whole number from {least} to {most}"]


def try_again_times(seconds: int | None) -> dict:
    """The timer's interval and its accuracy: a twentieth, so that a long one needn't wake the host on the second."""
    seconds = seconds or TRY_AGAIN
    return {"every": seconds, "accuracy": min(max(seconds // 20, 5), 30)}


def within(path: str, folder: str) -> bool:
    return f"{path}/".startswith(f"{folder}/")


def folder_errors(given: object) -> list[str]:
    """What makes podman_pod_folders wrong. One setting for all Podman hosts, because a service moves between them."""
    if given is not None and (not isinstance(given, dict) or set(given) - set(FOLDERS)):
        return [f"podman_pod_folders names {', '.join(FOLDERS)}, each with its folder on every Podman host"]
    found, errors = pod_folders(given), []
    for place, path in found.items():
        if not isinstance(path, str) or not re.fullmatch(r"(/[A-Za-z0-9_][\w.-]*){2,}", path, re.ASCII):
            errors.append(f"podman_pod_folders: {place} is a full path of two folders or more, of letters, digits, points, hyphens and underscores")
        elif system := next((folder for folder in SYSTEMS if within(path, folder)), None):
            errors.append(f"podman_pod_folders: {place} is {path}, and {system} is the system's own")
    if not errors:
        errors = [f"podman_pod_folders: {one} is in {other}" for one in found for other in found if one != other and within(found[one], found[other])]
    return errors


def changed_folders(before: dict, now: dict, left: list | None = None) -> list[str]:
    """Why this host can't take the base folders that the configuration names now: it has files in the ones that it remembers.

    A host from before the setting had the default ones. `left` is what still lies in the local one."""
    if not before.get("host"):
        return []
    had = pod_folders(before.get("folders"))
    keeps = sorted(before.get("services") or {}) or [path.rsplit("/", 1)[-1] for path in left or []]
    return [f"this host has {old} for {place}, and podman_pod_folders names {now['folders'][place]} now. Nothing moves the files of {', '.join(keeps)}, "
            f"which would start without them. Set it back to {old}"
            for place, old in had.items() if old != now["folders"][place]
            and (before.get("services") and (place == "local" or place in before.get("shares", [])) or left and place == "local")]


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
          "/root", "/home", "/var/lib", "/var/backups", "/run", "/proc", "/sys", "/dev", "/local", "/vol", "/srv")  # and the base folders


def closed(path: str, folders: dict) -> str:
    """The folder with secrets that this path is in, or holds."""
    path = path.rstrip("/")
    return next((folder for folder in (*CLOSED, *folders.values()) if f"{path}/".startswith(f"{folder}/") or f"{folder}/".startswith(f"{path}/")), "")


def reach_errors(entry: dict, folders: dict) -> list[str]:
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
        errors += [f"host_files: {path} is, or holds, {folder}, where keys or other secrets lie" for path in files or {} if (folder := closed(path, folders))]
    return errors


def pod_layout_errors(services: list, shares: dict, given: dict | None = None, seconds: int | None = None) -> list[str]:
    """What would make the role write something wrong. The whole check of a configuration is make config-check's."""
    errors, names, numbers = folder_errors(given) + interval_errors(seconds), set(), set()
    if errors:
        return errors
    folders = pod_folders(given)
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
        errors += [f"{where}: {error}" for error in (*(root_errors(entry) if root else []), *reach_errors(entry, folders))]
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
            errors.append(f"{where}: {', '.join(far)} belongs on {folders['pods']}, and there is no share for it")
    if "scratch" in shares and "pods" not in shares:
        errors.append(f"the share for {folders['pods']} is missing")
    if set(shares) - {"pods", "scratch"} or any(not {"server", "export"} <= set(share) <= {"server", "export", *(["max_gb"] if place == "scratch" else [])} for place, share in shares.items()):
        errors.append("the shares are pods and scratch, each with server and export, and scratch with its size, max_gb")
    return errors


def has_a_note(entry: dict, shares: dict) -> bool:
    """Root has no rights on the share, and without a share there is no place for one: then the entry's host alone decides."""
    return "pods" in shares and "runs_as_root" not in entry


def pod_layout_settings(services: list, shares: dict, host: str, moves: dict | None = None, given: dict | None = None) -> dict:
    """The file that the programs on the host read: its own services only."""
    here = {entry["name"] for entry in services if entry["host"] == host}
    return {"host": host, "folders": pod_folders(given), "shares": sorted(shares), "moves": {name: move for name, move in (moves or {}).items() if name in here}, "services": {entry["name"]: {
        "name": entry.get("dns_name", ""), "unit": entry.get("unit", entry["name"]), "uid": entry.get("uid", 0),
        "note": has_a_note(entry, shares), "timer": entry.get("started_by") == "timer",
        # Without the share there is no export/, and so no copy of its database: `status` says it.
        "parts": {part: place_of(part, entry) for part in entry["parts"] if part != "export" or "pods" in shares},
        "no_copy": "database" in entry and "pods" not in shares,
        "reasons": {part: why["reason"] for part, why in (entry.get("local") or {}).items()},
        "twice_is_harmless": bool(entry.get("twice_is_harmless", False)),
    } for entry in services if entry["host"] == host}}


def move_errors(moves: dict) -> list[str]:
    """What is wrong with what the services' moves say about a place. The core's own, so an installation sees none; make config-check asks all the same."""
    errors = []
    for service, move in sorted(moves.items()):
        for pair in move["files"]:
            where, part = f"the move of {service}, {pair['to']}", pair["to"].split("/")[0]
            if unknown := sorted(set(pair) - {"from", "to", "settings", "modes", "used_up", "fetched"}):
                errors.append(f"{where}: unknown {', '.join(unknown)}")
            if posixpath.normpath(pair["to"]) != pair["to"] or pair["to"].startswith(("/", "..")):
                errors.append(f"{where}: it is a plain path in the service's folder, without .. in it")
            if pair.get("fetched") and part != "config":
                errors.append(f"{where}: it can't be fetched, because nobody can fetch a secret or a service's data again: the old files would be deleted without a look at what is missing")
            if pair.get("used_up") and part != "data":
                errors.append(f"{where}: only data can be used up, as a mail queue")
    return errors


def moved_parts(before: dict, now: dict) -> list[dict]:
    """The parts that get another place than this host's last converge gave them. export/ is only a copy, and tmp/ may be lost."""
    return [{"service": name, "part": part, "to": f"{now['folders'][entry['parts'][part]]}/{name}/{part}"}
            for name, entry in sorted(now["services"].items()) for part, place in sorted((before.get("services") or {}).get(name, {}).get("parts", {}).items())
            if part not in ("export", "tmp") and entry["parts"].get(part, place) != place]


def new_on_share(before: dict, now: dict, place: str) -> list[str]:
    """The services that use this share now and didn't at this host's last converge, each as SERVICE:NUMBER."""
    def uses(entry: dict) -> bool:
        return place in entry.get("parts", {}).values() or place == "pods" and entry.get("note", False)
    same = place in (before.get("shares") or []) and (before.get("folders") or FOLDERS).get(place) == now["folders"][place]
    had = {name for name, entry in (before.get("services") or {}).items() if uses(entry)} if same else set()
    return [f"{name}:{entry['uid']}" for name, entry in sorted(now["services"].items()) if uses(entry) and name not in had]


def gone(before: dict, now: dict) -> list[str]:
    """The units of the services that this host had and has no more."""
    return sorted(entry["unit"] for name, entry in (before.get("services") or {}).items() if name not in now["services"])


def mount_unit(path: str) -> str:
    """The name that systemd wants for a mount unit: a hyphen inside a name is written as \\x2d."""
    return "-".join(part.replace("-", "\\x2d") for part in path.strip("/").split("/")) + ".mount"


class FilterModule:
    def filters(self):
        return {"pod_layout_errors": pod_layout_errors, "pod_layout_settings": pod_layout_settings, "pod_layout_mount_unit": mount_unit, "pod_layout_gone": gone,
                "pod_layout_changed_folders": changed_folders, "pod_layout_moved_parts": moved_parts, "pod_layout_new_on_share": new_on_share, "pod_layout_try_again_times": try_again_times}
