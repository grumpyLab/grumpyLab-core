"""The package cache's settings (metadata/config/private/package-cache.yaml): checked, and turned into what the cache and
the hosts need. scripts/package_cache_config.py uses the same code offline.

A distribution that the framework knows is a line in DISTRIBUTIONS. An installation adds others in `sources`.
"""

from __future__ import annotations

import ipaddress
import re

# id -> what the cache may fetch for it: its short path there, the addresses that hosts know it by, and where it comes from.
DISTRIBUTIONS = {
    "debian": [
        {"path": "debian", "known_as": ["deb.debian.org/debian"], "fetch": "https://deb.debian.org/debian"},
        {"path": "debian-security", "known_as": ["security.debian.org/debian-security", "deb.debian.org/debian-security"],
         "fetch": "https://security.debian.org/debian-security"},
        {"path": "debian-debug", "known_as": ["deb.debian.org/debian-debug"], "fetch": "https://deb.debian.org/debian-debug"},
    ],
    "ubuntu": [
        {"path": "ubuntu", "known_as": ["archive.ubuntu.com/ubuntu"], "fetch": "http://archive.ubuntu.com/ubuntu"},
        {"path": "ubuntu-security", "known_as": ["security.ubuntu.com/ubuntu"], "fetch": "http://security.ubuntu.com/ubuntu"},
    ],
    "rocky": [{"path": "rocky", "known_as": ["dl.rockylinux.org/pub/rocky"], "fetch": "https://dl.rockylinux.org/pub/rocky"}],
    "proxmox": [{"path": "proxmox", "known_as": ["download.proxmox.com/debian"], "fetch": "http://download.proxmox.com/debian"}],
}
KEYS = {"name", "port", "folders", "max_gb", "clients", "distributions", "without", "sources", "used_by", "replaces"}
NAME = re.compile(r"(?=.{1,253}$)[a-z0-9]([a-z0-9-]*[a-z0-9])?([.][a-z0-9]([a-z0-9-]*[a-z0-9])?)*")
PLACE = re.compile(r"[a-z0-9.-]+(/[A-Za-z0-9._-]+)+")
PATH = re.compile(r"(/[A-Za-z0-9._-]+)+")


def package_cache_sources(cache: dict) -> list[dict]:
    return [source for name in cache.get("distributions") or [] for source in DISTRIBUTIONS.get(name, [])] + list(cache.get("sources") or [])


def _short(path: str) -> str:
    """A source's name in the cache's own list, which has no hyphens."""
    return path.replace("-", "")


def _is_folder(path) -> bool:
    return isinstance(path, str) and PATH.fullmatch(path) is not None and "/." not in path and path.count("/") >= 2


def _source_errors(source) -> list[str]:
    if not isinstance(source, dict) or set(source) != {"path", "known_as", "fetch"}:
        return ["sources: each entry has path, known_as and fetch, and nothing else"]
    errors = []
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", str(source["path"])):
        errors.append(f"sources: {source['path']!r} is not a short path (small letters, digits and hyphens)")
    if not isinstance(source["known_as"], list) or not source["known_as"] or not all(PLACE.fullmatch(str(place)) for place in source["known_as"]):
        errors.append(f"sources: {source['path']}: known_as is a list of addresses as host/path, without http://")
    if not re.fullmatch(r"https?://" + PLACE.pattern, str(source["fetch"])):
        errors.append(f"sources: {source['path']}: fetch is one address with http:// or https://")
    return errors


def package_cache_errors(cache, maintained: list, published: list | None = None) -> list[str]:
    """maintained: the distributions the installation has; published: podman/services.yaml's ports, or None where it isn't known."""
    if not isinstance(cache, dict):
        return ["package_cache is missing"]
    errors = [f"{key} is unknown" for key in sorted(set(cache) - KEYS)]
    if not NAME.fullmatch(str(cache.get("name") or "")):
        errors.append("name is the full name that the hosts ask")
    port = cache.get("port", 3142)
    if not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port <= 65535:
        errors.append("port is a number from 1024 to 65535")
    folders = cache.get("folders")
    if not isinstance(folders, dict) or set(folders) != {"config", "cache"} or not all(_is_folder(path) for path in folders.values()):
        errors.append("folders names two full paths below a top folder: config (what the cache may fetch) and cache (the packages)")
    elif folders["config"] == folders["cache"]:
        errors.append("folders: config and cache are two different folders")
    if not isinstance(cache.get("max_gb"), int) or isinstance(cache["max_gb"], bool) or cache["max_gb"] < 1:
        errors.append("max_gb is the cache's largest size, in whole GB")
    clients = cache.get("clients")
    if not isinstance(clients, list) or not clients:
        errors.append("clients lists the networks that may use the cache")
    for client in clients if isinstance(clients, list) else []:
        try:
            if ipaddress.IPv4Network(str(client)).prefixlen == 0:
                errors.append(f"clients: {client} is everybody")
        except ValueError:
            errors.append(f"clients: {client} is not an IPv4 network")
    known, without = cache.get("distributions") or [], cache.get("without") or {}
    for name in known:
        if name not in DISTRIBUTIONS:
            errors.append(f"distributions: {name} is unknown; there are {', '.join(sorted(DISTRIBUTIONS))}, and `sources` for others")
    for name in maintained:
        if name not in known and not (isinstance(without, dict) and without.get(name)):
            errors.append(f"{name} is maintained here but not in distributions; add it, or name it in `without` with the reason")
    errors += [f"used_by: {name} is not in distributions" for name in cache.get("used_by") or [] if name not in known]
    for source in cache.get("sources") or []:
        errors += _source_errors(source)
    if not errors:
        paths = [source["path"] for source in package_cache_sources(cache)]
        errors += [f"the path {path} is there twice" for path in sorted({path for path in paths if paths.count(path) > 1})]
        names = [_short(path) for path in sorted(set(paths))]
        errors += [f"two paths differ only in their hyphens, so the cache would take them for one: {name}" for name in sorted({name for name in names if names.count(name) > 1})]
    for path in cache.get("replaces") or []:
        if not re.fullmatch(r"/etc/apt/apt[.]conf[.]d/[A-Za-z0-9._-]+", str(path)):
            errors.append(f"replaces: {path} is not a file in /etc/apt/apt.conf.d")
    if published is not None and not errors:
        ours = [entry for entry in published if entry.get("port") == port]
        if len(ours) != 1 or ours[0].get("container_port") != 3142 or sorted(ours[0].get("from") or []) != sorted(clients):
            errors.append(f"podman/services.yaml must name the port in podman_container_ports: port {port}, container_port 3142, from: the same networks as clients")
    return errors


def package_cache_upstreams(cache: dict) -> str:
    """The cache's own list, in apt-cacher-ng's words."""
    return "".join(f"Remap-{_short(source['path'])}: {' '.join(source['known_as'])} /{source['path']} ; {source['fetch']}\n"
                   for source in package_cache_sources(cache))


def package_cache_places(cache: dict) -> list[str]:
    """What the cache fetches, as server/folder. Everything else goes past it, because it would refuse that."""
    return sorted({place for source in package_cache_sources(cache) for place in source["known_as"]})


def package_cache_used(cache, distribution: str, group_names: list) -> bool:
    """Whether a host uses the cache: by its distribution, and a Proxmox VE node by `proxmox` alone."""
    name = "proxmox" if "proxmox" in group_names else {"Debian": "debian", "Ubuntu": "ubuntu", "Rocky": "rocky"}.get(distribution, "")
    return bool(cache) and name in (cache.get("used_by") or [])


class FilterModule:
    def filters(self):
        return {"package_cache_errors": package_cache_errors, "package_cache_places": package_cache_places, "package_cache_sources": package_cache_sources,
                "package_cache_upstreams": package_cache_upstreams, "package_cache_used": package_cache_used}
