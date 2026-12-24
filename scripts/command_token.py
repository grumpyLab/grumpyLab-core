#!/usr/bin/env python3
"""A GitHub token for one command in the toolbox, revoked when the command ends (grumpyLab-core#307).

  command_token.py check REPOSITORY      get a token that may only read, read the repository with it, revoke it
                                         (make command-token-check REPOSITORY=NAME)
  command_token.py credential get        Git's credential helper, for that one repository; only Git calls it

A command's script uses it like this, and does nothing else on GitHub:

    with command_token("REPOSITORY", WRITE) as github:
        github.run(["git", "push", github.url, f"HEAD:refs/heads/{branch}"], cwd=worktree)
        github.run(["gh", "pr", "create", ...], cwd=worktree)

- The token is made from the coordinator's App key (scripts/coordinator_github.py), which only
  the workstation has, for one repository and with the few rights that the caller names. A
  token that can do more than was asked for is revoked and refused.
- It is only in the environment of the git and gh processes that `run` starts: in no file, on
  no screen and in no command line. Their settings folder is new and empty, so no other login
  counts, and hooks of the checkout don't run, since they would see the token.
- It is revoked at the end, also after an error, Ctrl-C, or a closed terminal. After a kill -9
  or a power cut nothing revokes it: GitHub ends it within the hour.

This limits mistakes, not intent: in a repository without branch rules, a token that may push
may also merge. So a caller runs fixed steps, and takes no command and no branch from outside.
"""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
from typing import Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent))

import coordinator_github as coordinator  # noqa: E402
from coordinator_github import CoordinatorError  # noqa: E402

READ = {"contents": "read", "metadata": "read"}
WRITE = {"contents": "write", "metadata": "read", "pull_requests": "write"}
LEVELS = {"read": 1, "write": 2}
REPOSITORY_VARIABLE = "GRUMPYLAB_COMMAND_REPOSITORY"
PROGRAMS = ("git", "gh")


class Github:
    """What a command gets: `run` for git and gh with the token, and the repository's address."""

    def __init__(self, repository: str, token: str, folder: Path):
        self.repository = repository  # ORG/NAME
        self.url = f"https://{coordinator.HOST}/{repository}.git"
        self._environment = environment(dict(os.environ), repository, token, folder)

    def run(self, argv: list[str], **options) -> subprocess.CompletedProcess:
        if argv[0] not in PROGRAMS:
            raise CoordinatorError(f"only {' and '.join(PROGRAMS)} get the token, not {argv[0]}")
        return subprocess.run(argv, env=self._environment, **options)


def environment(environ: dict[str, str], repository: str, token: str, folder: Path) -> dict[str, str]:
    """The caller's environment without any other GitHub or Git setting, and with this token."""
    env = {key: value for key, value in environ.items() if not key.startswith(("GH_", "GITHUB_", "GIT_"))}
    helper = f"{shlex.quote(str(Path(__file__).resolve()))} credential"
    settings = [("credential.helper", ""),  # forget every other helper
                (f"credential.https://{coordinator.HOST}.helper", ""),
                (f"credential.https://{coordinator.HOST}.helper", helper),
                (f"credential.https://{coordinator.HOST}.useHttpPath", "true"),
                ("core.hooksPath", os.devnull)]
    env.update({"GH_TOKEN": token, "GH_REPO": repository, "GH_CONFIG_DIR": str(folder), "GH_PROMPT_DISABLED": "1",
                "GH_NO_UPDATE_NOTIFIER": "1", "GIT_TERMINAL_PROMPT": "0", REPOSITORY_VARIABLE: repository,
                "GIT_CONFIG_COUNT": str(len(settings))})
    for index, (key, value) in enumerate(settings):
        env[f"GIT_CONFIG_KEY_{index}"], env[f"GIT_CONFIG_VALUE_{index}"] = key, value
    return env


def wider_than(asked: dict[str, str], granted: dict[str, str]) -> list[str]:
    """The rights in `granted` that `asked` doesn't cover. An unknown level counts as more."""
    return sorted(name for name, level in granted.items()
                  if LEVELS.get(level, 99) > LEVELS.get(asked.get(name, ""), 0))


def check_answer(answer: dict, name: str, permissions: dict[str, str]) -> None:
    """Refuse a token that reaches further than this one repository and these rights."""
    listed = [repository.get("name") for repository in answer.get("repositories") or []]
    if answer.get("repository_selection") != "selected" or listed != [name]:
        raise CoordinatorError(f"GitHub's token isn't for {name} alone "
                               f"({answer.get('repository_selection')}: {', '.join(map(str, listed)) or 'none named'})")
    wider = wider_than(permissions, answer.get("permissions") or {})
    if wider:
        raise CoordinatorError(f"GitHub granted rights that were not asked for: {', '.join(wider)}")


def revoke(tokens, api_url: str, token: str, expires: str) -> None:
    try:
        tokens._call("DELETE", f"{api_url}/installation/token", f"token {token}")
    except tokens.TokenError as exc:
        print(f"command_token: the token could not be revoked ({exc}); it ends by itself at {expires or 'the latest in an hour'}",
              file=sys.stderr)


@contextlib.contextmanager
def ending_cleanly() -> Iterator[None]:
    """A closed terminal or a kill ends the command through its `finally` parts, as Ctrl-C does."""
    def leave(number, _frame):
        raise SystemExit(128 + number)

    before = {number: signal.signal(number, leave) for number in (signal.SIGTERM, signal.SIGHUP)}
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


@contextlib.contextmanager
def undisturbed() -> Iterator[None]:
    """Nothing interrupts the revocation, which has a timeout of its own."""
    numbers = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    before = {number: signal.signal(number, signal.SIG_IGN) for number in numbers}
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


@contextlib.contextmanager
def command_token(name: str, permissions: dict[str, str], environ=os.environ) -> Iterator[Github]:
    """GitHub for one command: `name` is a repository of the organization, `permissions` READ or WRITE."""
    if environ.get("GRUMPYLAB_TOOLBOX") != "1":
        raise CoordinatorError("this runs in the toolbox: put scripts/toolbox in front of the make command")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", name):
        raise CoordinatorError(f"not a repository's name: {name!r}")
    settings = coordinator.app_settings()
    missing = wider_than(settings["permissions"], permissions)
    if missing:
        raise CoordinatorError(f"the App {settings['app']} doesn't have these rights: {', '.join(missing)}")
    key = coordinator.key_from(coordinator.token_dir().parent / settings["key_file"])
    api_url = coordinator.API_URL
    tokens = coordinator.role_module("grumpylab-github-token")
    config = {**settings, "api_url": api_url}

    def request(tokens) -> dict:
        tokens.check_app(config, key)
        _, answer = tokens._call(
            "POST", f"{api_url}/app/installations/{settings['installation_id']}/access_tokens",
            f"Bearer {tokens.jwt(settings['app_id'], key)}", {"repositories": [name], "permissions": dict(permissions)})
        return answer

    with ending_cleanly(), tempfile.TemporaryDirectory(prefix="command-token-") as folder:
        token, expires = "", ""
        try:
            answer = coordinator._with_github(api_url, request)
            token, expires = str(answer.get("token") or ""), str(answer.get("expires_at") or "")
            if not token:
                raise CoordinatorError("GitHub's answer has no token")
            check_answer(answer, name, permissions)
            yield Github(f"{settings['org']}/{name}", token, Path(folder))
        finally:
            if token:
                with undisturbed():
                    revoke(tokens, api_url, token, expires)


def credential(argv: list[str], stdin, stdout, environ=os.environ) -> int:
    """Git's credential helper: the token from the environment, for the command's repository only.

    Whenever it can't help it answers quit=1, so Git asks nobody else and never prompts.
    """
    fields = coordinator.role_module("git-credential-grumpylab").read_request(stdin)
    if argv[:1] != ["get"]:
        return 0  # store and erase: nothing is kept
    token, repository = environ.get("GH_TOKEN", ""), environ.get(REPOSITORY_VARIABLE, "")
    asked = fields.get("path", "").strip("/").removesuffix(".git").lower()
    if token and repository and (fields.get("protocol"), fields.get("host")) == ("https", coordinator.HOST) \
            and asked == repository.lower():
        stdout.write(f"username=x-access-token\npassword={token}\n")
    else:
        print(f"command_token: no token for {fields.get('protocol', '?')}://{fields.get('host', '?')}/{asked}; "
              f"this command's is for {repository or 'nothing'}", file=sys.stderr)
        stdout.write("quit=1\n")
    return 0


def check(name: str) -> int:
    """The whole way once, changing nothing: get a token, read the repository with gh, revoke the token."""
    if not shutil.which("gh"):
        raise CoordinatorError("gh is not in this toolbox: recreate it (docs/runbooks/set-up-the-toolbox.md#recreate-it)")
    with command_token(name, READ) as github:
        result = github.run(["gh", "api", f"repos/{github.repository}"], capture_output=True, text=True)
        try:
            found = json.loads(result.stdout).get("full_name") if result.returncode == 0 else None
        except (ValueError, AttributeError):
            found = None
        if found != github.repository:
            raise CoordinatorError(f"gh could not read {github.repository}: {result.stderr.strip()[:200]}")
    print(f"command_token: a token for {found} alone was made, read it, and was given back")
    return 0


def main(argv: list[str]) -> int:
    try:
        if argv[:1] == ["credential"]:
            return credential(argv[1:], sys.stdin, sys.stdout)
        if argv[:1] == ["check"] and len(argv) == 2:
            return check(argv[1])
    except CoordinatorError as exc:
        print(f"command_token: {exc}", file=sys.stderr)
        return 1
    print("usage: command_token.py check REPOSITORY   (make command-token-check REPOSITORY=NAME)", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
