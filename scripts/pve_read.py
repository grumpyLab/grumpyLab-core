"""Read-only Proxmox API reads as the Tier 1 identity (scripts/pve-read).

  pve-read NODE PATH [--param KEY=VALUE ...]

Sends one GET to NODE's API with the node's agent-ro token
(metadata/config/private/proxmox-access.yaml; the secret comes only from
AGENT_RO_TOKEN_SECRET_<NODE>) and prints the response data as JSON. It is
the API form of `pvesh get`, for example:

  pve-read node02 /nodes/node02/qemu
  pve-read node01 /cluster/resources --param type=vm
  pve-read node03 /access/permissions

Notes and comments are left out wherever they stand, because people write logins
there: --notes shows them. scripts/pve-notes-check says where a secret stands in them.

This tool only reads: it has no write method, and the token holds only
PVEAuditor (docs/access-specification.md#tier-1-proxmox-identity).
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Callable

from proxmox_config import TIER1_IDENTITY, Config, ConfigError, node_api
from pve_api import ApiError


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="pve-read", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("node", help="outer hypervisor, e.g. node01")
    parser.add_argument("path", help="API path, e.g. /nodes/node01/storage")
    parser.add_argument("--notes", action="store_true", help="show the notes too, which may hold a secret")
    parser.add_argument("--param", action="append", default=[], metavar="KEY=VALUE", help="query parameter")
    return parser.parse_args(argv)


# A machine's, a node's and a snapshot's description; a backup's notes; a backup job's comment and its template for notes.
NOTES = ("description", "notes", "comment", "notes-template")
LEFT_OUT = "(notes left out; --notes shows them)"


def without_notes(data):
    """The answer with every note replaced by the fact that there is one."""
    if isinstance(data, dict):
        # A list of settings, such as a VM's pending ones, names each in `key` and has its text in `value` and `pending`.
        hidden = (*NOTES, "value", "pending") if data.get("key") in NOTES else NOTES
        return {key: LEFT_OUT if key in hidden and value else without_notes(value) for key, value in data.items()}
    return [without_notes(value) for value in data] if isinstance(data, list) else data


def main(argv: list[str], config: Config | None = None, api_factory: Callable | None = None,
         out=print, err=None) -> int:
    err = err or (lambda message: print(message, file=sys.stderr))
    args = parse_args(argv)
    if not args.path.startswith("/") or ".." in args.path.split("/"):
        err("PATH must be an absolute API path such as /nodes/node01/qemu")
        return 2
    params = {}
    for item in args.param:
        key, sep, value = item.partition("=")
        if not sep or not key:
            err(f"--param {item!r}: expected KEY=VALUE")
            return 2
        params[key] = value
    try:
        config = config or Config()
        api = (api_factory or (lambda node: node_api(config, node, TIER1_IDENTITY)))(args.node)
        data = api.get(args.path, params or None)
    except (ConfigError, ApiError, OSError) as exc:
        err(f"pve-read: {exc}")
        return 1
    out(json.dumps(data if args.notes else without_notes(data), indent=2, sort_keys=True))
    return 0
