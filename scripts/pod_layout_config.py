#!/usr/bin/env python3
"""Check offline what a configuration says about its containers' files (docs/specifications/technical-specification.md#the-pod-layout).

The entries in metadata/config/private/podman/services.yaml, against the rules that the role pod_layout has, the inventory and
the zones; and every setting that names the place of a container's file itself. `validate(root)` returns the errors, and
notes on what still lies in a place from before the layout. `make config-check` runs this.
"""

from __future__ import annotations

import importlib.util
import ipaddress
from pathlib import Path
import posixpath
import re
import sys

import yaml

from checkout_paths import tree, yaml_problem
import dns_server_config
from operators_config import inventory

CORE = Path(__file__).resolve().parents[1]
SERVICES = "metadata/config/private/podman/services.yaml"
DEFAULTS = "metadata/config/shared/defaults/podman.yaml"
FOLDERS, INTERVAL, HOME_FOLDERS = "podman_pod_folders", "podman_pod_try_again_seconds", "podman_home_folders"
CERTIFICATES = "metadata/config/private/certificates.yaml"
PACKAGE_CACHE = "metadata/config/private/package-cache.yaml"
DNS = "metadata/config/private/dns-server.yaml"
MOUNTS = "metadata/config/shared/defaults/legacy-baseline.yaml"
# Settings that say where a container's files lie, and the ticket after which the layout alone says it. A line goes with its
# ticket, and then the setting is refused: move it to SETTLED.
OLD_SETTINGS = ()
SETTLED = ((CERTIFICATES, ("cert_get_put_state_dir",)), (CERTIFICATES, ("cert_get_put_timer_dir",)),
           *((name, (key,)) for name in (DEFAULTS, SERVICES)
             for key in ("podman_runtime_env_dir", "podman_runtime_secret_dir", "podman_bitwarden_secrets_dir", "podman_bitwarden_secret_dir")))
# A plugin whose file the core doesn't write: its place is still the job's own folder.
JOB = "cert-get-put"
# The core's services with an account of their own: their inventory group, their parts, which of them are local, and whether there is a database.
OWN_SERVICES = {"lab-watcher": ("lab_watcher", {"config", "data", "export"}, {"config", "data"}, True),
                "mail-hub": ("mail_hub", {"config", "secrets", "data"}, {"config", "data"}, False),
                "package-cache": ("package_cache", {"config", "cache"}, set(), False)}
JOB_FILES = ("cert_get_put_dns_credentials_file", "cert_get_put_dns_environment_file")
# A setting for one account's home, or for the folder that has them: home, agent_host_home, agent_access_home_base.
HOMES = re.compile(r"""(?<![\w-])((?:\w+_)?home(?:_base)?)["']?\s*:\s*["']?(/[\w./-]*)""")


def _module(path: str, name: str):
    spec = importlib.util.spec_from_file_location(name, CORE / path)
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(name, module)
    spec.loader.exec_module(module)
    return module


rules = _module("orchestration/ansible/roles/pod_layout/filter_plugins/pod_layout.py", "pod_layout_rules")


def _load(root, name: str) -> dict:
    path = root / name
    data = yaml.safe_load(path.read_text()) if path.is_file() else {}
    return data if isinstance(data, dict) else {}


def _setting(data: dict, keys: tuple) -> object:
    for key in keys:
        data = data.get(key) if isinstance(data, dict) else None
    return data


def zones(root) -> dict[str, dict]:
    """The records of each zone that the configuration has; what is wrong with a zone is another check's."""
    return dns_server_config._zone_errors(root, _load(root, DNS).get("zones") or [{}])[1]


def name_errors(entry: dict, records: dict[str, dict]) -> list[str]:
    """Whether the service's name leads to the host that its entry names, or to the address of its own."""
    name = str(entry.get("dns_name", ""))
    zone = max((zone for zone in records if name.endswith(f".{zone}")), key=len, default=None)
    found = dns_server_config._entries(records[zone].get(name.removesuffix(f".{zone}"))) if zone else []
    if not found:
        return [f"{name} isn't in a zone of this configuration"]
    own = entry.get("own_address")
    if own:
        try:
            ipaddress.ip_address(own["address"])
        except (ValueError, KeyError, TypeError):
            return ["own_address: the address isn't one"]
        wanted, right = f"an A record with {own['address']}", {("A", own["address"])}
    else:
        wanted, right = f"a CNAME to {entry['host']}", {("CNAME", f"{entry['host']}.{zone}.")}
    given = {(record.get("type"), value) for record in found for value in (record.get("values") or [record.get("value")])}
    return [] if given == right else [f"{name} has to be {wanted}, its host"]


def certificate_job_errors(root, services: list) -> list[str]:
    """The get host and the certificate job's entry are the same host, and the entry says what the job does."""
    hosts = inventory(root).get("cert_get", set())
    entry = next((entry for entry in services if entry.get("name") == JOB), None)
    if not hosts and entry is None:
        return []
    if entry is None:
        return [f"the get host {', '.join(sorted(hosts))} (inventory group cert_get) needs the entry {JOB} in podman_pod_services"]
    errors = [] if hosts == {entry.get("host")} else [f"service {JOB}: its host is {entry.get('host')}, and the inventory group cert_get has {', '.join(sorted(hosts)) or 'none'}"]
    if "runs_as_root" not in entry or entry.get("started_by") != "timer" or "makes_secrets" not in entry or set(entry.get("parts") or []) != {"config", "secrets"}:
        errors.append(f"service {JOB}: it runs_as_root, is started_by timer, makes_secrets, and has the parts config and secrets")
    return errors


def own_service_errors(root, services: list) -> list[str]:
    """The same for the core's other services. Those that run while the storage is down are local; the package cache needn't."""
    errors = []
    for name, (group, parts, local, database) in OWN_SERVICES.items():
        hosts = inventory(root).get(group, set())
        entry = next((entry for entry in services if entry.get("name") == name), None)
        if not hosts and entry is None:
            continue
        if entry is None:
            errors.append(f"the host {', '.join(sorted(hosts))} (inventory group {group}) needs the entry {name} in podman_pod_services")
            continue
        if hosts != {entry.get("host")}:
            errors.append(f"service {name}: its host is {entry.get('host')}, and the inventory group {group} has {', '.join(sorted(hosts)) or 'none'}")
        if set(entry.get("parts") or []) != parts or set(entry.get("local") or {}) != local or ("database" in entry) != database or "unit" in entry:
            errors.append(f"service {name}: it has the parts {', '.join(sorted(parts))}, with {' and '.join(sorted(local)) or 'none'} local{', and its database in data' if database else ''}")
        if name == "package-cache" and (asked := _setting(_load(root, PACKAGE_CACHE), ("package_cache", "name"))) != entry.get("dns_name"):
            errors.append(f"service {name}: its dns_name is {entry.get('dns_name')}, and the hosts ask {asked} (name in {Path(PACKAGE_CACHE).name})")
    return errors


def _files(root) -> list[Path]:
    return [path for folder in ("metadata", "hosts") for path in sorted((root.config / folder).rglob("*.y*ml"))]


def _clean(path: str) -> str:
    """The same folder in one form: without a slash at the end, a double one or a dot. The root folder is empty then, and holds all."""
    return posixpath.normpath("/" + path.lstrip("/")).rstrip("/")


def home_folder_errors(given: object) -> list[str]:
    """What the validation gets, to look there for containers of other accounts than root's."""
    if given is None or isinstance(given, list) and all(isinstance(path, str) and re.fullmatch(r"(/[\w.-]+)+/?", path) and ".." not in path.split("/") for path in given):
        return []
    return [f"{HOME_FOLDERS} is a list of folders that hold homes, each with its full path"]


def home_errors(root, folders: dict, given: list) -> list[str]:
    """No base folder is in, on or above a folder of homes: a service's folder could then be an account's home."""
    homes = {_clean(path): HOME_FOLDERS for path in given}
    for path in [*sorted((CORE / "orchestration/ansible/roles").glob("*/defaults/main.yml")), *_files(root)]:
        lines = "\n".join(line for line in path.read_text().splitlines() if not line.lstrip().startswith("#"))
        homes.update({_clean(value): name for name, value in HOMES.findall(lines)})
    homes.pop("", None)  # an account whose home is the root folder has none
    return [f"{FOLDERS}: {place} is {path}, and {name} has homes in {home}" for place, path in folders.items() for home, name in sorted(homes.items())
            if rules.within(path, home) or rules.within(home, path)]


def secret_errors(entries: object, services: list) -> list[str]:
    """Each secret names its service, whose entry has a place for it."""
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        return ["podman_bitwarden_secrets_entries is a list, each with key, service and filename"]
    parts, errors, seen = {entry.get("name"): entry.get("parts") or [] for entry in services}, [], set()
    for entry in entries:
        where = f"the secret {entry.get('key')}"
        if missing := sorted({"key", "service", "filename"} - set(entry)):
            errors.append(f"{where}: {', '.join(missing)} is missing")
        elif entry["service"] not in parts:
            errors.append(f"{where}: {entry['service']} is no service in podman_pod_services")
        elif "secrets" not in parts[entry["service"]]:
            errors.append(f"{where}: {entry['service']} has no secrets in its parts")
        elif (place := (entry["service"], entry["filename"])) in seen:
            errors.append(f"{where}: {entry['service']} has a file {entry['filename']} already")
        else:
            seen.add(place)
    return errors


def one_place_errors(root) -> list[str]:
    """The base folders, the interval and the homes' folders are the same on every Podman host, so no host or group has its own."""
    return [f"{name} is set once for all Podman hosts, in {SERVICES}, and not in {path.relative_to(root.config)}"
            for path in _files(root) if path != root.config / SERVICES
            for name in (FOLDERS, INTERVAL, HOME_FOLDERS) if re.search(rf"^\s*(?:{name}|{name.replace('podman_pod', 'pod_layout')})\s*:", path.read_text(), re.M)]


def size_errors(services: list, shares: dict) -> list[str]:
    """The disposable share has a size, and the limits of all services' caches fit into it, also where the storage keeps no quota."""
    if "scratch" not in shares:
        return []
    size = shares["scratch"].get("max_gb")
    if type(size) is not int or size < 1:
        return ["podman_pod_shares: scratch needs max_gb, its size in whole GB. The limits of the services' caches have to fit into it"]
    limits = {entry["name"]: entry["cache_max_gb"] for entry in services if "cache_max_gb" in entry}
    if sum(limits.values()) > size:
        return [f"the caches of {', '.join(f'{name} ({limit} GB)' for name, limit in sorted(limits.items()))} may take {sum(limits.values())} GB together, and scratch has max_gb {size}"]
    return []


def core_moves() -> dict:
    """What the core says of its services' moves, and the playbook runner's role of its own."""
    moves = yaml.safe_load((CORE / "orchestration/ansible/playbooks/vars/pod-moves.yml").read_text())["pod_moves"]
    tasks = yaml.safe_load((CORE / "orchestration/ansible/roles/playbook_runner/tasks/moved.yml").read_text())
    [described] = [task["vars"]["_described"]["moves"] for task in tasks if "_described" in (task.get("vars") or {})]
    return {**moves, **described}


def validate(root) -> tuple[list[str], list[str]]:
    errors, notes = [], []
    settings = _load(root, SERVICES)
    services, shares = settings.get("podman_pod_services") or [], settings.get("podman_pod_shares") or {}
    if not isinstance(services, list) or not all(isinstance(entry, dict) for entry in services) or not isinstance(shares, dict):
        return ["podman_pod_services is a list of entries, and podman_pod_shares names the shares"], []
    given = settings.get("podman_pod_folders")
    errors += rules.pod_layout_errors(services, shares, given, settings.get(INTERVAL))
    errors += [] if errors else size_errors(services, shares)
    errors += one_place_errors(root)
    folders = rules.pod_folders(None if errors else given)
    wrong, homes = home_folder_errors(settings.get(HOME_FOLDERS)), settings.get(HOME_FOLDERS) or []
    errors += wrong + home_errors(root, folders, [] if wrong else homes)
    if not errors and services:
        hosts, records = inventory(root).get("podman_hosts", set()), zones(root)
        gone = settings.get("podman_pod_numbers_gone") or []
        for entry in services:
            where = f"service {entry['name']}"
            if entry["host"] not in hosts:
                errors.append(f"{where}: {entry['host']} isn't in the inventory group podman_hosts")
            if entry.get("uid") in gone:
                errors.append(f"{where}: {entry['uid']} belonged to a service that is gone (podman_pod_numbers_gone)")
            errors += [f"{where}: {error}" for error in (name_errors(entry, records) if "dns_name" in entry else [])]
    errors += rules.move_errors(core_moves())
    errors += certificate_job_errors(root, services) + own_service_errors(root, services)
    errors += secret_errors(settings.get("podman_bitwarden_secrets_entries") or [], services)
    for mount in _load(root, MOUNTS).get("autofs_client_mounts") or []:
        path = str(mount.get("mountpoint") if isinstance(mount, dict) else mount)
        if path.startswith("/") and any(rules.within(*pair) for pair in ((_clean(path), folders["local"]), (folders["local"], _clean(path)))):
            errors.append(f"{path} is a network drive on or in {folders['local']}, or above it, where only a disk of the host may be")
    for name, keys, ticket in OLD_SETTINGS:
        if (value := _setting(_load(root, name), keys)) not in (None, ""):
            notes.append(f"{'.'.join(keys)} in {Path(name).name} names a place itself; it goes with {ticket}")
    for name, keys in SETTLED:
        if _setting(_load(root, name), keys) not in (None, ""):
            errors.append(f"{'.'.join(keys)} in {Path(name).name}: the layout says where this lies, not a setting")
    for name in JOB_FILES:
        value = str(_load(root, CERTIFICATES).get(name) or "")
        secrets = f"{folders['local']}/{JOB}/secrets/"
        if value and (not value.startswith(secrets) or "/.." in value):
            errors.append(f"{name} in {Path(CERTIFICATES).name}: the certificate job's files are in {secrets}")
    return errors, notes


def main() -> int:
    try:
        errors, notes = validate(tree())
    except yaml.YAMLError as error:
        errors, notes = [f"a file that it reads is {yaml_problem(error)}"], []
    for note in notes:
        print(f"pod-layout: {note}")
    for error in errors:
        print(f"pod-layout: {error}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
