"""Pin a rebuilt VM's new SSH host key, and open the pull request for it (scripts/host-key-repin).

  host-key-repin HOST [--node NODE] [--vmid VMID] [--type ed25519 ...] [--branch-prefix P] [--dry-run]

The one step after a rebuild. A rebuilt VM makes a new SSH host key
(docs/architecture-specification.md), so tools that check the pin refuse it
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

In the operator's toolbox it shows the change and asks first. Then it does step 3 with a
token of its own, made for this run from the coordinator's App and revoked at its end
(scripts/github_steps.py); the commit is the App's, and the text says that the operator
ran it. On an agent host it runs outside the toolbox, with the agent's own App and
identity, and asks nothing: an agent's session has nobody at its terminal, and the held
pull request is where its change is looked at. --dry-run stops before the push and shows
the change. Nothing is opened when the key is already pinned.

Outside the toolbox it needs the standard library only: it runs with the host's python3.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

from checkout_paths import CORE, require_live  # noqa: E402
from pve_guest import apply_known_hosts  # noqa: E402

KNOWN_HOSTS = Path("metadata/config/private/ssh/known_hosts")


class RepinError(RuntimeError):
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


def main(argv: list[str], run: Callable = subprocess.run, config: Path | None = None,
         core: Path = CORE, environ=os.environ, out=print, err=None, stamp: str | None = None) -> int:
    err = err or (lambda message: print(message, file=sys.stderr))
    args = parse_args(argv)
    steps = None
    if environ.get("GRUMPYLAB_TOOLBOX") == "1":
        import github_steps as steps

        if args.branch_prefix != "host-key/":
            err("in the toolbox the branch is always host-key/...; --branch-prefix is for an agent's own run")
            return 2
    author: dict[str, str] = {}

    def git(*words: str, cwd: Path | None = None) -> str:
        trust = ["-c", f"safe.directory={cwd}"] if steps else []
        options = {"env": {**environ, **author}} if author else {}
        result = run(["git", *trust, *words], cwd=cwd, capture_output=True, text=True, check=False, **options)
        if result.returncode != 0:
            raise RepinError(f"git {' '.join(words)} failed: {result.stderr.strip()}")
        return result.stdout

    worktree = None
    try:
        config = config or require_live()
        if steps:
            repository = steps.repository_of(config, steps.coordinator.app_settings()["org"])
            author = steps.identity()
        read = run([*([] if steps else [str(core / "scripts/toolbox")]), "make", "-s", "pve-host-key",
                    f"HOST_KEY_ARGS={read_args(args)}"],
                   cwd=core, capture_output=True, text=True, check=False)
        if read.stderr:
            err(read.stderr.rstrip())
        if read.returncode != 0:
            raise RepinError("reading the key through the guest agent failed")
        data = parse_read(read.stdout)
        names, keys = data["names"], [item["key"] for item in data["keys"]]

        short = args.host.split(".")[0].lower()
        branch = f"{args.branch_prefix}{short}-{stamp or time.strftime('%Y%m%d-%H%M%S', time.gmtime())}"
        if steps:
            steps.fetch_configuration(config)
        else:
            git("fetch", "origin", "main", cwd=config)
        worktree = Path(tempfile.mkdtemp(prefix=f"host-key-repin-{short}-"))
        worktree.rmdir()
        # In the toolbox the branch is made on GitHub only, so none stays behind here.
        git("worktree", "add", *(["--detach"] if steps else ["-b", branch]), str(worktree), "origin/main", cwd=config)
        if steps and steps.linked(worktree, str(KNOWN_HOSTS)):
            raise RepinError(f"{KNOWN_HOSTS} is a link on GitHub's main, or lies behind one; it has to be a plain file")

        plan = apply_known_hosts(worktree / KNOWN_HOSTS, names, keys, replace=True)
        if not plan.add:
            out(f"{args.host}: already pinned, nothing to open")
            git("worktree", "remove", "--force", str(worktree), cwd=config)
            if not steps:
                git("branch", "-D", branch, cwd=config)
            worktree = None
            return 0

        title, body = pr_text(data, names)
        git("add", str(KNOWN_HOSTS), cwd=worktree)
        git("commit", "-m", f"Pin {args.host}'s new SSH host key after its rebuild",
            "-m", f"Read through the guest agent of {data['node']}/{data['vmid']}.", cwd=worktree)
        if args.dry_run:
            out(git("show", "--stat", "--patch", "HEAD", cwd=worktree).rstrip())
            out("dry run: nothing was pushed" if steps else
                f"dry run: branch {branch} not pushed; remove it with: git -C {config} branch -D {branch}")
            return 0
        if steps:
            steps.confirm(git("show", "--no-color", "--format=%s%n%n%b", "HEAD", cwd=worktree).rstrip(), repository)
            out(steps.propose(worktree, repository, branch, title, steps.signed(body, f"make host-key-repin REPIN_HOST={args.host}")))
            return 0
        git("push", "-u", "origin", branch, cwd=worktree)
        opened = run(["gh", "pr", "create", "--draft", "--label", "hold", "--base", "main", "--head", branch,
                      "--title", title, "--body", body], cwd=worktree, capture_output=True, text=True, check=False)
        if opened.returncode != 0:
            raise RepinError(f"branch {branch} is pushed, but gh pr create failed: {opened.stderr.strip()}")
        out(opened.stdout.strip())
        return 0
    except (RepinError, *([steps.CoordinatorError] if steps else [])) as exc:
        err(str(exc))
        return 1
    except SystemExit as exc:  # checkout_paths' ConfigError
        err(str(exc))
        return 1
    finally:
        if worktree is not None and worktree.exists():
            trust = ["-c", f"safe.directory={config}"] if steps else []
            run(["git", *trust, "worktree", "remove", "--force", str(worktree)], cwd=config, check=False)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
