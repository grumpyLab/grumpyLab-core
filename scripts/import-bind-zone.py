#!/usr/bin/env python3
from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

import dns.rdatatype
import dns.zone
from natsort import natsorted
import yaml

SUPPORTED_TYPES = {"A", "AAAA", "CNAME", "MX", "NS", "TXT"}
TYPE_ORDER = {"A": 1, "AAAA": 2, "CNAME": 3, "MX": 4, "NS": 5, "TXT": 6}


def fqdn(value: str, origin: str) -> str:
    if value.endswith("."):
        return value
    return f"{value}.{origin}."


def record_to_yaml(rdataset: Any, origin: str) -> dict[str, Any] | None:
    record_type = dns.rdatatype.to_text(rdataset.rdtype)
    if record_type not in SUPPORTED_TYPES:
        return None

    record: dict[str, Any] = {"ttl": rdataset.ttl, "type": record_type}

    if record_type in {"A", "AAAA"}:
        values = [getattr(rdata, "address") for rdata in rdataset]
        if len(values) == 1:
            record["value"] = values[0]
        else:
            record["values"] = values
    elif record_type == "CNAME":
        record["value"] = fqdn(rdataset[0].target.to_text(), origin)
    elif record_type == "MX":
        record["values"] = [
            {
                "exchange": fqdn(rdata.exchange.to_text(), origin),
                "preference": rdata.preference,
            }
            for rdata in rdataset
        ]
    elif record_type == "NS":
        record["values"] = [fqdn(rdata.target.to_text(), origin) for rdata in rdataset]
    elif record_type == "TXT":
        values = ["".join(part.decode() for part in rdata.strings) for rdata in rdataset]
        if len(values) == 1:
            record["value"] = values[0]
        else:
            record["values"] = values

    return record


def import_bind_zone(zone_file: Path, origin: str) -> dict[str, Any]:
    zone = dns.zone.from_file(str(zone_file), origin=origin, relativize=True)
    records: dict[str, Any] = {}

    for name in natsorted(zone.nodes.keys(), key=lambda n: n.to_text()):
        label = name.to_text()
        key = "" if label == "@" else label

        yaml_records = []
        for rdataset in sorted(zone[name].rdatasets, key=lambda r: TYPE_ORDER.get(dns.rdatatype.to_text(r.rdtype), 99)):
            record = record_to_yaml(rdataset, origin)
            if record:
                yaml_records.append(record)

        if not yaml_records:
            continue

        records[key] = yaml_records[0] if len(yaml_records) == 1 else yaml_records

    ordered: dict[str, Any] = {}
    if "" in records:
        ordered[""] = records.pop("")
    for key in natsorted(records.keys()):
        ordered[key] = records[key]
    return ordered


def main() -> int:
    parser = argparse.ArgumentParser(description="Import a BIND zone file into OctoDNS YAML format.")
    parser.add_argument("zone_file", type=Path, help="Path to the BIND zone file")
    parser.add_argument("output_file", type=Path, help="Path to write the OctoDNS YAML file")
    parser.add_argument("--origin", required=True, help="Zone origin without trailing dot, for example lab.example.net")
    args = parser.parse_args()

    imported = import_bind_zone(args.zone_file, args.origin.rstrip("."))
    args.output_file.write_text("---\n" + yaml.safe_dump(imported, sort_keys=False, default_flow_style=False))
    print(f"Wrote {len(imported)} names to {args.output_file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
