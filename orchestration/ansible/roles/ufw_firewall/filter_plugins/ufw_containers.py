"""UFW's rules for a host whose containers have a network of their own.

Such a container needs its host to forward packets, and UFW's policy refuses that. So the configuration names each
container network (`ufw_container_networks`: name, interface, subnet) and each published port (`ufw_container_ports`:
name, network, port, container_port, proto, from). The policy stays "deny": the host passes packets for these
containers only, never between its own networks.

UFW sees a packet after its address was translated, so a rule names the container's own port, never the published one.
"""

from __future__ import annotations

import ipaddress
import re

COMMENT = "containers (ufw_container_networks)"
INTERFACE = re.compile(r"[a-z][a-z0-9_.-]{0,14}")
# ### tuple ### route:allow tcp 80 10.88.0.0/16 any 192.0.2.0/24 out_podman0 comment=...
ROUTE = re.compile(r"### tuple ### route:allow (?P<proto>\S+) (?P<port>\S+) (?P<to>\S+) any (?P<src>\S+) (?P<way>\S+) comment=(?P<comment>[0-9a-f]+)")


def _network(value) -> str | None:
    try:
        return str(ipaddress.IPv4Network(str(value)))
    except ValueError:
        return None


def _whole(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value < 65536


def ufw_container_errors(networks: list, ports: list) -> list[str]:
    """What is wrong with the settings themselves."""
    errors, names = [], [network.get("name") for network in networks]
    for network in networks:
        if set(network) != {"name", "interface", "subnet"} or not INTERFACE.fullmatch(str(network["interface"])) or not _network(network["subnet"]):
            errors.append(f"container network {network.get('name')}: give name, interface and subnet (IPv4), as `podman network inspect` shows them")
    if len(set(names)) != len(names):
        errors.append("a container network is named twice")
    inner: dict[tuple, tuple] = {}
    for port in ports:
        where = f"container port {port.get('name')}"
        if set(port) - {"proto"} != {"name", "network", "port", "container_port", "from"} or port.get("proto", "tcp") not in ("tcp", "udp") \
                or not _whole(port["port"]) or not _whole(port["container_port"]):
            errors.append(f"{where}: give name, network, port, container_port and from, and proto if it isn't tcp")
            continue
        if port["network"] not in names:
            errors.append(f"{where}: {port['network']} is no named container network")
        if not isinstance(port["from"], list) or not port["from"] or not all(map(_network, port["from"])):
            errors.append(f"{where}: from lists the IPv4 networks that may use it, at least one")
            continue
        key, sources = (port["network"], port.get("proto", "tcp"), port["container_port"]), set(map(_network, port["from"]))
        other, theirs = inner.setdefault(key, (port["name"], sources))
        if theirs != sources:
            errors.append(f"{where}: {other} has the same port {port['container_port']} inside, so each would also be open to the other's networks; "
                          "give both the same from, or put one into another container network")
    return errors


def ufw_container_rules(networks: list, ports: list) -> list[dict]:
    """The rules, as parameters of community.general.ufw."""
    known = {network["name"]: network for network in networks}
    rules = [{"interface_in": network["interface"], "from_ip": _network(network["subnet"]), "to_ip": "any", "proto": "any", "port": "any"} for network in networks]
    for port in ports:
        network = known[port["network"]]
        for source in port["from"]:
            rule = {"interface_out": network["interface"], "from_ip": _network(source), "to_ip": _network(network["subnet"]),
                    "proto": port.get("proto", "tcp"), "port": str(port["container_port"])}
            if rule not in rules:
                rules.append(rule)
    return rules


def _present(user_rules: str) -> list[dict]:
    """The rules in /etc/ufw/user.rules that this role wrote for containers."""
    found = []
    for line in (user_rules or "").splitlines():
        match = ROUTE.fullmatch(line.strip())
        if not match or match["comment"] != COMMENT.encode().hex():
            continue
        side, _, interface = match["way"].partition("_")
        to, source = ("any" if value == "0.0.0.0/0" else _network(value) for value in (match["to"], match["src"]))
        found.append({f"interface_{side}": interface, "from_ip": source, "to_ip": to, "proto": match["proto"], "port": match["port"]})
    return found


def ufw_container_stale(user_rules: str, wanted: list) -> list[dict]:
    return [rule for rule in _present(user_rules) if rule not in wanted]


def ufw_container_missing(user_rules: str, wanted: list) -> list[dict]:
    present = _present(user_rules)
    return [rule for rule in wanted if rule not in present]


def ufw_container_unnamed(running: list, networks: list, ports: list) -> list[str]:
    """The running containers (`podman ps --format json`) that this firewall would cut off, or leave closed unnoticed."""
    names = {network["name"] for network in networks}
    named = {(port["network"], port.get("proto", "tcp"), port["port"], port["container_port"]) for port in ports}
    found = []
    for container in running or []:
        own, name = container.get("Networks") or [], (container.get("Names") or ["?"])[0]
        found += [f"{name}: its network {network} isn't named" for network in own if network not in names]
        for published in container.get("Ports") or []:
            if str(published.get("host_ip") or "").startswith("127."):
                continue  # for the host itself only
            for step in range(published.get("range") or 1):
                outside, inside = published["host_port"] + step, published["container_port"] + step
                if not any((network, published["protocol"], outside, inside) in named for network in own):
                    found.append(f"{name}: its published port {outside}/{published['protocol']} (inside {inside}) isn't named")
    return found


class FilterModule:
    def filters(self):
        return {name: globals()[name] for name in (
            "ufw_container_errors", "ufw_container_rules", "ufw_container_stale", "ufw_container_missing", "ufw_container_unnamed")}
