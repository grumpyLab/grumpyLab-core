"""Propose an automation host's own key for Ansible's login (scripts/automation-host-key).

  automation-host-key HOST [--branch-prefix P] [--dry-run]

The one step after an automation host's first converge, and after each rebuild. The host has made the key
itself (role playbook_runner); its private half never leaves it.

1. The public half is read as agent-ro, over SSH with the host's own key checked against the pinned one:
   `scripts/toolbox make automation-host-key-read`. A rebuilt host is pinned again first (scripts/host-key-repin).
2. The key for Ansible's login goes into the configuration's list of extra keys, with the host's address from the
   inventory, on a new branch with a pull request on hold (scripts/held_change.py). It takes the place of the
   host's older entry, so the old key is revoked with the same merge. Until the merge, and then until each
   host's next converge, no host accepts the new key.

--dry-run stops before the push and shows the change. Outside the toolbox it needs the standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

from checkout_paths import CORE  # noqa: E402
import held_change  # noqa: E402

LIST = Path("metadata/config/private/ansible-login-keys.yaml")
HOST = re.compile(r"[a-z0-9][a-z0-9.-]*")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="automation-host-key", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("host", help="the host's name in the inventory group automation_hosts")
    parser.add_argument("--branch-prefix", default=HostKey.prefix, help=f"the new branch's prefix, such as an agent's (default: {HostKey.prefix})")
    parser.add_argument("--dry-run", action="store_true", help="stop before the push and show the change")
    args = parser.parse_args(argv)
    if not HOST.fullmatch(args.host):  # it goes into a make command
        parser.error("the host's name has small letters, digits, dots and hyphens only")
    return args


class HostKey(held_change.Change):
    name, prefix, file = "automation-host-key", "automation-key/", LIST

    def __init__(self, host: str):
        super().__init__(host)
        self.data: dict = {}

    @property
    def command(self) -> str:
        return f"make automation-host-key AUTOMATION_HOST={self.host}"

    def read_after_fetch(self, make: Callable[..., str]) -> None:
        output = make("automation-host-key-read", f"AUTOMATION_HOST={self.host}")
        found = [line for line in output.splitlines() if line.startswith("{")]
        if not found:
            raise held_change.ChangeError("automation-host-key-read printed nothing; see its messages above")
        self.data = json.loads(found[-1])

    def write(self, path: Path) -> bool:
        if self.data["changed"]:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(self.data["text"])
        return self.data["changed"]

    def unchanged(self) -> str:
        return f"{self.host}: its key for Ansible's login is in the list already, nothing to open"

    def commit(self) -> list[str]:
        return [f"{self.data['name']}'s own key for Ansible's login" + (", in the place of its older one" if self.data["old"] else ""),
                "Made on that host, and read there as agent-ro."]

    def text(self) -> tuple[str, str]:
        data = self.data
        old = "\n".join(f"- `{entry['fingerprint']}`, from {entry['address']}" for entry in data["old"]) or "- none (first key)"
        body = (
            f"Waits for a reviewer to compare the fingerprint with the host's console; the reviewer takes the hold off.\n\n"
            f"`{data['host']}` made a key of its own for Ansible's login. Its private half never leaves the host. "
            f"`make automation-host-key` read the public half there as `agent-ro`, with the host's pinned SSH key.\n\n"
            f"**New:** `{data['fingerprint']}`, accepted from {data['address']} only\n\n**Replaced:**\n{old}\n\n"
            f"**Check before merging:** on the host's console, `ssh-keygen -lf /usr/local/share/playbook-runner/ansible-login.pub` "
            f"shows the new fingerprint.\n\n"
            f"**After the merge:** a host accepts the new key, and no longer the replaced one, from its next `make base-converge` on.\n")
        return f"HOLD until reviewed: {data['name']}'s own key for Ansible's login", body


def main(argv: list[str], run: Callable = subprocess.run, config: Path | None = None,
         core: Path = CORE, environ=os.environ, out=print, err=None, stamp: str | None = None) -> int:
    args = parse_args(argv)
    return held_change.propose(HostKey(args.host), branch_prefix=args.branch_prefix, dry_run=args.dry_run, run=run, config=config,
                               core=core, environ=environ, out=out, err=err, stamp=stamp)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
