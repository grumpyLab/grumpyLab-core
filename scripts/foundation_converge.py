#!/usr/bin/env python3
"""Converge the foundational services that the configuration lists, in its order.

  make foundation-converge [ANSIBLE_CHECK=1]

The configuration names the services in metadata/config/private/foundation.yaml:

  foundation_services: [dns, dhcp, identity]

Each runs through its own make target, with its pinned playbook, its own hosts
(inventory groups) and its own secrets; ANSIBLE_CHECK=1 reaches each of them,
because make hands its command-line variables to the make this starts. The run
stops at the first service that fails. A service the configuration doesn't list
doesn't run; a name the core doesn't know is refused before anything runs.
Tier 3 on live hosts, as each service's own converge.
"""

from __future__ import annotations

import subprocess
import sys
from typing import Callable

import yaml

from checkout_paths import path

FILE = "metadata/config/private/foundation.yaml"
KEY = "foundation_services"
# The services the core knows, by role, and the make target that converges each.
SERVICES = {
    "dns": "dns-server-converge",
    "dhcp": "dhcp-server-converge",
    "identity": "identity-server-converge",
}


class FoundationError(ValueError):
    pass


def listed(data: object) -> list[str]:
    """The configured services, checked: a list of known names, each once."""
    names = (data or {}).get(KEY) if isinstance(data, dict) else None
    if names is None:
        return []
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise FoundationError(f"{KEY} must be a list of service names")
    unknown = [n for n in names if n not in SERVICES]
    if unknown:
        raise FoundationError(f"unknown service {', '.join(unknown)}; the core knows {', '.join(SERVICES)}")
    if len(set(names)) != len(names):
        raise FoundationError(f"{KEY} names a service twice")
    return names


def converge(names: list[str], run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> int:
    for name in names:
        target = SERVICES[name]
        print(f"== {name}: make {target}", flush=True)
        status = run(["make", "--no-print-directory", target]).returncode
        if status != 0:
            print(f"foundation-converge: {name} failed (exit {status}); the services after it didn't run",
                  file=sys.stderr)
            return status
    print(f"foundation-converge: {', '.join(names) or 'no service'} done")
    return 0


def main(argv: list[str], run=subprocess.run) -> int:
    if argv:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        file = path(FILE)
        names = listed(yaml.safe_load(file.read_text())) if file.is_file() else []
        if not names:
            print(f"foundation-converge: the configuration lists no foundational service ({FILE})")
            return 0
        return converge(names, run)
    except (FoundationError, OSError, yaml.YAMLError) as exc:
        print(f"foundation-converge: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
