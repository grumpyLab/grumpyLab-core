#!/usr/bin/env python3
"""Run octoDNS with the DNS update key, read from the DNS primary for this one run.

  dns_update_key.py run COMMAND [ARGUMENT...]

The primary makes and keeps the key (docs/specifications/access-specification.md#the-dns-update-key); there
is no other copy. This reads the key file over Ansible's login and starts COMMAND with the key
in its environment: never in an argument, in a file, or on the screen.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys

import yaml

from checkout_paths import require_live, tree

SECRET = "INTERNAL_DNS_KEY_SECRET"
KEY_FILE = "/etc/bind/keys/update.key"  # bind9_server_key_dir
SETTINGS = "metadata/config/private/dns-server.yaml"
KEY = re.compile(r'^key "(?P<name>[^"]+)" \{\s*algorithm (?P<algorithm>[a-z0-9-]+);\s*secret "(?P<secret>[A-Za-z0-9+/=]+)";\s*\};',
                 re.MULTILINE)


class KeyProblem(Exception):
    """Something to stop for; the message never holds what the primary answered."""


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text()) or {}


def ansible_user(root, environ, host: str) -> str:
    """The login Ansible itself uses for this host: the inventory's, or the default for a host it doesn't have."""
    folder = root / "orchestration/ansible"
    try:
        done = subprocess.run(["ansible-inventory", "-i", str(folder / "inventory.yml"), "--list"], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=120, check=False,
                              env={**environ, "ANSIBLE_CONFIG": str(folder / "ansible.cfg")})
        known = json.loads(done.stdout)["_meta"]["hostvars"] if done.returncode == 0 else None
    except FileNotFoundError:
        raise KeyProblem("ansible-inventory isn't here, and it knows the DNS primary's login; run this in the toolbox") from None
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        raise KeyProblem(f"the inventory was not read ({type(exc).__name__})") from None
    if known is None:
        raise KeyProblem(f"the inventory was not read: {done.stderr.strip()[-300:]}")
    default = load(root / "metadata/config/shared/defaults/hosts.yaml")["host_defaults"]["ansible_user"]
    return known.get(host, {}).get("ansible_user") or default


def login(root, environ) -> list[str]:
    """The ssh command that prints the primary's key file."""
    primaries = [vm for vm in load(root / "hosts/infra/infra-vms.yaml").get("infra_vms") or []
                 if "dns-primary" in (vm.get("roles") or [])]
    if len(primaries) != 1 or not primaries[0].get("address"):
        raise KeyProblem("hosts/infra/infra-vms.yaml needs exactly one dns-primary with an address")
    key = environ.get("ANSIBLE_PRIVATE_KEY_FILE", "")
    if not key or not Path(key).is_file():
        raise KeyProblem("Ansible's login key isn't here, and the DNS update key is read over it: make ansible-keys-prepare")
    user = ansible_user(root, environ, str(primaries[0].get("name", "")))
    known = environ.get("AGENT_KNOWN_HOSTS") or root / "metadata/config/private/ssh/known_hosts"
    options = ["BatchMode=yes", "StrictHostKeyChecking=yes", f'UserKnownHostsFile="{known}"', "GlobalKnownHostsFile=/dev/null",
               "IdentitiesOnly=yes", "ConnectTimeout=10", "LogLevel=ERROR"]
    return ["ssh", "-F", "/dev/null", "-T", "-i", key, *(word for option in options for word in ("-o", option)),
            f"{user}@{primaries[0]['address']}", f"sudo -n cat {KEY_FILE}"]


def secret(root, environ) -> str:
    argv = login(root, environ)
    where = argv[-2].partition("@")[2]
    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise KeyProblem(f"the DNS primary {where} was not read ({type(exc).__name__})") from None
    if done.returncode:
        # ssh's and sudo's own words; cat prints the file on standard output only.
        raise KeyProblem(f"{KEY_FILE} on the DNS primary {where} was not read: {done.stderr.strip()[-300:]}")
    found = KEY.search(done.stdout)
    if not found:
        raise KeyProblem(f"{KEY_FILE} on the DNS primary {where} holds no TSIG key")
    want = ((load(root / SETTINGS).get("profiles") or {}).get("production") or {}).get("update_key") or {}
    if "name" in want and (want["name"], want.get("algorithm")) != (found["name"], found["algorithm"]):
        raise KeyProblem(f"the DNS primary {where} has the key {found['name']} ({found['algorithm']}), and {SETTINGS} names "
                         f"{want['name']} ({want.get('algorithm')})")
    return found["secret"]


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[0] != "run":
        print(__doc__, file=sys.stderr)
        return 2
    require_live()
    try:
        value = secret(tree(), os.environ)
    except KeyProblem as exc:
        print(f"DNS update key: {exc}", file=sys.stderr)
        return 1
    # Also over a value left in .env or the caller's environment: the primary's is the one that works.
    os.execvpe(argv[1], argv[1:], {**os.environ, SECRET: value})


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
