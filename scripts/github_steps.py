#!/usr/bin/env python3
"""The operator's GitHub steps, in the toolbox: each a fixed list of actions with a token of its own.

  github_steps.py fetch     main of the core and of the configuration, as GitHub has them now; prints
                            both commits and changes no file (make github-fetch)
  github_steps.py update    the same, and brings each checkout forward to it. One with local work is left
                            alone and named, and the other one goes on (make github-update)
  github_steps.py pins      the configuration's changed pins (SSH host keys, API CAs) on a new branch, with a
                            pull request on hold; asks first (make pins-pr)

The token comes from scripts/command_token.py and ends with the step. The core is public and
gets none. Only `pins`, and scripts/held_change.py through `propose` (for host-key-repin and
automation-host-key), ask for one that may write, and all of them show the change and ask
before that. What they do with it is written here and nowhere else: push one new branch, open
one pull request on hold. Nothing here merges, or pushes to main; in a private repository
without branch rules GitHub would allow the token both
(docs/specifications/access-specification.md#github-from-the-toolbox).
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
BRANCH = re.compile(r"(?:host-key|automation-key|pins)/[a-z0-9][a-z0-9-]*")


def git_command(words: tuple[str, ...]) -> str:
    """The command in Git's words, after the options that stand before it."""
    rest = iter(words)
    for word in rest:
        if word == "-c":
            next(rest, None)  # its setting
        elif not word.startswith("-"):
            return word
    return ""


def git(folder: Path, *words: str, **options) -> str:
    """Git in a checkout that another user may own (the toolbox runs as root). Never with a token."""
    result = subprocess.run(["git", "-c", f"safe.directory={folder}", "-C", str(folder), *words],
                            capture_output=True, text=True, **options)
    if result.returncode != 0:
        raise CoordinatorError(f"git {git_command(words)} in {folder}: {result.stderr.strip()[:300]}")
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


def fetch(name: str, folder: Path) -> str:
    """origin/main of one of `checkouts`, as GitHub has it now."""
    if name != "CORE_MAIN":
        return fetch_configuration(folder)
    org = coordinator.app_settings()["org"]
    with command_token.without_token(f"{org}/{repository_of(folder, org)}") as github:
        return github.fetch_main(folder)


def changed_files(folder: Path) -> list[str]:
    """Every changed file, and new ones among the pins, which Git doesn't know yet. A renamed one counts under both names."""
    changed = git(folder, "diff", "--name-only", "--no-renames", "HEAD").splitlines()
    new = git(folder, "ls-files", "--others", "--exclude-standard", "--", CA_FOLDER, KNOWN_HOSTS).splitlines()
    return sorted({*changed, *new})


def text_at(folder: Path, commit: str, name: str) -> bytes | None:
    """A file as a commit has it, or as it is staged with an empty commit; None if it isn't there."""
    result = subprocess.run(["git", "-c", f"safe.directory={folder}", "-C", str(folder), "show", f"{commit}:{name}"],
                            capture_output=True)
    return result.stdout if result.returncode == 0 else None


def linked(folder: Path, name: str) -> bool:
    """Whether a file of the checkout is a link, or lies behind one."""
    path = folder / name
    return any(step.is_symlink() for step in (path, *path.parents) if step != folder and folder in step.parents)


def pin_text(folder: Path, name: str) -> bytes | None:
    """The text of a pin in a checkout; None for one that isn't there, or isn't a plain file."""
    path = folder / name
    return path.read_bytes() if not linked(folder, name) and path.is_file() else None


def bring_forward(folder: Path, main: str) -> str:
    """A clean main, moved to GitHub's. Anything else is left alone, and said."""
    branch = git(folder, "rev-parse", "--abbrev-ref", "HEAD")
    if branch != "main":
        raise CoordinatorError(f"{folder} is on {branch}, not main; nothing was touched")

    def merged_meanwhile(name: str) -> bool:
        """A pin that a merged pull request has brought to main: no local change any more, staged or not."""
        text = pin_text(folder, name) if PINS.fullmatch(name) else None
        return (text is not None and text == text_at(folder, main, name)
                and text_at(folder, "", name) in (text, text_at(folder, "HEAD", name)))

    changed = changed_files(folder)
    pins_there = {name: pin_text(folder, name) for name in changed if merged_meanwhile(name)}
    others = [name for name in changed if name not in pins_there]
    if others:
        raise CoordinatorError(f"{folder} has local changes, so nothing was touched: {', '.join(others[:5])}")
    if git(folder, "rev-list", "--count", f"{main}..HEAD") != "0":
        raise CoordinatorError(f"{folder} has commits that aren't on GitHub; nothing was touched")
    before = git(folder, "rev-parse", "HEAD")
    try:
        for name in pins_there:
            # Out of the index first: a staged new file would otherwise count as deleted afterwards.
            git(folder, "reset", "--quiet", "HEAD", "--", name)
            if text_at(folder, "HEAD", name) is None:
                (folder / name).unlink()
            else:
                git(folder, "checkout", "--quiet", "HEAD", "--", name)
        git(folder, "-c", f"core.hooksPath={os.devnull}", "merge", "--quiet", "--ff-only", main)
    except BaseException:
        for name, text in pins_there.items():
            (folder / name).write_bytes(text)
        raise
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


def confirm(change: str, repository: str) -> None:
    """Show what would be pushed, and go on only with the operator's word. Before the token that may write."""
    print(change)
    if (ask(f"\nType 'open' to open a pull request on hold with this change in {repository}: ") or "").strip() != "open":
        raise CoordinatorError("not confirmed; nothing was pushed")


def propose(worktree: Path, repository: str, branch: str, title: str, body: str) -> str:
    """Push the worktree's commit as one new branch and open one pull request on hold; its address."""
    if not BRANCH.fullmatch(branch):
        raise CoordinatorError(f"no branch that a step may push: {branch!r}")

    def api(github, address: str, fields: dict, state: str) -> dict:
        result = github.gh(["api", address, "--input", "-"], json.dumps(fields))
        if result.returncode != 0:
            raise CoordinatorError(f"{state}, but GitHub refused {address}: {result.stderr.strip()[:300]}")
        answer = json.loads(result.stdout)
        return answer if isinstance(answer, dict) else {}

    with command_token.command_token(repository, command_token.WRITE) as github:
        github.push_new(worktree, branch)
        opened = api(github, f"repos/{github.repository}/pulls",
                     {"title": title, "body": body, "head": branch, "base": "main", "draft": True}, f"branch {branch} is pushed")
        api(github, f"repos/{github.repository}/issues/{opened['number']}/labels", {"labels": ["hold"]},
            f"the draft {opened['html_url']} is open without its label `hold`: put that on by hand, don't run this again")
    return str(opened["html_url"])


def signed(body: str, command: str) -> str:
    """Whose pull request it is: GitHub shows the App, the operator ran the command."""
    return f"{body.rstrip()}\n\nOpened by `{command}`, which the operator ran in the toolbox.\n"


def changed_pins(config: Path) -> list[str]:
    """The pins to propose: added or changed plain files. Anything else stops, and says why."""
    names = [name for name in changed_files(config) if PINS.fullmatch(name)]
    for name in names:
        if linked(config, name):
            raise CoordinatorError(f"{name} is a link, or lies behind one; a pin is a plain file of the configuration")
        if not (config / name).is_file():
            raise CoordinatorError(f"{name} is deleted or renamed in the checkout. This command only adds and changes pins: "
                                   f"bring the file back with git checkout HEAD -- {name}, or take it out in a pull request of your own")
    return names


def pins(environ=os.environ) -> int:
    config = Path(require_live())
    repository = repository_of(config, coordinator.app_settings()["org"])
    names = changed_pins(config)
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
                if linked(worktree, name):
                    raise CoordinatorError(f"{name} is a link on GitHub's main, or lies behind one; a pin is a plain file")
                text = pin_text(config, name)
                if text is None:
                    raise CoordinatorError(f"{name} has just changed in the checkout; run this again")
                (worktree / name).parent.mkdir(parents=True, exist_ok=True)
                (worktree / name).write_bytes(text)
            git(worktree, "add", "--", *names)
            if not git(worktree, "diff", "--cached", "--name-only"):
                print("pins-pr: GitHub's main has these pins already; make github-update brings the checkout forward")
                return 0
            confirm(git(worktree, "--no-pager", "diff", "--cached", "--no-color"), repository)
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


def each_checkout(update: bool) -> int:
    """Fetch, and with `update` bring forward, one checkout after the other. One that can't is said, and the other goes on."""
    status = 0
    for name, folder in checkouts():
        try:
            commit = fetch(name, folder)
            print(f"{name}={commit}", flush=True)
            if update:
                print(f"{folder}: main at {commit[:7]}, {bring_forward(folder, commit)}", flush=True)
        except CoordinatorError as exc:
            print(f"github_steps: {name.removesuffix('_MAIN').lower()}: {exc}", file=sys.stderr, flush=True)
            status = 1
    return status


def main(argv: list[str]) -> int:
    try:
        if os.environ.get("GRUMPYLAB_TOOLBOX") != "1":
            raise CoordinatorError("this runs in the toolbox: put scripts/toolbox in front of the make command")
        if argv in (["fetch"], ["update"]):
            return each_checkout(update=argv == ["update"])
        if argv == ["pins"]:
            return pins()
    except CoordinatorError as exc:
        print(f"github_steps: {exc}", file=sys.stderr)
        return 1
    print("usage: github_steps.py fetch | update | pins", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
