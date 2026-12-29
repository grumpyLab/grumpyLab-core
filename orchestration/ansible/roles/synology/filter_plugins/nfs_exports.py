"""Compare a storage host's NFS export table with hosts/storage/nfs-server.yaml, both ways.

An entry too many matters as much as a missing one: a name that is still allowed after its
host is gone lets in whoever gets that name or address next.

What it says holds paths, clients and line numbers only, never the options of an entry.
"""

import ipaddress
import re

LINE = re.compile(r'^(?:"(?P<quoted>/[^"]*)"|(?P<plain>/[^\s()]*))(?P<clients>(?:\s.*)?)$')
# The path at the start of a line that can't be read, when nothing in it can be an option.
PATH = re.compile(r'^"?(/[^\s"(),=]*)(?=["\s]|$)')
# host(options), host, or (options) alone, which means everybody
CLIENT = re.compile(r"(?P<host>[^\s()]+)?\((?P<options>[^()]*)\)|(?P<bare>[^\s()]+)")
EVERYBODY = "*"
# A host name, an address, a network, a pattern of names, or a netgroup. An option that slipped
# out of its brackets has another form, or is one of the words below.
NAME = re.compile(r"[A-Za-z0-9.*?:/\[\]-]+|@[A-Za-z0-9._-]+")
OPTION_WORDS = {"ro", "rw", "sync", "async", "secure", "insecure", "wdelay", "hide", "nohide", "crossmnt", "acl", "pnfs"}


def _path(text):
    """exports(5) writes a space in a path as \\040."""
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), text)


def _client(name):
    """One spelling for each client: names in small letters, a network as address/length."""
    try:
        network = ipaddress.ip_network(name, strict=False)
    except ValueError:
        return name.lower().rstrip(".")
    return str(network.network_address) if network.num_addresses == 1 else str(network)


def _lines(text):
    """(number of its first line, text) of each entry; a backslash at the end continues a line."""
    number, start, held = 0, 1, ""
    for number, line in enumerate(text.splitlines(), 1):
        start = start if held else number
        if line.endswith("\\"):
            held += line[:-1] + " "
            continue
        yield start, held + line
        held = ""
    if held:
        yield start, held


def _clients(text):
    """The clients of one entry; None when a part of it can't be one."""
    if CLIENT.sub("", text).strip():
        return None
    names = [match["host"] or match["bare"] or EVERYBODY for match in CLIENT.finditer(text)]
    if any(not NAME.fullmatch(name) or name.startswith("-") or name.lower() in OPTION_WORDS for name in names):
        return None
    return {_client(name) for name in names} or {EVERYBODY}


def read_exports(text):
    """({path: clients}, [(line number, path or None)] of the lines that can't be read) of an /etc/exports."""
    exports, unread = {}, []
    for number, line in _lines(text):
        line = line.partition("#")[0].strip()
        if not line:
            continue
        found = LINE.match(line)
        clients = _clients(found["clients"]) if found else None
        if clients is None:
            path = PATH.match(line)
            unread.append((number, path[1] if path else None))
            continue
        exports.setdefault(_path(found["quoted"] or found["plain"]), set()).update(clients)
    return exports, unread


def nfs_export_differences(text, expected):
    """One sentence for each difference between the table and the listed exports; none when they agree."""
    exports, unread = read_exports(text)
    problems = [f"line {number}{f' ({path})' if path else ''} of the table can't be read, so its clients aren't compared"
                for number, path in unread]
    listed = {}
    for entry in expected or []:
        clients = entry.get("clients") or []
        if not clients:
            problems.append(f"{entry['path']}: the configuration lists no clients, so they can't be compared")
        listed.setdefault(entry["path"], set()).update(_client(str(client)) for client in clients)
    for path in sorted(set(listed) - set(exports) - {path for _, path in unread}):
        problems.append(f"{path}: is in the configuration, but not exported")
    for path in sorted(set(exports) - set(listed)):
        problems.append(f"{path}: is exported to {', '.join(sorted(exports[path]))}, but not in the configuration")
    for path in sorted(set(exports) & set(listed)):
        for client in sorted(listed[path] - exports[path]):
            problems.append(f"{path}: {client} is in the configuration, but not allowed on the storage host")
        for client in sorted(exports[path] - listed[path]) if listed[path] else []:
            who = "everybody" if client == EVERYBODY else client
            problems.append(f"{path}: {who} is allowed on the storage host, but not in the configuration")
    return problems


def shares_as_exports(shares):
    """The shares that make storage-shares makes, as listed exports: they are described once."""
    return [{"path": f"{share['volume']}/{share['name']}", "clients": [rule["client"] for rule in share["nfs"]]} for share in shares if share.get("nfs")]


# The pod layout's shares: root is guest there, and a write is confirmed when it is stored (docs/technical-specification.md#the-pod-layout).
POD_RULE = {"access": "rw", "root_is": "guest"}


def pod_shares(shares, named):
    """The names of the described shares that podman_pod_shares names."""
    exports = {str(share.get("export")) for share in (named or {}).values() if isinstance(share, dict)}
    return [share["name"] for share in shares or [] if f"{share['volume']}/{share['name']}" in exports]


def pod_share_problems(shares, named, hosts, group):
    """Why the clients of these shares can't follow from the Podman hosts. `hosts` describes them, `group` is podman_hosts of the inventory."""
    ours = pod_shares(shares, named)
    # Written in another way it would count as any other share, or as none that is described, and a mount wouldn't find it.
    paths = {f"{share['volume']}/{share['name']}".lower(): f"{share['volume']}/{share['name']}" for share in shares or []}
    problems = []
    for place, share in sorted((named or {}).items()):
        export = str(share.get("export")) if isinstance(share, dict) else ""
        path = paths.get(re.sub(r"/+", "/", export).rstrip("/").lower())
        if path and path != export:
            problems.append(f"podman_pod_shares: the export of {place} is {export}, and the described share is {path}. Write it in the same way")
    if not ours:
        return problems
    problems += [f"share {share['name']}: podman_pod_shares names it, so its clients follow from the Podman hosts. Take nfs out of its entry"
                for share in shares if share["name"] in ours and "nfs" in share]
    if not group:
        problems.append(f"no host is in podman_hosts, so {' and '.join(ours)} would be open to nobody")
    known = {host.get("name"): host.get("storage_address") for host in hosts or []}
    # One that is only missing in the group by mistake would lose its storage while its services run.
    problems += [f"{name} is described in hosts/podman/hosts.yaml and isn't in podman_hosts of the inventory, so {' and '.join(ours)} would be closed to it. Add it there, "
                 "or take its description out when the host is gone" for name in sorted(str(name) for name in set(known) - set(group or []))]
    for name in sorted(group or []):
        try:
            ipaddress.IPv4Address(known.get(name))
        except ValueError:
            problems.append(f"{name} is in podman_hosts and has no storage_address in hosts/podman/hosts.yaml, by which it may use {' and '.join(ours)}")
    return problems


def with_podman_hosts(shares, named, hosts, group):
    """The described shares, and those of the pod layout with a rule for the address of each Podman host at the storage."""
    if problems := pod_share_problems(shares, named, hosts, group):
        raise ValueError("; ".join(problems))
    ours = pod_shares(shares, named)
    addresses = sorted((host["storage_address"] for host in hosts or [] if host.get("name") in (group or [])), key=ipaddress.IPv4Address)
    return [{**share, "nfs": [{"client": address, **POD_RULE} for address in addresses]} if share["name"] in ours else share for share in shares or []]


class FilterModule:
    def filters(self):
        return {"nfs_export_differences": nfs_export_differences, "shares_as_exports": shares_as_exports,
                "pod_shares": pod_shares, "with_podman_hosts": with_podman_hosts}
