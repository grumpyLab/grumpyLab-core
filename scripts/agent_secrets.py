#!/usr/bin/env python3
"""The agent host's fetched secrets, as the tools read them.

On an agent host a root service fetches the agents project's secrets into
memory: a folder, /run/grumpylab-agent/secrets unless GRUMPYLAB_AGENT_SECRETS
names another, with one file per key and each SSH key as NAME.key, replaced as
a whole through a symlink (orchestration/ansible/roles/agent_host/files/grumpylab-agent-secrets).
Next to it, NAME-status.json says when the last fetch worked and when the
token expires; it holds no secret. The operator's machine has no such folder,
and nothing here changes anything there.

The tools take a missing secret from the set after the environment and .env
and before Secrets Manager (scripts/secrets_runtime.py), and the SSH tools
their agent keys (scripts/checkout_paths.py agent-keys-dir). Every read opens
the folder again, so a replaced set is seen at once, also in the toolbox,
which mounts the folder's parent read-only.

  python3 scripts/agent_secrets.py status    what the set holds and how it stands; never a value

Standard library only: the host's python3 runs it too.
"""

from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
import re
import sys
from typing import Mapping

VARIABLE = "GRUMPYLAB_AGENT_SECRETS"
DEFAULT = Path("/run/grumpylab-agent/secrets")
STATUS_COMMAND = "python3 scripts/agent_secrets.py status"
NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")
# The SSH keys the agent tools use, and the set's key each comes from.
SSH_KEYS = {"agent-ro.key": "AGENT_RO_SSH_PRIVATE_KEY_B64", "agent-rw.key": "AGENT_RW_SSH_PRIVATE_KEY_B64"}


class SetError(ValueError):
    """The set can't give what was asked; the message names keys and the status command, never values."""


def _today() -> dt.date:
    return dt.datetime.now(dt.timezone.utc).date()


class FetchedSet:
    """The fetched set at `folder`; it may not exist."""

    def __init__(self, folder: Path, today: dt.date | None = None):
        self.folder = Path(folder)
        self.today = today or _today()

    @classmethod
    def here(cls, environ: Mapping[str, str] | None = None, today: dt.date | None = None) -> "FetchedSet":
        """The set at GRUMPYLAB_AGENT_SECRETS in `environ`, else in the process's environment, else the default.

        Where the set is belongs to the host, not to the settings a caller
        passes, so the process's value counts too: the test runner points it at
        a folder that can't exist, and no test reads a real set.
        """
        environ = {} if environ is None else environ
        # An older podman-compose (1.3) passes compose.yaml's ${…:-default} through unfilled: no value.
        values = [source.get(VARIABLE, "").strip() for source in (environ, os.environ)]
        value = next((value for value in values if value and not value.startswith("${")), "")
        return cls(Path(value) if value else DEFAULT, today)

    @property
    def status_file(self) -> Path:
        return self.folder.parent / f"{self.folder.name}-status.json"

    def exists(self) -> bool:
        return self.folder.is_dir()

    def status(self) -> dict:
        try:
            status = json.loads(self.status_file.read_text())
        except (OSError, ValueError):
            return {}
        return status if isinstance(status, dict) else {}

    def expired_on(self) -> str:
        """The token's expiry date if it has passed, else ''."""
        expires = str(self.status().get("token_expires", "")).strip()
        try:
            return expires if dt.date.fromisoformat(expires) < self.today else ""
        except ValueError:
            return ""

    def usable(self) -> bool:
        return self.exists() and not self.expired_on()

    def problem(self) -> str:
        """Why the set can't be used, or '' if it can."""
        if not self.exists():
            return f"there is no fetched set at {self.folder}"
        expired = self.expired_on()
        if expired:
            return f"the token of the fetched set at {self.folder} expired on {expired}"
        return ""

    def values(self, names: list[str]) -> tuple[dict[str, str], list[str]]:
        """({name: value} for each name the set holds, [names it lacks]); an unusable set holds none."""
        if not self.usable():
            return {}, list(names)
        found, missing = {}, []
        for name in names:
            path = self.folder / name
            if NAME.fullmatch(name) and path.is_file():
                found[name] = path.read_text()
            else:
                missing.append(name)
        return found, missing

    def ssh_keys(self) -> Path:
        """The folder of the agent SSH keys; SetError if the set is unusable or lacks one."""
        problem = self.problem()
        if problem:
            raise SetError(f"{problem}; see {STATUS_COMMAND}")
        missing = [key for file, key in SSH_KEYS.items() if not (self.folder / file).is_file()]
        if missing:
            raise SetError(f"the fetched set at {self.folder} lacks {', '.join(missing)}; see {STATUS_COMMAND}")
        return self.folder


def describe(fetched: FetchedSet) -> tuple[list[str], bool]:
    """The status report's lines, and whether the set can be used."""
    lines = [f"set: {fetched.folder}"]
    if not fetched.exists():
        lines.append("present: no (not an agent host, or no fetch has worked since the boot)")
    else:
        names = sorted(path.name for path in fetched.folder.iterdir()
                       if path.is_file() and (NAME.fullmatch(path.name) or path.suffix in {".key", ".pub"}))
        lines.append("present: yes")
        lines.append(f"files: {', '.join(names) or 'none'}")
    status = fetched.status()
    if status:
        for field in ("last_success", "last_attempt", "last_error", "token_expires"):
            lines.append(f"{field}: {status.get(field) or '-'}")
        lines.append(f"keys configured: {', '.join(status.get('keys') or []) or '-'}")
    else:
        lines.append(f"status: none at {fetched.status_file}")
    if fetched.expired_on():
        lines.append(f"EXPIRED: the token expired on {fetched.expired_on()}; the operator installs a new one "
                     "(make agent-secrets-token AGENT_VM=NAME)")
    return lines, fetched.usable()


def main(argv: list[str]) -> int:
    if argv != ["status"]:
        print(f"usage: {STATUS_COMMAND}", file=sys.stderr)
        return 2
    lines, usable = describe(FetchedSet.here())
    print("\n".join(lines))
    return 0 if usable else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
