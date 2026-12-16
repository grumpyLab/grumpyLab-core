"""Build in-addr.arpa zones from a forward zone's octoDNS records.

Used by playbooks/tasks/dns-server-settings.yml; settings live under
`reverse_zones` in metadata/config/private/dns-server.yaml. The result has the
same shape as a forward zone entry ({name, source, records}), so the
bind9_server role seeds it and the validate playbook compares it like any
other zone.
"""

from __future__ import annotations

import ipaddress
import re

# nsN aliases share an address with the host's own name (ns1 and the host's own name);
# the PTR names the host.
_ALIAS = re.compile(r"^ns\d*$")


def _entries(entry):
    return [entry] if isinstance(entry, dict) else list(entry or [])


def _values(record):
    return record["values"] if "values" in record else [record["value"]]


def reverse_name(network: str) -> str:
    """192.0.2.0/24 -> 2.0.192.in-addr.arpa (octet boundaries only)."""
    net = ipaddress.IPv4Network(network)
    if net.prefixlen not in (8, 16, 24):
        raise ValueError(f"{network}: reverse zones need a /8, /16 or /24")
    octets = str(net.network_address).split(".")[: net.prefixlen // 8]
    return ".".join(reversed(octets)) + ".in-addr.arpa"


def _rank(name: str):
    # Host names first, then nsN aliases, then the apex; ties by name.
    return (name == "", bool(_ALIAS.match(name)), name)


def octodns_reverse_zones(records: dict, zone: str, networks: list, ptr_names: dict | None = None,
                          source: str = "") -> list[dict]:
    ptr_names = {str(k): str(v) for k, v in (ptr_names or {}).items()}
    names_by_address: dict[str, list[str]] = {}
    apex_ns = None
    for owner, entry in records.items():
        for record in _entries(entry):
            if record.get("type") == "A":
                for address in _values(record):
                    names_by_address.setdefault(str(address), []).append(owner)
            elif record.get("type") == "NS" and owner == "":
                apex_ns = record

    zones = []
    for network in networks:
        net = ipaddress.IPv4Network(network)
        keep = net.prefixlen // 8
        zone_records: dict = {}
        if apex_ns is not None:
            zone_records[""] = dict(apex_ns)
        for address in sorted(names_by_address, key=lambda a: ipaddress.IPv4Address(a)):
            if ipaddress.IPv4Address(address) not in net:
                continue
            if address in ptr_names:
                target = ptr_names[address]
            else:
                owner = min(names_by_address[address], key=_rank)
                target = (f"{owner}." if owner else "") + f"{zone}."
            label = ".".join(reversed(address.split(".")[keep:]))
            zone_records[label] = {"type": "PTR", "value": target}
        zones.append({
            "name": reverse_name(network),
            "source": f"A records in {source or zone}",
            "records": zone_records,
        })
    return zones


class FilterModule:
    def filters(self):
        return {"octodns_reverse_zones": octodns_reverse_zones}
