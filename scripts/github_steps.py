#!/usr/bin/env python3
"""The operator's GitHub steps, in the toolbox: each a fixed list of actions with a token of its own.

  github_steps.py fetch     main of the core and of the configuration, as GitHub has them now; prints
                            both commits and changes no file (make github-fetch)
  github_steps.py update    the same, and brings both checkouts forward to it (make github-update)
  github_steps.py pins      the configuration's changed pins (SSH host keys, API CAs) on a new branch, with a
                            pull request on hold; asks first (make pins-pr)

The token comes from scripts/command_token.py and ends with the step. The core is public and
gets none. Only `pins`, and scripts/host-key-repin through `propose`, ask for one that may
write. What they do with it is written here and nowhere else: push one new branch, open one
pull request on hold. Nothing here merges, or pushes to main; in a private repository
without branch rules GitHub would allow the token both
(docs/access-specification.md#github-from-the-toolbox).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

import command_token  # noqa: E402
from checkout_paths import path as config_path, require_live, tree  # noqa: E402
import coordinator_github as coordinator  # noqa: E402
from coordinator_github import CoordinatorError  # noqa: E402
from typed_confirmation import ask  # noqa: E402

KNOWN_HOSTS = "metadata/config/private/ssh/known_hosts"
CA_FOLDER = "metadata/config/private/proxmox/ca"
PINS = re.compile(rf"{re.escape(KNOWN_HOSTS)}|{re.escape(CA_FOLDER)}/[A-Za-z0-9_-]+\.pem")
IDENTITIES = "metadata/config/private/commit-identity.yaml"
# The only branches a step may push: never main, whatever a host is called.
BRANCH = re.compile(r"(?:host-key|pins)/[a-z0-9][a-z0-9-]*")


def git(folder: Path, *words: str, **options) -> str:
    """Git in a checkout that another user may own (the toolbox runs as root). Never with a token."""
    result = subprocess.run(["git", "-c", f"safe.directory={folder}", "-C", str(folder), *words],
                 capture_output=True, text=True, **options)
    if result.returncode != 0:
        raise CoordinatorError(f"git {words[0]} in {folder}: {result.stderr.strip()[:300]}")
    return result.stdout.rstrip("\n")


def repository_of(folder: Path, org: str) -> str:
    """The name of the organization's repository that a checkout came from."""
    url = git(folder, "config", "--get", "remote.origin.url")
    found = re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+)/([\w.-]+?)(?:\.git)?/?", url)
    if not found or found[1].lower() != org.lower():
        raise CoordinatorError(f"{folder}: origin is not a repository of {org} on GitHub")
    return found[2]


def checkouts() -> list[tuple[str, Path]]:
    """The core, and the configuration when it is a checkout of its own."""
    root = tree()
    found = [("CORE_MAIN", Path(root.core))]
    if Path(root.config).resolve() != Path(root.core).resolve():
        found.append(("CONFIG_MAIN", Path(root.config)))
    return found


def fetch_configuration(folder: Path) -> str:
    with command_token.command_token(repository_of(folder, coordinator.app_settings()["org"]), command_token.READ) as github:
        return github.fetch_main(folder)


def fetch_both() -> dict[str, tuple[Path, str]]:
    org = coordinator.app_settings()["org"]
    found = {}
    for name, folder in checkouts():
        if name == "CORE_MAIN":
            with command_token.without_token(f"{org}/{repository_of(folder, org)}") as github:
                found[name] = (folder, github.fetch_main(folder))
        else:
            found[name] = (folder, fetch_configuration(folder))
    return found


def changed_files(folder: Path) -> list[str]:
    """Every changed file, and new ones among the pins, which Git doesn't know yet."""
    changed = git(folder, "diff", "--name-only", "HEAD").splitlines()
    new = git(folder, "ls-files", "--others", "--exclude-standard", "--", CA_FOLDER, KNOWN_HOSTS).splitlines()
    return sorted({*changed, *new})


def text_at(folder: Path, commit: str, name: str) -> bytes | None:
    result = subprocess.run(["git", "-c", f"safe.directory={folder}", "-C", str(folder), "show", f"{commit}:{name}"],
                            capture_output=True)
    return result.stdout if result.returncode == 0 else None


def bring_forward(folder: Path, main: str) -> str:
    """A clean main, moved to GitHub's. Anything else is left alone, and said."""
    branch = git(folder, "rev-parse", "--abbrev-ref", "HEAD")
    if branch != "main":
        raise CoordinatorError(f"{folder} is on {branch}, not main; nothing was touched")
    # Pins that a merged pull request has meanwhile brought to main are no local change any more.
    merged = [name for name in changed_files(folder)
              if PINS.fullmatch(name) and (folder / name).is_file() and (folder / name).read_bytes() == text_at(folder, main, name)]
    others = sorted(set(changed_files(folder)) - set(merged))
    if others:
        raise CoordinatorError(f"{folder} has local changes, so nothing was touched: {', '.join(others[:5])}")
    if git(folder, "rev-list", "--count", f"{main}..HEAD") != "0":
        raise CoordinatorError(f"{folder} has commits that aren't on GitHub; nothing was touched")
    for name in merged:
        if text_at(folder, "HEAD", name) is None:
            (folder / name).unlink()
        else:
            git(folder, "checkout", "--quiet", "HEAD", "--", name)
    before = git(folder, "rev-parse", "HEAD")
    git(folder, "-c", f"core.hooksPath={os.devnull}", "merge", "--quiet", "--ff-only", main)
    return "up to date" if before == main else f"from {before[:7]}"


def identity() -> dict[str, str]:
    """The App as author and committer, with its address from the installation's list."""
    import yaml

    app = coordinator.app_settings()["app"]
    try:
        people = yaml.safe_load(config_path(IDENTITIES).read_text())["identities"]["agents"]
    except (OSError, yaml.YAMLError, KeyError, TypeError) as exc:
        raise CoordinatorError(f"cannot read the agents in {IDENTITIES}: {type(exc).__name__}") from None
    address = re.compile(rf"([^<>]+) <(\d+\+{re.escape(app)}\[bot\]@users\.noreply\.github\.com)>")
    found = next((match for person in people if (match := address.fullmatch(str(person)))), None)
    if not found:
        raise CoordinatorError(f"{IDENTITIES} has no address of the App {app} (<bot id>+{app}[bot]@users.noreply.github.com)")
    return {"GIT_AUTHOR_NAME": found[1], "GIT_AUTHOR_EMAIL": found[2],
            "GIT_COMMITTER_NAME": found[1], "GIT_COMMITTER_EMAIL": found[2]}


def propose(worktree: Path, repository: str, branch: str, title: str, body: str) -> str:
    """Push the worktree's commit as one new branch and open one pull request on hold; its address."""
    if not BRANCH.fullmatch(branch):
        raise CoordinatorError(f"no branch that a step may push: {branch!r}")

    def api(github, address: str, fields: dict) -> dict:
        result = github.gh(["api", address, "--input", "-"], json.dumps(fields))
        if result.returncode != 0:
            raise CoordinatorError(f"branch {branch} is pushed, but GitHub refused {address}: {result.stderr.strip()[:300]}")
        answer = json.loads(result.stdout)
        return answer if isinstance(answer, dict) else {}

    with command_token.command_token(repository, command_token.WRITE) as github:
        github.push_new(worktree, branch)
        opened = api(github, f"repos/{github.repository}/pulls",
                     {"title": title, "body": body, "head": branch, "base": "main", "draft": True})
        api(github, f"repos/{github.repository}/issues/{opened['number']}/labels", {"labels": ["hold"]})
    return str(opened["html_url"])


def signed(body: str, command: str) -> str:
    """Whose pull request it is: GitHub shows the App, the operator ran the command."""
    return f"{body.rstrip()}\n\nOpened by `{command}`, which the operator ran in the toolbox.\n"


def pins(environ=os.environ) -> int:
    config = Path(require_live())
    repository = repository_of(config, coordinator.app_settings()["org"])
    names = [name for name in changed_files(config) if PINS.fullmatch(name)]
    if not names:
        print("pins-pr: no pin has changed in the configuration's checkout")
        return 0
    author = identity()
    main = fetch_configuration(config)
    branch = f"pins/{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}"
    with tempfile.TemporaryDirectory(prefix="pins-pr-") as folder:
        worktree = Path(folder) / "configuration"
        git(config, "worktree", "add", "--quiet", "--detach", str(worktree), main)
        try:
            base = git(config, "merge-base", "HEAD", main)
            for name in names:
                if text_at(config, base, name) != text_at(config, main, name):
                    raise CoordinatorError(f"{name} has changed on GitHub since this checkout's main: "
                                           "bring the checkout forward first, then put the pin in again")
                (worktree / name).parent.mkdir(parents=True, exist_ok=True)
                (worktree / name).write_bytes((config / name).read_bytes())
            git(worktree, "add", "--", *names)
            if not git(worktree, "diff", "--cached", "--name-only"):
                print("pins-pr: GitHub's main has these pins already; make github-update brings the checkout forward")
                return 0
            print(git(worktree, "--no-pager", "diff", "--cached", "--no-color"))
            if (ask(f"\nType 'open' to open a pull request on hold with this change in {repository}: ") or "").strip() != "open":
                raise CoordinatorError("not confirmed; nothing was pushed")
            git(worktree, "-c", f"core.hooksPath={os.devnull}", "commit", "--quiet", "-m", "Pin new host keys or API CAs",
                env={**environ, **author})
            listed = "\n".join(f"- `{name}`" for name in names)
            print(propose(worktree, repository, branch, "HOLD until reviewed: new pins",
                          signed(f"New pins from the operator's checkout:\n\n{listed}\n\n**Check before merging:** compare each "
                                 "fingerprint with the host's own console.", "make pins-pr")))
        finally:
            subprocess.run(["git", "-c", f"safe.directory={config}", "-C", str(config), "worktree", "remove", "--force", str(worktree)],
                           capture_output=True)
    return 0


def main(argv: list[str]) -> int:
    try:
        if os.environ.get("GRUMPYLAB_TOOLBOX") != "1":
            raise CoordinatorError("this runs in the toolbox: put scripts/toolbox in front of the make command")
        if argv in (["fetch"], ["update"]):
            found = fetch_both()
            for name, (folder, commit) in found.items():
                print(f"{name}={commit}")
            if argv == ["update"]:
                for folder, commit in found.values():
                    print(f"{folder}: main at {commit[:7]}, {bring_forward(folder, commit)}")
            return 0
        if argv == ["pins"]:
            return pins()
    except CoordinatorError as exc:
        print(f"github_steps: {exc}", file=sys.stderr)
        return 1
    print("usage: github_steps.py fetch | update | pins", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
