"""The agent access settings in agent-access.yaml, read with the standard library only.

Used by scripts/agent-access-sudo and scripts/agent-jump, which must work
without a Python environment.

Run as a script, it gives the Makefile its defaults for seeding agent access from the
configuration tree, with the standard library alone.
"""

from __future__ import annotations

import re


def read_mappings(text: str) -> dict:
    """The block mappings of a YAML file, enough for the inventory and agent-access.yaml.

    Keys with a scalar, a nested mapping, a flow list of plain scalars, or a
    block list of plain scalars. A block list of anything else, and everything
    indented under it, is left out (its key reads as an empty mapping). The
    tests hold the result to PyYAML's on the real files.
    """
    root: dict = {}
    stack: list[tuple[int, dict]] = [(-1, root)]
    skip_below: int | None = None
    opened: tuple[dict, str, int] | None = None  # the last key with nothing after its colon
    for raw in text.splitlines():
        line = raw.split(" #", 1)[0].rstrip() if not raw.lstrip().startswith("#") else ""
        if not line.strip() or line.strip() == "---":
            continue
        indent = len(line) - len(line.lstrip())
        if skip_below is not None and indent > skip_below:
            continue
        skip_below = None
        if line.lstrip().startswith("- "):
            item = line.strip()[2:].strip()
            if opened and indent > opened[2] and not re.search(r":( |$)", item):
                values = opened[0][opened[1]]
                if values == {}:
                    values = opened[0][opened[1]] = []
                if isinstance(values, list):
                    values.append(item.strip("'\""))
                    continue
            skip_below = indent
            continue
        match = re.fullmatch(r"( *)([A-Za-z0-9_.-]+):(?: +(.*))?", line)
        if match is None:
            raise ValueError(f"unexpected line: {raw!r}")
        while stack[-1][0] >= indent:
            stack.pop()
        parent = stack[-1][1]
        key, value = match[2], (match[3] or "").strip()
        opened = None
        if not value:
            parent[key] = {}
            stack.append((indent, parent[key]))
            opened = (parent, key, indent)
        elif value.startswith("["):
            for item in value.strip("[]").split(","):
                # A comma inside quotes: YAML reads one entry where this would read two.
                if item.strip()[:1] in ("'", '"') and (len(item.strip()) < 2 or item.strip()[-1] != item.strip()[0]):
                    raise ValueError(f"{key}: give each entry quotes of its own, or none: {raw.strip()!r}")
            parent[key] = [item.strip().strip("'\"") for item in value.strip("[]").split(",") if item.strip()]
        else:
            parent[key] = value.strip("'\"")
    return root


ROOT_KEYS_FORM = ("can't read root_keys: write each entry as `- name: ...` with public_key, addresses, and hosts on lines of their own below it, "
                  "without quotes, both lists as [one, two], or root_keys: [] for none")


def root_keys(text: str) -> list[dict]:
    """The list root_keys of sshd.yaml in the one form that is allowed, so that no entry is left out unseen; anything else is refused.

    config-check holds the file to this form too, and the result to PyYAML's (scripts/sshd_config.py).
    """
    word = r"[A-Za-z0-9_.-]+"
    field = re.compile(rf"( *)(- |  )(?:(name): ({word})|(public_key): ([a-z][^:]*)|(addresses|hosts): \[({word}(?:, *{word})*)\])")
    found, indent, inside, heads = [], None, False, []
    for raw in text.splitlines():
        line = re.sub(r"(^| +)#.*", "", raw).rstrip()
        if line.startswith("root_keys:"):
            inside = True
            heads.append(line)
        elif re.match(r"sshd:( |$)|---$", line):
            inside = False
        elif line and (inside or not line.startswith(" ")):
            match = field.fullmatch(line)
            if match is None:
                raise ValueError(ROOT_KEYS_FORM)
            if match[2] == "- " and indent in (None, match[1]):
                indent = match[1]
                found.append({})
            name = match[3] or match[5] or match[7]
            if match[1] != indent or name in found[-1]:
                raise ValueError(ROOT_KEYS_FORM)
            found[-1][name] = match[4] or match[6] or re.split(", *", match[8])
    if heads != ["root_keys:" if found else "root_keys: []"] or any(len(entry) != 4 for entry in found):
        raise ValueError(ROOT_KEYS_FORM)
    return found


def jump_hosts(access: dict) -> list[str]:
    """The agent jump hosts, in the order to try them.

    agent_access_jump_host names one; agent_access_jump_hosts lists one or more
    (docs/specifications/access-specification.md#agent-jump-hosts). Exactly one of the two.
    """
    one, several = access.get("agent_access_jump_host"), access.get("agent_access_jump_hosts")
    if one and several:
        raise ValueError("set agent_access_jump_host or agent_access_jump_hosts, not both")
    hosts = [one] if isinstance(one, str) and one else several if isinstance(several, list) else []
    if not hosts:
        raise ValueError("set agent_access_jump_hosts (a list) or agent_access_jump_host")
    for host in hosts:
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+", host):
            raise ValueError(f"jump host {host!r} must be a fully qualified name")
    if len(set(hosts)) != len(hosts):
        raise ValueError("a jump host is listed twice")
    domains = {host.split(".", 1)[1] for host in hosts}
    if len(domains) != 1:
        raise ValueError(f"the jump hosts must share one domain, not {', '.join(sorted(domains))}")
    return hosts


def jump_addresses(access: dict, hosts: list[str]) -> dict[str, str]:
    """Each jump host's address to use when its name does not resolve (agent_access_jump_addresses).

    Optional; for recovery while DNS is down. Every name must be one of the jump
    hosts, and every address an IPv4 or IPv6 address.
    """
    import ipaddress

    addresses = access.get("agent_access_jump_addresses") or {}
    if not isinstance(addresses, dict):
        raise ValueError("agent_access_jump_addresses must map jump host names to addresses")
    for name, address in addresses.items():
        if name not in hosts:
            raise ValueError(f"agent_access_jump_addresses: {name} is not a jump host")
        try:
            ipaddress.ip_address(str(address))
        except ValueError:
            raise ValueError(f"agent_access_jump_addresses: {name}: {address!r} is not an address") from None
    return {name: str(address) for name, address in addresses.items()}


# Python also takes a netmask (/255.255.255.0) and a zone (%eth0) for a network; sshd doesn't.
SSHD_NETWORK = re.compile(r"[0-9A-Fa-f:.]+(/(0|[1-9][0-9]{0,2}))?")


def is_network(text: str) -> bool:
    """Whether sshd's from= takes this address or network: a mask as a number, and no host bits set."""
    import ipaddress

    try:
        ipaddress.ip_network(text)
    except ValueError:
        return False
    return bool(SSHD_NETWORK.fullmatch(text))


def jump_host_sources(access: dict, account: str) -> list[str]:
    """Where the jump host accepts the account's key from (agent_access_jump_host_sources).

    Each entry is an address or network with its prefix, as sshd's from= takes it.
    """
    sources = access.get("agent_access_jump_host_sources") or {}
    if not isinstance(sources, dict):
        raise ValueError("agent_access_jump_host_sources must map account names to lists of networks")
    networks = sources.get(account)
    if not isinstance(networks, list) or not networks:
        raise ValueError(f"agent_access_jump_host_sources has no list for {account}")
    for network in networks:
        if "/" not in network:
            raise ValueError(f"agent_access_jump_host_sources: {account}: {network!r} needs a prefix, such as /32")
        if not is_network(network):
            raise ValueError(f"agent_access_jump_host_sources: {account}: {network!r} is not a network that sshd takes")
    return networks


def key_sources(access: dict) -> list[str]:
    """Where every other host accepts the agents' keys from: the jump hosts (agent_access_key_sources)."""
    sources = access.get("agent_access_key_sources")
    if not isinstance(sources, list) or not sources:
        raise ValueError("agent_access_key_sources must be a list of addresses, such as [192.0.2.20]")
    for source in sources:
        if not is_network(source):
            raise ValueError(f"agent_access_key_sources: {source!r} is not an address or a network that sshd takes")
    return sources


def errors(access: dict) -> list[str]:
    """What in the settings would break the agents' logins. One wrong address makes sshd refuse the key from everywhere."""
    checks = [lambda: jump_addresses(access, jump_hosts(access)), lambda: key_sources(access)]
    # Only a jump host that Ansible converges needs these, but a wrong one must not wait for that.
    if "agent_access_jump_host_sources" in access:
        accounts = access.get("agent_access_public_keys")
        checks += [lambda account=account: jump_host_sources(access, account)
                   for account in (accounts if isinstance(accounts, dict) else {})]
    found = []
    for check in checks:
        try:
            check()
        except ValueError as exc:
            found.append(str(exc))
    return found


USAGE = "usage: agent_access_config.py check | jump-host | jump-address | node-addresses | jump-sources ACCOUNT"


def main(argv: list[str]) -> int:
    """The Makefile's defaults for seeding the agent access, read from the configuration tree.

      check            the settings that a login depends on (make config-check)
      jump-host        the first agent jump host
      jump-address     that jump host's address (agent_access_jump_addresses)
      node-addresses   every standalone Proxmox node's ansible_endpoint, space separated
      jump-sources ACCOUNT  where the jump host accepts ACCOUNT's key from, comma separated
    """
    import sys

    from checkout_paths import path

    if not ((len(argv) == 1 and argv[0] in ("check", "jump-host", "jump-address", "node-addresses"))
            or (len(argv) == 2 and argv[0] == "jump-sources")):
        print(USAGE, file=sys.stderr)
        return 2
    try:
        if argv[0] == "node-addresses":
            text = path("hosts/hypervisors/proxmox-standalone-nodes.yaml").read_text()
            try:
                import yaml
            except ImportError:  # the host's python3 without PyYAML: the file's one key per line
                addresses = re.findall(r"^\s+ansible_endpoint:\s*(\S+)\s*$", text, re.M)
            else:
                nodes = yaml.safe_load(text) or {}
                addresses = [node.get("ansible_endpoint") for node in nodes.get("hypervisors") or []]
            if not addresses or not all(addresses):
                raise ValueError("every node in hosts/hypervisors/proxmox-standalone-nodes.yaml needs an ansible_endpoint")
            print(" ".join(addresses))
            return 0
        access = read_mappings(path("metadata/config/private/agent-access.yaml").read_text())
        if argv[0] == "check":
            found = errors(access)
            for error in found:
                print(f"agent-access.yaml: {error}", file=sys.stderr)
            if not found:
                print("agent-access.yaml: the addresses that agents log in from are networks")
            return 1 if found else 0
        if argv[0] == "jump-sources":
            print(",".join(jump_host_sources(access, argv[1])))
            return 0
        hosts = jump_hosts(access)
        if argv[0] == "jump-host":
            print(hosts[0])
            return 0
        address = jump_addresses(access, hosts).get(hosts[0])
        if not address:
            raise ValueError(f"agent_access_jump_addresses has no address for {hosts[0]}")
        print(address)
        return 0
    except (OSError, ValueError) as exc:
        print(f"agent_access_config: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    import sys

    raise SystemExit(main(sys.argv[1:]))
