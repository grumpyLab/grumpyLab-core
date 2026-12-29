#!/usr/bin/env python3
"""Check offline what a configuration says about the storage appliance's shares (hosts/storage/nfs-server.yaml, role synology).

The two shares of the pod layout (podman_pod_shares) have rules of their own (docs/technical-specification.md#the-pod-layout),
where synology_shares describes them. `validate(root)` returns the errors. `make config-check` runs this.
"""

from __future__ import annotations

import importlib.util
import ipaddress
from pathlib import Path
import sys

import yaml

import address_plan
from checkout_paths import tree, yaml_problem
from operators_config import inventory

CORE = Path(__file__).resolve().parents[1]
STORAGE = "hosts/storage/nfs-server.yaml"
PODMAN = "metadata/config/private/podman/services.yaml"
HOSTS = "hosts/podman/hosts.yaml"
MODULE = CORE / "orchestration/ansible/plugins/modules/synology_shares.py"

spec = importlib.util.spec_from_file_location("synology_shares", MODULE)
rules = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rules)


def _load(root, name: str) -> dict:
    path = root / name
    data = yaml.safe_load(path.read_text()) if path.is_file() else {}
    return data if isinstance(data, dict) else {}


def host_addresses(root) -> set:
    """Where the container hosts come from at the storage: each one's address there, or its only one."""
    group = inventory(root).get("podman_hosts", set())
    return {ipaddress.IPv4Address(str(host.get("storage_address") or host["address"])) for host in _load(root, HOSTS).get("podman_hosts") or []
            if host.get("name") in group and (host.get("storage_address") or host.get("address"))}


def client_errors(root, client: str) -> list[str]:
    """NFS version 3 believes the account number that a host sends. So nobody but a container host may be behind a client."""
    try:
        network = ipaddress.IPv4Network(client)
    except ValueError:
        return [f"{client} has to be the address of a container host at the storage, or a network of such addresses only"]
    ours = host_addresses(root)
    others = {address: entry["names"] for address, entry in address_plan.fixed_addresses(root)[0].items() if address in network and address not in ours}
    errors = [f"{client} has {address} ({', '.join(sorted(names))}), which is no container host's address at the storage" for address, names in sorted(others.items())]
    return errors or ([] if any(address in network for address in ours) else [f"{client} has no container host's address at the storage ({', '.join(map(str, sorted(ours))) or 'none is known'})"])


def pod_share_errors(root, shares: list) -> list[str]:
    """What the pod layout asks of its two shares."""
    errors, described = [], {f"{share['volume']}/{share['name']}": share for share in shares}
    for place, pod in (_load(root, PODMAN).get("podman_pod_shares") or {}).items():
        share = described.get(str(pod.get("export")) if isinstance(pod, dict) else "")
        if not share:
            continue  # made by hand, or on another kind of storage
        where = f"share {share['name']}, the containers' {place}"
        for rule in share.get("nfs", []):
            if rule["root_is"] == "root":
                errors.append(f"{where}: root of {rule['client']} would keep every right there; root_is is guest")
            if rule.get("confirms_early"):
                errors.append(f"{where}: a write for {rule['client']} would be confirmed before it is stored, and a database would lose it")
            errors += [f"{where}: {error}" for error in client_errors(root, str(rule["client"]))]
        if place == "scratch" and not {"quota_gb", "no_quota"} & set(share):
            errors.append(f"{where}: it has quota_gb, or no_quota with the reason why its volume can't have one")
        if place == "scratch" and "quota_gb" in share and share["quota_gb"] != pod.get("max_gb"):
            errors.append(f"{where}: its quota is {share['quota_gb']} GB, and max_gb in {PODMAN} is {pod.get('max_gb')}")
    return errors


def validate(root) -> list[str]:
    data = _load(root, STORAGE)
    shares = data.get("synology_shares") or []
    if errors := rules.share_errors(shares):
        return errors
    listed = {str(entry.get("path")).lower() for entry in data.get("synology_nfs_exports") or []}
    return [f"share {share['name']}: it is in synology_nfs_exports too; describe it once, in synology_shares"
            for share in shares if f"{share['volume']}/{share['name']}".lower() in listed] + pod_share_errors(root, shares)


def main() -> int:
    try:
        errors = validate(tree())
    except yaml.YAMLError as error:
        errors = [f"a file that it reads is {yaml_problem(error)}"]
    for error in errors:
        print(f"storage: {error}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
