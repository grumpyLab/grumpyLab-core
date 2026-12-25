"""Find UFW rules this role added earlier that are no longer wanted.

`ufw_stale_rules(user_rules, wanted, comment)` reads the text of
/etc/ufw/user.rules, keeps the rule tuples whose comment equals `comment`
(UFW stores comments hex-encoded), and returns those not in `wanted` (the
role's ufw_rules) as community.general.ufw parameters for deletion. Rules
without that comment, including application rules, are never returned.
"""

from __future__ import annotations

import ipaddress
import re

# ### tuple ### allow tcp 53 0.0.0.0/0 any 198.51.100.0/24 in comment=444e53
_TUPLE = re.compile(
    r"^### tuple ### (?P<rule>\S+) (?P<proto>\S+) (?P<port>\S+) (?P<to>\S+) (?P<sport>\S+) (?P<src>\S+)"
    r" (?P<direction>in|out)(?: comment=(?P<comment>[0-9a-fA-F]+))?\s*$"
)
_ANY = "0.0.0.0/0"


def _address(value) -> str:
    # UFW stores 10.0.0.5 for a rule given as 10.0.0.5/32, and 0.0.0.0/0 for any.
    if not value or value == "any":
        return _ANY
    try:
        net = ipaddress.ip_network(str(value), strict=False)
    except ValueError:
        return str(value)
    return str(net.network_address) if net.prefixlen == net.max_prefixlen else str(net)


def _key(rule, proto, port, to_ip, from_ip):
    return (rule or "allow", proto or "any", str(port or "any"), _address(to_ip), _address(from_ip))


def ufw_stale_rules(user_rules: str, wanted: list, comment: str) -> list[dict]:
    if not comment:
        return []
    marker = comment.encode().hex()
    keep = {
        _key(r.get("rule"), r.get("proto"), r.get("port"), r.get("to_ip"), r.get("from_ip"))
        for r in wanted or []
    }
    stale, seen = [], set()
    for line in (user_rules or "").splitlines():
        match = _TUPLE.match(line.strip())
        if not match or (match["comment"] or "").lower() != marker or match["direction"] != "in":
            continue
        key = _key(match["rule"], match["proto"], match["port"], match["to"], match["src"])
        if key in keep or key in seen:
            continue
        seen.add(key)
        rule, proto, port, to_ip, from_ip = key
        stale.append({
            "rule": rule,
            "proto": proto,
            "port": port,
            "to_ip": "any" if to_ip == _ANY else to_ip,
            "from_ip": "any" if from_ip == _ANY else from_ip,
        })
    return stale


def ufw_foreign_rules(user_rules: str, wanted: list, comment: str) -> list[str]:
    """Rules that are there already for the same port, protocol, sender and destination, but aren't `comment`'s.

    UFW has only one rule for these: adding ours would replace the other one, its action too, and later we would
    delete it as our own.
    """
    keys = {_key("", r.get("proto"), r.get("port"), r.get("to_ip"), r.get("from_ip"))[1:]: r.get("rule") or "allow" for r in wanted or []}
    found = []
    for line in (user_rules or "").splitlines():
        match = _TUPLE.match(line.strip())
        if not match or match["direction"] != "in":
            continue
        key = _key("", match["proto"], match["port"], match["to"], match["src"])[1:]
        theirs = bytes.fromhex(match["comment"] or "").decode(errors="replace")
        if key in keys and (theirs != comment or match["rule"] != keys[key]):
            found.append(f"{match['rule']} {match['proto']}/{match['port']} from {key[3]}" + (f" ({theirs})" if theirs else " (without a comment)"))
    return found


class FilterModule:
    def filters(self):
        return {"ufw_stale_rules": ufw_stale_rules, "ufw_foreign_rules": ufw_foreign_rules}
