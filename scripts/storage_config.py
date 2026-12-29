#!/usr/bin/env python3
"""Check offline what a configuration says about the storage appliance's shares (hosts/storage/nfs-server.yaml, role synology).

`validate(root)` returns the errors. `make config-check` runs this.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

import yaml

from checkout_paths import tree, yaml_problem

CORE = Path(__file__).resolve().parents[1]
STORAGE = "hosts/storage/nfs-server.yaml"
MODULE = CORE / "orchestration/ansible/plugins/modules/synology_shares.py"

spec = importlib.util.spec_from_file_location("synology_shares", MODULE)
rules = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rules)


def validate(root) -> list[str]:
    path = root / STORAGE
    data = yaml.safe_load(path.read_text()) if path.is_file() else {}
    shares = (data or {}).get("synology_shares") or []
    if errors := rules.share_errors(shares):
        return errors
    listed = {str(entry.get("path")).lower() for entry in data.get("synology_nfs_exports") or []}
    return [f"share {share['name']}: it is in synology_nfs_exports too; describe it once, in synology_shares"
            for share in shares if f"{share['volume']}/{share['name']}".lower() in listed]


def main() -> int:
    try:
        errors = validate(tree())
    except yaml.YAMLError as error:
        errors = [f"{STORAGE} is {yaml_problem(error)}"]
    for error in errors:
        print(f"storage: {error}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
