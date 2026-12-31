"""Pin a rebuilt VM's new SSH host key, and open the pull request for it (scripts/host-key-repin).

  host-key-repin HOST [--node NODE] [--vmid VMID] [--type ed25519 ...] [--branch-prefix P] [--dry-run]

The one step after a rebuild. A rebuilt VM makes a new SSH host key
(docs/specifications/architecture-specification.md), so tools that check the pin refuse it
until the configuration's metadata/config/private/ssh/known_hosts is updated.

1. The key is read through the hypervisor's guest agent, over the TLS-pinned
   API, by `scripts/toolbox make pve-host-key HOST_KEY_ARGS='HOST --json'`:
   never from the network.
2. The pin is written in a temporary worktree of the configuration at
   origin/main, replacing the old key for the same names, and committed on a
   new branch with the caller's Git identity.
3. The branch is pushed and a draft pull request on hold is opened. Its text
   shows the old and new fingerprints, so a reviewer can compare them with the
   console before the merge.

In the operator's toolbox it shows the change and asks first; on an agent host it runs outside
the toolbox, with the agent's own App and identity, and asks nothing (scripts/held_change.py,
which does steps 2 and 3). --dry-run stops before the push and shows the change. Nothing is
opened when the key is already pinned.

Outside the toolbox it needs the standard library only: it runs with the host's python3.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

from checkout_paths import CORE  # noqa: E402
import held_change  # noqa: E402
from pve_guest import apply_known_hosts  # noqa: E402

KNOWN_HOSTS = Path("metadata/config/private/ssh/known_hosts")


class RepinError(held_change.ChangeError):
    pass


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="host-key-repin", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("host")
    parser.add_argument("--node")
    parser.add_argument("--vmid", type=int)
    parser.add_argument("--type", dest="types", action="append")
    parser.add_argument("--branch-prefix", default="host-key/",
                        help="the new branch's prefix, such as an agent's (default: host-key/)")
    parser.add_argument("--dry-run", action="store_true", help="stop before the push and show the change")
    return parser.parse_args(argv)


def read_args(args: argparse.Namespace) -> str:
    """HOST_KEY_ARGS for pve-host-key's read."""
    words = [args.host, "--json"]
    if args.node:
        words += ["--node", args.node]
    if args.vmid is not None:
        words += ["--vmid", str(args.vmid)]
    for key_type in args.types or []:
        words += ["--type", key_type]
    return " ".join(words)


def parse_read(output: str) -> dict:
    """The JSON object pve-host-key printed, among make's and the toolbox's lines."""
    for line in reversed(output.splitlines()):
        if line.startswith("{"):
            data = json.loads(line)
            if data.get("names") and data.get("keys"):
                return data
    raise RepinError("pve-host-key printed no key; see its messages above")


def pr_text(data: dict, names: list[str]) -> tuple[str, str]:
    host = data["host"]
    title = f"HOLD until reviewed: pin {host}'s new SSH host key after its rebuild"
    new = "\n".join(f"- {item['key'].split()[0]} `{item['fingerprint']}`" for item in data["keys"])
    old = "\n".join(f"- `{fingerprint}`" for fingerprint in data["pinned"]) or "- none (first pin)"
    body = (
        f"Waits for a reviewer to compare the new fingerprint with the VM's console; the reviewer takes the hold off.\n\n"
        f"`{host}` was rebuilt, so it made a new SSH host key. "
        f"`make host-key-repin` read it through the guest agent of {data['node']}/{data['vmid']}, "
        f"over the TLS-pinned API, and pinned it in `{KNOWN_HOSTS}` for: {', '.join(names)}.\n\n"
        f"**New:**\n{new}\n\n**Replaced:**\n{old}\n\n"
        f"**Check before merging:** on the VM's console, `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` "
        f"shows the new fingerprint.\n"
    )
    return title, body


class Repin(held_change.Change):
    name, prefix, file = "host-key-repin", "host-key/", KNOWN_HOSTS

    def __init__(self, args: argparse.Namespace):
        super().__init__(args.host)
        self.args = args
        self.data: dict = {}

    @property
    def command(self) -> str:
        return f"make host-key-repin REPIN_HOST={self.host}"

    def read(self, make: Callable[..., str]) -> None:
        self.data = parse_read(make("pve-host-key", f"HOST_KEY_ARGS={read_args(self.args)}"))

    def write(self, path: Path) -> bool:
        return bool(apply_known_hosts(path, self.data["names"], [item["key"] for item in self.data["keys"]], replace=True).add)

    def unchanged(self) -> str:
        return f"{self.host}: already pinned, nothing to open"

    def commit(self) -> list[str]:
        return [f"Pin {self.host}'s new SSH host key after its rebuild",
                f"Read through the guest agent of {self.data['node']}/{self.data['vmid']}."]

    def text(self) -> tuple[str, str]:
        return pr_text(self.data, self.data["names"])


def main(argv: list[str], run: Callable = subprocess.run, config: Path | None = None,
         core: Path = CORE, environ=os.environ, out=print, err=None, stamp: str | None = None) -> int:
    args = parse_args(argv)
    return held_change.propose(Repin(args), branch_prefix=args.branch_prefix, dry_run=args.dry_run, run=run, config=config,
                               core=core, environ=environ, out=out, err=err, stamp=stamp)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
