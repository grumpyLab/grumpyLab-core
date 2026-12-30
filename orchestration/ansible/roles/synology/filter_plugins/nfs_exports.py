"""Compare a storage host's NFS export table with hosts/storage/nfs-server.yaml, both ways.

An entry too many matters as much as a missing one: a name that is still allowed after its
host is gone lets in whoever gets that name or address next.

Where the list says what a client may do, that is compared too. What this says holds paths, clients, line numbers and,
for a difference in rights, what each side lets the client do in words; never the options of an entry as they stand.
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

# What a client may do, as an entry of the list says it: the words of synology_shares (plugins/modules/synology_shares.py).
RIGHTS = {"access": ("ro", "rw"), "root_is": ("guest", "admin", "root"), "confirms_early": (False, True)}
# DSM's own two accounts for whoever loses their rights; without a number the server takes one that has none.
ACCOUNTS = {"1024": "admin", "1025": "guest", "65534": "guest", "": "guest"}
WORDS = {("access", "ro"): "it only reads", ("access", "rw"): "it reads and writes",
         ("root_is", "guest"): "its root is guest", ("root_is", "admin"): "its root is admin", ("root_is", "root"): "its root keeps root's rights",
         ("confirms_early", False): "a write is confirmed when it is stored", ("confirms_early", True): "a write is confirmed before it is stored"}


def _path(text):
    """exports(5) writes a space in a path as \\040."""
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), text)


def one_form(path):
    """One spelling for each folder that can be exported: a slash too many makes no other one, and DSM has no two shares whose names differ only in case."""
    return re.sub(r"/+", "/", str(path)).rstrip("/").lower()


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


def _rights(options):
    """What these options let a client do, in the list's words; exports(5) has the ones that are taken when nothing is said."""
    words = (options or "").split(",")
    given = dict(word.split("=", 1) for word in words if "=" in word)
    account = ACCOUNTS.get(given.get("anonuid", ""), f"account {given.get('anonuid')}")
    root = "root" if "no_root_squash" in words else account
    return {"access": "rw" if "rw" in words else "ro", "root_is": f"everybody {account}" if "all_squash" in words else root, "confirms_early": "async" in words}


def _said(key, value):
    if (key, value) in WORDS:
        return WORDS[key, value]
    return f"everybody on it is {value.removeprefix('everybody ')}" if value.startswith("everybody ") else f"its root is {value}"


def _clients(text):
    """{client: what it may do} of one entry; None when a part of it can't be a client."""
    if CLIENT.sub("", text).strip():
        return None
    names = [match["host"] or match["bare"] or EVERYBODY for match in CLIENT.finditer(text)]
    if any(not NAME.fullmatch(name) or name.startswith("-") or name.lower() in OPTION_WORDS for name in names):
        return None
    # A client that stands there twice has the rights of both, as far as this can tell: each is compared.
    found = {}
    for name, match in zip(names, CLIENT.finditer(text)):
        found.setdefault(_client(name), []).append(_rights(match["options"]))
    return found or {EVERYBODY: [_rights("")]}


def read_exports(text):
    """({path: {client: [what it may do]}}, [(line number, path or None)] of the lines that can't be read) of an /etc/exports."""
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
        entry = exports.setdefault(_path(found["quoted"] or found["plain"]), {})
        for client, rights in clients.items():
            entry.setdefault(client, []).extend(rights)
    return exports, unread


def _listed_clients(entry):
    """{client: the rights that the list gives it}: the entry's own, and a client's where it says so."""
    common = {key: entry[key] for key in RIGHTS if key in entry}
    found = {}
    for client in entry.get("clients") or []:
        own = client if isinstance(client, dict) else {"client": client}
        found[_client(str(own.get("client")))] = {**common, **{key: own[key] for key in RIGHTS if key in own}}
    return found


def nfs_rights_errors(entries):
    """What is wrong with the list's paths and rights. make config-check asks the same (scripts/storage_config.py)."""
    # Only one of the two would count, for its rights at least; or the comparison would say of one that it isn't exported.
    forms = {}
    for entry in entries or []:
        forms.setdefault(one_form(entry.get("path")), []).append(str(entry.get("path")).rstrip("/") or "/")
    errors = [f"{first} is listed twice{''.join(f', also as {other}' for other in dict.fromkeys(more) if other != first)}; one entry holds all of its clients"
              for first, *more in forms.values() if more]
    for entry in entries or []:
        path, clients = entry.get("path"), entry.get("clients") or []
        for where, given in [(str(path), entry)] + [(f"{path}, {client.get('client')}", client) for client in clients if isinstance(client, dict)]:
            # 0 equals False and isn't one. Ansible's text is a type of its own, so type() would refuse it.
            errors += [f"{where}: {key} is {' or '.join(str(value).lower() if isinstance(value, bool) else value for value in values)}" for key, values in RIGHTS.items()
                       if key in given and not any(isinstance(given[key], bool) == isinstance(value, bool) and given[key] == value for value in values)]
        for client in clients:
            if isinstance(client, dict) and (not client.get("client") or set(client) - {"client", *RIGHTS}):
                errors.append(f"{path}: a client with rights of its own has client, and of {', '.join(RIGHTS)} what differs")
        names = [_client(str(client.get("client") if isinstance(client, dict) else client)) for client in clients]
        # Twice as a plain name changes nothing; with rights of its own, only one of the two would count.
        own = {_client(str(client.get("client"))) for client in clients if isinstance(client, dict)}
        errors += [f"{path}: {name} is listed twice" for name in sorted(own) if names.count(name) > 1]
    return errors


def nfs_rights_unsaid(entries):
    """The listed paths where something of what a client may do isn't said, so it isn't compared."""
    return [entry["path"] for entry in entries or [] if any(set(RIGHTS) - set(given) for given in _listed_clients(entry).values())]


def nfs_export_differences(text, expected):
    """One sentence for each difference between the table and the listed exports; none when they agree."""
    exports, unread = read_exports(text)
    problems = [f"line {number}{f' ({path})' if path else ''} of the table can't be read, so its clients aren't compared"
                for number, path in unread]
    listed = {}
    for entry in expected or []:
        clients = _listed_clients(entry)
        if not clients:
            problems.append(f"{entry['path']}: the configuration lists no clients, so they can't be compared")
        listed.setdefault(entry["path"], {}).update(clients)
    for path in sorted(set(listed) - set(exports) - {path for _, path in unread}):
        problems.append(f"{path}: is in the configuration, but not exported")
    for path in sorted(set(exports) - set(listed)):
        problems.append(f"{path}: is exported to {', '.join(sorted(exports[path]))}, but not in the configuration")
    for path in sorted(set(exports) & set(listed)):
        for client in sorted(set(listed[path]) - set(exports[path])):
            problems.append(f"{path}: {client} is in the configuration, but not allowed on the storage host")
        for client in sorted(set(exports[path]) - set(listed[path])) if listed[path] else []:
            who = "everybody" if client == EVERYBODY else client
            problems.append(f"{path}: {who} is allowed on the storage host, but not in the configuration")
        for client in sorted(set(listed[path]) & set(exports[path])):
            for key, wanted in listed[path][client].items():
                # Each once, in the table's order.
                there = [value for value in dict.fromkeys(rights[key] for rights in exports[path][client]) if value != wanted]
                problems += [f"{path}: {client}: on the storage host {_said(key, value)}, and in the configuration {_said(key, wanted)}" for value in there]
    return problems


def shares_as_exports(shares):
    """The shares that make storage-shares makes, as listed exports: they are described once."""
    return [{"path": f"{share['volume']}/{share['name']}", "confirms_early": False, "clients": [dict(rule) for rule in share["nfs"]]} for share in shares if share.get("nfs")]


# The pod layout's shares: root is guest there, and a write is confirmed when it is stored (docs/specifications/technical-specification.md#the-pod-layout).
POD_RULE = {"access": "rw", "root_is": "guest"}


def pod_shares(shares, named):
    """The names of the described shares that podman_pod_shares names."""
    exports = {str(share.get("export")) for share in (named or {}).values() if isinstance(share, dict)}
    return [share["name"] for share in shares or [] if f"{share['volume']}/{share['name']}" in exports]


def pod_share_problems(shares, named, hosts, group):
    """Why the clients of these shares can't follow from the Podman hosts. `hosts` describes them, `group` is podman_hosts of the inventory."""
    ours = pod_shares(shares, named)
    # Written in another way it would count as any other share, or as none that is described, and a mount wouldn't find it.
    paths = {one_form(f"{share['volume']}/{share['name']}"): f"{share['volume']}/{share['name']}" for share in shares or []}
    problems = []
    for place, share in sorted((named or {}).items()):
        export = str(share.get("export")) if isinstance(share, dict) else ""
        path = paths.get(one_form(export))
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
        return {"nfs_export_differences": nfs_export_differences, "nfs_rights_errors": nfs_rights_errors, "nfs_rights_unsaid": nfs_rights_unsaid, "shares_as_exports": shares_as_exports,
                "pod_shares": pod_shares, "with_podman_hosts": with_podman_hosts}
