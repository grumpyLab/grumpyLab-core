#!/usr/bin/env python3
"""Compare each zone's serial on every private DNS server, those that this configuration doesn't manage too.

  make dns-serials             one look
  make dns-serials WAIT=30     looks again for up to 30 seconds until they are equal: whether NOTIFY works

The servers are the DNS hosts of hosts/infra, each at its service addresses or else its own, and the
`outside_secondaries` of dns-server.yaml. The zones are the ones of dns-server.yaml, the reverse ones included. Each
server is asked for each zone's SOA record, without a login and without a secret. It changes nothing.

Exit codes: 0 every serial is equal, 1 one differs or a server doesn't answer as it should, 2 it can't be asked.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import time
from typing import Callable

import dns.exception
import dns.flags
import dns.message
import dns.query
import dns.rcode
import dns.rdatatype
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "orchestration/ansible/playbooks/filter_plugins"))
import checkout_paths  # noqa: E402
import dns_reverse  # noqa: E402
import dns_server_config as dsc  # noqa: E402

ROLES = {"dns-primary", "dns-secondary"}
TIMEOUT = 3.0  # seconds for one question
TRIES = 2
PAUSE = 2.0  # between two looks, with --wait


class Unknown(Exception):
    """The configuration names no servers or no zones to compare."""


def servers(root) -> list[tuple[str, str]]:
    """(name, address) of every DNS server: the managed ones in their order, then the outside ones."""
    found = []
    for machine in dsc.load_machines(root):
        if ROLES & set(machine.get("roles") or []):
            found += [(str(machine["name"]), str(address)) for address in machine.get("service_addresses") or [machine["address"]]]
    data = yaml.safe_load((root / dsc.CONFIG).read_text()) or {}
    return found + [(str(entry["name"]), str(entry["address"])) for entry in data.get("outside_secondaries") or []]


def zones(root) -> list[str]:
    data = yaml.safe_load((root / dsc.CONFIG).read_text()) or {}
    reverse = (data.get("reverse_zones") or {}).get("networks") or []
    return [zone["name"] for zone in data.get("zones") or []] + [dns_reverse.reverse_name(network) for network in reverse]


def serial_at(address: str, zone: str, port: int = 53) -> int | str:
    """The zone's serial at this server, or what is wrong with its answer."""
    query = dns.message.make_query(zone, dns.rdatatype.SOA, flags=0)  # not recursive: only what it has itself
    for _ in range(TRIES):
        try:
            answer, _ = dns.query.udp_with_fallback(query, address, timeout=TIMEOUT, port=port)
            break
        except dns.exception.Timeout:
            continue
        except (OSError, dns.exception.DNSException) as exc:
            return f"no usable answer ({type(exc).__name__})"
    else:
        return "no answer"
    if answer.rcode() != dns.rcode.NOERROR:
        return dns.rcode.to_text(answer.rcode())
    found = [record.serial for rrset in answer.answer if rrset.rdtype == dns.rdatatype.SOA and rrset.name == query.question[0].name for record in rrset]
    if len(found) != 1:
        return "no SOA"
    return found[0] if answer.flags & dns.flags.AA else "not authoritative"


def look(where: list[tuple[str, str]], names: list[str], ask: Callable[[str, str], int | str]) -> dict[str, list[int | str]]:
    """Every zone's serial at every server, in the servers' order."""
    with ThreadPoolExecutor(max_workers=16) as pool:
        asked = {zone: [pool.submit(ask, address, zone) for _, address in where] for zone in names}
        return {zone: [one.result() for one in row] for zone, row in asked.items()}


def problems(where: list[tuple[str, str]], seen: dict[str, list[int | str]]) -> list[str]:
    result = []
    for zone, row in seen.items():
        result += [f"{zone}: {name} ({address}): {value}" for (name, address), value in zip(where, row) if isinstance(value, str)]
        serials = {value for value in row if isinstance(value, int)}
        if len(serials) > 1:
            result.append(f"{zone}: different serials: " + ", ".join(f"{name} {value}" for (name, _), value in zip(where, row) if isinstance(value, int)))
    return result


def table(where: list[tuple[str, str]], seen: dict[str, list[int | str]]) -> str:
    rows = [["ZONE", *(name for name, _ in where)], ["", *(address for _, address in where)]]
    rows += [[zone, *map(str, row)] for zone, row in seen.items()]
    widths = [max(len(row[column]) for row in rows) for column in range(len(rows[0]))]
    return "\n".join("  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip() for row in rows)


def compare(root, wait: float, ask: Callable[[str, str], int | str] = serial_at, *, sleep: Callable[[float], None] = time.sleep,
            now: Callable[[], float] = time.monotonic) -> tuple[str, list[str], float]:
    """The table, what is wrong, and how long it took until that; looks again until nothing is wrong or the time is up."""
    where, names = servers(root), zones(root)
    if not where or not names:
        raise Unknown(f"{dsc.CONFIG} and {dsc.VMS.parent} name no DNS server or no zone")
    start = now()
    while True:
        seen = look(where, names, ask)
        wrong, took = problems(where, seen), now() - start
        if not wrong or took + PAUSE > wait:
            return table(where, seen), wrong, took
        sleep(PAUSE)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dns-serials", description=__doc__.splitlines()[0])
    parser.add_argument("--wait", type=float, default=0, metavar="SECONDS", help="look again until the serials are equal, at most this long")
    args = parser.parse_args(argv)
    if not 0 <= args.wait <= 600:
        parser.error("--wait is a number of seconds from 0 to 600")
    root = checkout_paths.tree(ROOT, checkout_paths.require_live())
    try:
        text, wrong, took = compare(root, args.wait)
    except (Unknown, OSError, yaml.YAMLError, KeyError, ValueError) as exc:
        print(f"dns-serials: {exc}", file=sys.stderr)
        return 2
    print(text)
    for line in wrong:
        print(f"dns-serials: {line}", file=sys.stderr)
    if not wrong:
        print("Every serial is equal" + (f", after {took:.0f} s." if args.wait else "."))
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
