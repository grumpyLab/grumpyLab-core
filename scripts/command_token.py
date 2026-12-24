#!/usr/bin/env python3
"""A GitHub token for one command in the toolbox, revoked when the command ends (grumpyLab-core#307).

  command_token.py check REPOSITORY      get a token that may only read, read the repository with it, revoke it
                                         (make command-token-check REPOSITORY=NAME)
  command_token.py credential get        Git's credential helper, for that one repository; only Git calls it

`make github-check` alone asks for a token for all repositories, to read (EVERY_REPOSITORY).

A command's script uses it like this, and does nothing else on GitHub:

    with command_token("REPOSITORY", WRITE) as github:
        github.fetch_main(checkout)              # origin/main of the checkout, as GitHub has it
        github.push_new(checkout, "pins/x")      # the checkout's HEAD as a new branch
        github.gh(["api", "repos/..."])

- The token is made from the coordinator's App key (scripts/coordinator_github.py), which only
  the workstation has, for one repository and with the few rights that the caller names. A
  token that can do more than was asked for is revoked and refused.
- It is only in the environment of the git and gh processes that these three start: in no file,
  on no screen and in no command line.
- **Those processes read nobody's settings.** A setting can send the token elsewhere, replace it
  by another login, or start a program that then has it. So Git never runs in a checkout while it
  has the token, but in a new, empty repository of this command, with an empty home folder and an
  environment that is made here. Commits go between it and the checkout in a step of their own,
  on this machine and without the token. gh runs in an empty folder in the same way.
- Each process may take TIME_LIMIT seconds; then it is ended, with what it started. A program that
  detaches itself (setsid) isn't: it goes on, with a token that is revoked by then. Git's own
  background maintenance, which does that, is off.
- The token is revoked at the end, also after an error or Ctrl-C (a Ctrl-C can act late, but no
  later than the running process's end). A closed terminal, a killed
  Podman client, or a Ctrl-C without a terminal doesn't reach a command inside the toolbox's
  container: it runs to its end, a push still goes through, and only then the token is revoked.
  After a kill -9 in the container or a power cut nothing revokes it: GitHub ends it within the hour.

This limits mistakes, not intent: in a repository without branch rules, a token that may push
may also merge. So a caller runs fixed steps, and takes no command and no branch from outside.
"""

from __future__ import annotations

import base64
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
EVERY_REPOSITORY = None  # reading only, for make github-check
REMOTE = f"https://{coordinator.HOST}"  # the tests put a stand-in here
URL_VARIABLE = "GRUMPYLAB_COMMAND_URL"
TIME_LIMIT = 300
# Git's maintenance goes on by itself after a fetch, in a session of its own, where no time limit reaches it.
NO_MAINTENANCE = (("gc.auto", "0"), ("maintenance.auto", "false"))
# All that a process with the token gets from the caller. A proxy only passes TLS on.
KEPT = ("PATH", "LANG", "LC_ALL", "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy")


def run_limited(argv: list[str], env: dict[str, str], cwd: Path, text: str = "") -> subprocess.CompletedProcess:
    """Run a program to its end or for TIME_LIMIT; on any other way out, end it with what it started.

    That is its process group. A program that opens a session of its own isn't in it any more.
    """
    with subprocess.Popen(argv, env=env, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, start_new_session=True) as process:
        try:
            out, err = process.communicate(text, timeout=TIME_LIMIT)
        except BaseException as exc:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            if isinstance(exc, subprocess.TimeoutExpired):
                raise CoordinatorError(f"{argv[0]} took more than {TIME_LIMIT} seconds and was ended; look on GitHub "
                                       "whether it got through") from None
            raise
    return subprocess.CompletedProcess(argv, process.returncode, out, err)


def environment(folder: Path, url: str = "", token: str = "") -> dict[str, str]:
    """An environment made here: no settings of the caller, the home folder, the machine or a checkout."""
    home = folder / "home"
    home.mkdir(exist_ok=True)
    settings = [("credential.helper", ""),
                ("credential.helper", f"{shlex.quote(str(Path(__file__).resolve()))} credential"),
                ("credential.useHttpPath", "true"),
                # Only to the address given here: no other protocol, and no redirect to another host.
                ("protocol.allow", "never"), (f"protocol.{REMOTE.split(':')[0]}.allow", "always"),
                ("http.followRedirects", "false"), ("core.hooksPath", os.devnull), *NO_MAINTENANCE]
    env = {name: os.environ[name] for name in KEPT if name in os.environ}
    env.update({"HOME": str(home), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
                "GIT_CONFIG_COUNT": str(len(settings)), "GH_CONFIG_DIR": str(home / "gh"), "GH_PROMPT_DISABLED": "1",
                "GH_NO_UPDATE_NOTIFIER": "1", URL_VARIABLE: url, **({"GH_TOKEN": token} if token else {})})
    for index, (key, value) in enumerate(settings):
        env[f"GIT_CONFIG_KEY_{index}"], env[f"GIT_CONFIG_VALUE_{index}"] = key, value
    return env


def local_git(folder: Path, *words: str, cwd: Path) -> str:
    """Git on this machine only, without the token: it may read a checkout's own settings.

    The checkout may belong to another user than this process, which is root in the toolbox. Git
    starts a second Git for the other side of a local fetch, and that one sees no `-c` option, only
    a settings file named in the environment. It trusts every folder, because the only repositories
    in this step are the checkout that the caller names and the command's own.
    """
    trust = folder / "local-settings"
    trust.write_text("[safe]\n\tdirectory = *\n")
    env = {name: value for name, value in os.environ.items() if not name.startswith(("GIT_", "GH_", "GITHUB_"))}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="file", GIT_CONFIG_GLOBAL=str(trust))
    options = [part for key, value in NO_MAINTENANCE for part in ("-c", f"{key}={value}")]
    result = run_limited(["git", *options, *words], env, cwd)
    if result.returncode != 0:
        raise CoordinatorError(f"git {words[0]} in {cwd}: {result.stderr.strip()[:300]}")
    return result.stdout.rstrip("\n")


class Github:
    """What a command gets: three things it can do with its token."""

    def __init__(self, repository: str, token: str, folder: Path):
        self.repository = repository  # ORG/NAME, or "" for every repository: then only gh can be used
        self.url = f"{REMOTE}/{repository}.git"
        self._token, self._folder = token, folder
        self._git = folder / "git"  # the command's own empty repository

    def _clean(self, text: str) -> str:
        """A text without the token, as it is and as Git sends it."""
        for secret in (self._token, base64.b64encode(f"x-access-token:{self._token}".encode()).decode()) if self._token else ():
            text = text.replace(secret, "[token]")
        return text

    def _run(self, argv: list[str], cwd: Path, text: str = "") -> subprocess.CompletedProcess:
        result = run_limited(argv, environment(self._folder, self.url, self._token), cwd, text)
        return subprocess.CompletedProcess(argv, result.returncode, self._clean(result.stdout), self._clean(result.stderr))

    def _remote_git(self, *words: str) -> str:
        if not self.repository:
            raise CoordinatorError("Git needs a token for one repository")
        result = self._run(["git", *words], self._git)
        if result.returncode != 0:
            raise CoordinatorError(f"git {words[0]} with {self.repository}: {result.stderr.strip()[:300]}")
        return result.stdout.rstrip("\n")

    def _own_repository(self, checkout: Path, commit: str, name: str) -> None:
        """Bring one commit of the checkout, with its history, into the command's repository."""
        if not self._git.exists():
            result = run_limited(["git", "init", "--quiet", "--bare", "--template=", str(self._git)],
                                 environment(self._folder), self._folder)
            if result.returncode != 0:
                raise CoordinatorError(f"git init: {result.stderr.strip()[:300]}")
        local_git(self._folder, "fetch", "--quiet", "--no-tags", str(checkout), f"+{commit}:refs/heads/{name}", cwd=self._git)

    def fetch_main(self, checkout: Path) -> str:
        """The checkout's origin/main as GitHub has it now; no file of the checkout changes."""
        checkout = checkout.resolve()
        # What the checkout has already isn't loaded again.
        self._own_repository(checkout, "HEAD", "known")
        self._remote_git("fetch", "--quiet", "--no-tags", self.url, "+refs/heads/main:refs/heads/main")
        local_git(self._folder, "fetch", "--quiet", "--no-tags", str(self._git), "+refs/heads/main:refs/remotes/origin/main", cwd=checkout)
        return local_git(self._folder, "rev-parse", "refs/remotes/origin/main", cwd=checkout)

    def push_new(self, checkout: Path, branch: str) -> None:
        """The checkout's HEAD as a new branch. One that exists is never changed, and main never pushed."""
        if branch == "main" or not re.fullmatch(r"[a-z0-9][a-z0-9-]*/[a-z0-9][a-z0-9-]*", branch):
            raise CoordinatorError(f"no new branch of a command: {branch!r}")
        checkout = checkout.resolve()
        self._own_repository(checkout, "HEAD", "new")
        # The empty lease: GitHub refuses the push if the branch is there already.
        self._remote_git("push", "--quiet", f"--force-with-lease=refs/heads/{branch}:", self.url,
                         f"refs/heads/new:refs/heads/{branch}")

    def gh(self, words: list[str], text: str = "") -> subprocess.CompletedProcess:
        """gh with the token; its output doesn't hold it."""
        return self._run(["gh", *words], self._folder, text)


@contextlib.contextmanager
def without_token(repository: str) -> Iterator[Github]:
    """The same for a public repository, ORG/NAME: nobody's settings, and no token and no other login either."""
    with tempfile.TemporaryDirectory(prefix="command-token-") as folder:
        yield Github(repository, "", Path(folder).resolve())


def wider_than(asked: dict[str, str], granted: dict[str, str]) -> list[str]:
    """The rights in `granted` that `asked` doesn't cover. An unknown level counts as more."""
    return sorted(name for name, level in granted.items()
                  if LEVELS.get(level, 99) > LEVELS.get(asked.get(name, ""), 0))


def check_answer(answer: dict, name: str | None, permissions: dict[str, str]) -> None:
    """Refuse a token that reaches further than this one repository and these rights."""
    listed = [repository.get("name") for repository in answer.get("repositories") or []]
    if name is not EVERY_REPOSITORY and (answer.get("repository_selection") != "selected" or listed != [name]):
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
    """A signal to end that reaches this process ends the command through its `finally` parts, as Ctrl-C does."""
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
def command_token(name: str | None, permissions: dict[str, str], environ=os.environ) -> Iterator[Github]:
    """GitHub for one command: `name` is a repository of the organization, `permissions` READ or WRITE.

    With EVERY_REPOSITORY the permissions may only read.
    """
    if environ.get("GRUMPYLAB_TOOLBOX") != "1":
        raise CoordinatorError("this runs in the toolbox: put scripts/toolbox in front of the make command")
    if name is EVERY_REPOSITORY:
        if set(permissions.values()) != {"read"}:
            raise CoordinatorError("a token for every repository may only read")
    elif not re.fullmatch(r"[A-Za-z0-9._-]+", name):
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
            f"Bearer {tokens.jwt(settings['app_id'], key)}",
            {"permissions": dict(permissions), **({} if name is EVERY_REPOSITORY else {"repositories": [name]})})
        return answer

    with ending_cleanly(), tempfile.TemporaryDirectory(prefix="command-token-") as folder:
        token, expires = "", ""
        try:
            answer = coordinator._with_github(api_url, request)
            token, expires = str(answer.get("token") or ""), str(answer.get("expires_at") or "")
            if not token:
                raise CoordinatorError("GitHub's answer has no token")
            check_answer(answer, name, permissions)
            yield Github("" if name is EVERY_REPOSITORY else f"{settings['org']}/{name}", token, Path(folder).resolve())
        finally:
            if token:
                with undisturbed():
                    revoke(tokens, api_url, token, expires)


def credential(argv: list[str], stdin, stdout, environ=os.environ) -> int:
    """Git's credential helper: the token from the environment, for the command's own address only.

    Whenever it can't help it answers quit=1, so Git asks nobody else and never prompts.
    """
    fields = coordinator.role_module("git-credential-grumpylab").read_request(stdin)
    if argv[:1] != ["get"]:
        return 0  # store and erase: nothing is kept
    token, url = environ.get("GH_TOKEN", ""), environ.get(URL_VARIABLE, "")
    asked = f"{fields.get('protocol', '?')}://{fields.get('host', '?')}/{fields.get('path', '').strip('/')}"
    if token and url and asked == url:
        stdout.write(f"username=x-access-token\npassword={token}\n")
    else:
        print(f"command_token: no token for {asked}; this command's is for {url or 'nothing'}", file=sys.stderr)
        stdout.write("quit=1\n")
    return 0


def check(name: str) -> int:
    """The whole way once, changing nothing: get a token, read the repository with gh, revoke the token."""
    if not shutil.which("gh"):
        raise CoordinatorError("gh is not in this toolbox: recreate it (docs/runbooks/set-up-the-toolbox.md#recreate-it)")
    with command_token(name, READ) as github:
        result = github.gh(["api", f"repos/{github.repository}"])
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
