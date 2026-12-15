"""Read-only Proxmox API reads as the Tier 1 identity (scripts/pve-read).

  pve-read NODE PATH [--param KEY=VALUE ...]

Sends one GET to NODE's API with the node's agent-ro token
(metadata/config/private/proxmox-access.yaml; the secret comes only from
AGENT_RO_TOKEN_SECRET_<NODE>) and prints the response data as JSON. It is
the API form of `pvesh get`, for example:

  pve-read node02 /nodes/node02/qemu
  pve-read node01 /cluster/resources --param type=vm
  pve-read node03 /access/permissions

This tool only reads: it has no write method, and the token holds only
PVEAuditor (docs/technical-specification.md#tier-1-proxmox-identity).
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
    parser.add_argument("--param", action="append", default=[], metavar="KEY=VALUE", help="query parameter")
    return parser.parse_args(argv)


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
    out(json.dumps(data, indent=2, sort_keys=True))
    return 0
