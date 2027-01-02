#!/usr/bin/env python3
"""Check offline what a configuration says about the storage appliance's shares (hosts/storage/nfs-server.yaml, role synology).

The two shares of the pod layout (podman_pod_shares) have rules of their own (docs/specifications/technical-specification.md#the-pod-layout),
where synology_shares describes them. `validate(root)` returns the errors. `make config-check` runs this.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

import yaml

from checkout_paths import tree, yaml_problem
from operators_config import inventory

CORE = Path(__file__).resolve().parents[1]
STORAGE = "hosts/storage/nfs-server.yaml"
PODMAN = "metadata/config/private/podman/services.yaml"
HOSTS = "hosts/podman/hosts.yaml"
MODULE = CORE / "orchestration/ansible/plugins/modules/synology_shares.py"
FILTERS = CORE / "orchestration/ansible/roles/synology/filter_plugins"


def _module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


rules, service, exports = _module("synology_shares", MODULE), _module("nfs_service", FILTERS / "nfs_service.py"), _module("nfs_exports", FILTERS / "nfs_exports.py")


def _load(root, name: str) -> dict:
    path = root / name
    data = yaml.safe_load(path.read_text()) if path.is_file() else {}
    return data if isinstance(data, dict) else {}


def pod_share_errors(root, shares: list) -> list[str]:
    """What the pod layout asks of its two shares. Who may use them follows from the Podman hosts."""
    pods, described = _load(root, PODMAN).get("podman_pod_shares") or {}, {f"{share['volume']}/{share['name']}": share for share in shares}
    errors = exports.pod_share_problems(shares, pods, _load(root, HOSTS).get("podman_hosts"), sorted(inventory(root).get("podman_hosts", set())))
    pod = pods.get("scratch")
    share = described.get(str(pod.get("export")) if isinstance(pod, dict) else "")
    if share:  # else it is made by hand, or on another kind of storage
        where = f"share {share['name']}, the containers' scratch"
        if not {"quota_gb", "no_quota"} & set(share):
            errors.append(f"{where}: it has quota_gb, or no_quota with the reason why its volume can't have one")
        if "quota_gb" in share and share["quota_gb"] != pod.get("max_gb"):
            errors.append(f"{where}: its quota is {share['quota_gb']} GB, and max_gb in {PODMAN} is {pod.get('max_gb')}")
    return errors


def validate(root) -> list[str]:
    data = _load(root, STORAGE)
    shares = data.get("synology_shares") or []
    if errors := rules.share_errors(shares) + [f"synology_nfs_exports, {error}" for error in exports.nfs_rights_errors(data.get("synology_nfs_exports"))] + service.nfs_service_errors(data.get("nfs_service")):
        return errors
    listed = {exports.one_form(entry.get("path")) for entry in data.get("synology_nfs_exports") or []}
    return [f"share {share['name']}: it is in synology_nfs_exports too; describe it once, in synology_shares"
            for share in shares if exports.one_form(f"{share['volume']}/{share['name']}") in listed] + pod_share_errors(root, shares)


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
