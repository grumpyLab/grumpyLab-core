"""One small change of the configuration, on a branch of its own, with a pull request on hold.

`host-key-repin` and `automation-host-key` read something from a machine and propose it; what they read and
write is their own, and everything about Git and GitHub is here:

- the change is made in a temporary worktree of the configuration at origin/main, never in the checkout;
- in the operator's toolbox the change is shown and asked for first. Then it is pushed and opened with a token
  of its own, made for this run from the coordinator's App and revoked at its end (scripts/github_steps.py);
  the commit is the App's, and the text says that the operator ran it;
- on an agent host this runs outside the toolbox, with the agent's own App and identity, and asks nothing: an
  agent's session has nobody at its terminal, and the held pull request is where its change is looked at.

Outside the toolbox it needs the standard library only: it runs with the host's python3.
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

from checkout_paths import CORE, require_live  # noqa: E402


class ChangeError(RuntimeError):
    pass


class Change:
    """What a command fills in. `command` is what the operator types, `prefix` the branches it may make."""

    name = ""
    prefix = ""
    file = Path()

    def __init__(self, host: str):
        self.host = host
        self.short = host.split(".")[0].lower()

    @property
    def command(self) -> str:
        raise NotImplementedError

    def read(self, make: Callable[..., str]) -> None:
        """Before anything is fetched. `make(target, ...)` runs a target in the toolbox and returns its output."""

    def read_after_fetch(self, make: Callable[..., str]) -> None:
        """The same, once origin/main is GitHub's."""

    def write(self, path: Path) -> bool:
        """Change the file in the worktree; False if there is nothing to change."""
        raise NotImplementedError

    def unchanged(self) -> str:
        raise NotImplementedError

    def commit(self) -> list[str]:
        """The commit message's paragraphs."""
        raise NotImplementedError

    def text(self) -> tuple[str, str]:
        """The pull request's title and text."""
        raise NotImplementedError


def propose(change: Change, *, branch_prefix: str, dry_run: bool, run: Callable = subprocess.run, config: Path | None = None,
            core: Path = CORE, environ=os.environ, out=print, err=None, stamp: str | None = None) -> int:
    err = err or (lambda message: print(message, file=sys.stderr))
    steps = None
    if environ.get("GRUMPYLAB_TOOLBOX") == "1":
        import github_steps as steps

        if branch_prefix != change.prefix:
            err(f"in the toolbox the branch is always {change.prefix}...; --branch-prefix is for an agent's own run")
            return 2
    author: dict[str, str] = {}

    def git(*words: str, cwd: Path | None = None) -> str:
        trust = ["-c", f"safe.directory={cwd}"] if steps else []
        options = {"env": {**environ, **author}} if author else {}
        result = run(["git", *trust, *words], cwd=cwd, capture_output=True, text=True, check=False, **options)
        if result.returncode != 0:
            raise ChangeError(f"git {' '.join(words)} failed: {result.stderr.strip()}")
        return result.stdout

    def make(*words: str) -> str:
        result = run([*([] if steps else [str(core / "scripts/toolbox")]), "make", "-s", *words],
                     cwd=core, capture_output=True, text=True, check=False)
        if result.stderr:
            err(result.stderr.rstrip())
        if result.returncode != 0:
            raise ChangeError(f"make {words[0]} failed")
        return result.stdout

    worktree = None
    try:
        config = config or require_live()
        if steps:
            repository = steps.repository_of(config, steps.coordinator.app_settings()["org"])
            author = steps.identity()
        change.read(make)

        branch = f"{branch_prefix}{change.short}-{stamp or time.strftime('%Y%m%d-%H%M%S', time.gmtime())}"
        if steps:
            steps.fetch_configuration(config)
        else:
            git("fetch", "origin", "main", cwd=config)
        change.read_after_fetch(make)
        worktree = Path(tempfile.mkdtemp(prefix=f"{change.name}-{change.short}-"))
        worktree.rmdir()
        # In the toolbox the branch is made on GitHub only, so none stays behind here.
        git("worktree", "add", *(["--detach"] if steps else ["-b", branch]), str(worktree), "origin/main", cwd=config)
        if steps and steps.linked(worktree, str(change.file)):
            raise ChangeError(f"{change.file} is a link on GitHub's main, or lies behind one; it has to be a plain file")

        if not change.write(worktree / change.file):
            out(change.unchanged())
            git("worktree", "remove", "--force", str(worktree), cwd=config)
            if not steps:
                git("branch", "-D", branch, cwd=config)
            worktree = None
            return 0

        title, body = change.text()
        git("add", str(change.file), cwd=worktree)
        git("commit", *(word for paragraph in change.commit() for word in ("-m", paragraph)), cwd=worktree)
        if dry_run:
            out(git("show", "--stat", "--patch", "HEAD", cwd=worktree).rstrip())
            out("dry run: nothing was pushed" if steps else
                f"dry run: branch {branch} not pushed; remove it with: git -C {config} branch -D {branch}")
            return 0
        if steps:
            steps.confirm(git("show", "--no-color", "--format=%s%n%n%b", "HEAD", cwd=worktree).rstrip(), repository)
            out(steps.propose(worktree, repository, branch, title, steps.signed(body, change.command)))
            return 0
        git("push", "-u", "origin", branch, cwd=worktree)
        opened = run(["gh", "pr", "create", "--draft", "--label", "hold", "--base", "main", "--head", branch,
                      "--title", title, "--body", body], cwd=worktree, capture_output=True, text=True, check=False)
        if opened.returncode != 0:
            raise ChangeError(f"branch {branch} is pushed, but gh pr create failed: {opened.stderr.strip()}")
        out(opened.stdout.strip())
        return 0
    except (ChangeError, *([steps.CoordinatorError] if steps else [])) as exc:
        err(str(exc))
        return 1
    except SystemExit as exc:  # checkout_paths' ConfigError
        err(str(exc))
        return 1
    finally:
        if worktree is not None and worktree.exists():
            trust = ["-c", f"safe.directory={config}"] if steps else []
            run(["git", *trust, "worktree", "remove", "--force", str(worktree)], cwd=config, check=False)
