"""UFW's rules for a host whose containers have a network of their own.

Such a container needs its host to forward packets, and UFW's policy refuses that. So the configuration names each
container network (`ufw_firewall_container_networks`: name, interface, subnet) and each published port (`ufw_firewall_container_ports`:
name, network, port, container_port, proto, from). The policy stays "deny": the host passes packets for these
containers only, never between its own networks.

UFW sees a packet after its address was translated, so a rule names the container's own port, never the published one.
`ufw_container_before` adds what such a rule can't say: a new connection from outside a container network gets in only
if it came through a published port (from another container network only if `from` names that), and nothing at all is forwarded that has no container on either side. UFW's own
standard rules would let pings through there.
"""

from __future__ import annotations

import ipaddress
import re

COMMENT = "containers (ufw_container_networks)"
CHAIN = "ufw-containers"
INTERFACE = re.compile(r"[a-z][a-z0-9_.-]{0,14}")
# ### tuple ### route:allow tcp 80 10.88.0.0/16 any 192.0.2.0/24 out_podman0 comment=...
ROUTE = re.compile(r"### tuple ### route:allow (?P<proto>\S+) (?P<port>\S+) (?P<to>\S+) any (?P<src>\S+) (?P<way>\S+) comment=(?P<comment>[0-9a-f]+)")


def _network(value) -> str | None:
    """As UFW stores it: a single address without /32. Not everyone (/0): UFW stores that as "any", and it is no named network."""
    try:
        network = ipaddress.IPv4Network(str(value))
    except ValueError:
        return None
    if network.prefixlen == 0:
        return None
    return str(network.network_address) if network.prefixlen == 32 else str(network)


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
            errors.append(f"{where}: from lists the IPv4 networks that may use it, at least one, and never everyone (0.0.0.0/0)")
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


def ufw_container_before(networks: list, ports: list) -> str:
    """The lines for /etc/ufw/before.rules, which come before every other rule for forwarded packets."""
    if not networks:
        return ""
    lines = [f":{CHAIN} - [0:0]", f"-A ufw-before-forward -j {CHAIN}"]
    # Containers may ask everyone, but another container network only where `from` names them: the rule for "out" would let them.
    for asking in networks:
        for asked in (network for network in networks if network is not asking):
            way = f"-A {CHAIN} -i {asking['interface']} -o {asked['interface']}"
            lines += [f"{way} -s {_network(source)} -p {port.get('proto', 'tcp')} --dport {port['container_port']} -m conntrack --ctstate DNAT -j RETURN"
                      for port in ports if port["network"] == asked["name"] for source in port["from"]
                      if ipaddress.IPv4Network(source).overlaps(ipaddress.IPv4Network(asking["subnet"]))]
            lines.append(f"{way} -m conntrack --ctstate NEW -j DROP")
    for interface in (network["interface"] for network in networks):
        # DNAT: the address was translated, so it came through a published port.
        lines.append(f"-A {CHAIN} ! -i {interface} -o {interface} -m conntrack --ctstate NEW -m conntrack ! --ctstate DNAT -j DROP")
    for interface in (network["interface"] for network in networks):
        lines += [f"-A {CHAIN} -i {interface} -j RETURN", f"-A {CHAIN} -o {interface} -j RETURN"]
    return "\n".join([*lines, f"-A {CHAIN} -j DROP"])


def ufw_container_present(user_rules: str) -> list[dict]:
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
    return [rule for rule in ufw_container_present(user_rules) if rule not in wanted]


def ufw_container_missing(user_rules: str, wanted: list) -> list[dict]:
    present = ufw_container_present(user_rules)
    return [rule for rule in wanted if rule not in present]


def ufw_container_unnamed(containers: list, networks: list, ports: list) -> list[str]:
    """The containers (`podman ps --all --format json`) that this firewall cuts off, now or when they start."""
    names = {network["name"] for network in networks}
    named = {(port["network"], port.get("proto", "tcp"), port["port"], port["container_port"]) for port in ports}
    found = []
    for container in containers:
        own, name = container.get("Networks") or [], (container.get("Names") or ["?"])[0]
        if container.get("Pod") or container.get("IsInfra"):
            found.append(f"{name}: is in a pod, which this role doesn't know")
            continue
        found += [f"{name}: its network {network} isn't named" for network in own if network not in names]
        for published in container.get("Ports") or []:
            if str(published.get("host_ip") or "").startswith("127."):
                continue  # for the host itself only
            for step in range(published.get("range") or 1):
                outside, inside = published["host_port"] + step, published["container_port"] + step
                if not any((network, published["protocol"], outside, inside) in named for network in own):
                    found.append(f"{name}: its published port {outside}/{published['protocol']} (inside {inside}) isn't named")
    return found


def ufw_container_mismatch(networks: list, listed: list) -> list[str]:
    """Named networks that Podman (`podman network ls --format json`) knows with another interface or subnet."""
    known, found = {network.get("name"): network for network in listed}, []
    for network in networks:
        real = known.get(network["name"])
        if not real:
            continue  # it may come later
        subnets = [subnet.get("subnet") for subnet in real.get("subnets") or []]
        if real.get("network_interface") != network["interface"] or subnets != [str(network["subnet"])]:
            found.append(f"{network['name']}: Podman has {real.get('network_interface')} with {', '.join(map(str, subnets))}, "
                         f"the configuration {network['interface']} with {network['subnet']}")
    return found


class FilterModule:
    def filters(self):
        return {name: globals()[name] for name in (
            "ufw_container_errors", "ufw_container_rules", "ufw_container_before", "ufw_container_present", "ufw_container_stale",
            "ufw_container_missing", "ufw_container_unnamed", "ufw_container_mismatch")}
