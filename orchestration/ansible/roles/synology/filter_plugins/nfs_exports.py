"""Compare a storage host's NFS export table with hosts/storage/nfs-server.yaml, both ways.

An entry too many matters as much as a missing one: a name that is still allowed after its
host is gone lets in whoever gets that name or address next.
"""

import ipaddress
import re

LINE = re.compile(r'^(?:"(?P<quoted>/[^"]*)"|(?P<plain>/\S*))(?P<clients>(?:\s.*)?)$')
# host(options), host, or (options) alone, which means everybody
CLIENT = re.compile(r"(?P<host>[^\s()]+)?\((?P<options>[^()]*)\)|(?P<bare>[^\s()]+)")
EVERYBODY = "*"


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


def read_exports(text):
    """({path: clients}, lines that can't be read) of an /etc/exports."""
    exports, unread = {}, []
    for line in re.sub(r"\\\r?\n", " ", text).splitlines():
        line = line.partition("#")[0].strip()
        if not line:
            continue
        found = LINE.match(line)
        rest = found["clients"].strip() if found else ""
        if not found or CLIENT.sub("", rest).strip() or re.search(r"(^|\s)-", rest):
            unread.append(line)
            continue
        clients = {_client(match["host"] or match["bare"] or EVERYBODY) for match in CLIENT.finditer(rest)}
        exports.setdefault(_path(found["quoted"] or found["plain"]), set()).update(clients or {EVERYBODY})
    return exports, unread


def nfs_export_differences(text, expected):
    """One sentence for each difference between the table and the listed exports; none when they agree."""
    exports, unread = read_exports(text)
    problems = [f"This line of the table can't be read, so nothing is known about it: {line}" for line in unread]
    listed = {}
    for entry in expected or []:
        clients = entry.get("clients") or []
        if not clients:
            problems.append(f"{entry['path']}: the configuration lists no clients, so they can't be compared")
        listed.setdefault(entry["path"], set()).update(_client(str(client)) for client in clients)
    for path in sorted(set(listed) - set(exports)):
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


class FilterModule:
    def filters(self):
        return {"nfs_export_differences": nfs_export_differences}
