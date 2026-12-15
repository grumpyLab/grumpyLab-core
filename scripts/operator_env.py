#!/usr/bin/env python3
"""Read literal operator environment assignments and run a command.

Every Make recipe runs through it (scripts/make-env-shell). A target that
needs secrets names them in GRUMPYLAB_SECRETS; any of them that neither the
environment nor .env holds is fetched from Secrets Manager first
(secrets_runtime.py).
"""

import os
from pathlib import Path
import re
import shlex
import sys

from checkout_paths import redirect, secrets_dir


NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
PLACEHOLDERS = {"replace-me", "changeme", "you@example.com", "your-token-here", "replace-with-project-id"}
KEY_PATHS = ("GRUMPYLAB_KEY_DIR", "ANSIBLE_PRIVATE_KEY_FILE", "ANSIBLE_PUBLIC_KEY_FILE", "TEMPLATE_SSHKEY")


def present(value: str) -> bool:
    return bool(value.strip()) and value.strip().lower() not in PLACEHOLDERS


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line_number, line in enumerate(path.read_text().splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[7:].lstrip()
        name, separator, raw = stripped.partition("=")
        name = name.strip()
        if not separator or not NAME.fullmatch(name) or name in values:
            raise ValueError(f"{path}: invalid or duplicate assignment at line {line_number}")
        try:
            parts = shlex.split(raw, comments=True, posix=True)
        except ValueError as exc:
            raise ValueError(f"{path}: invalid quoting at line {line_number}") from exc
        if len(parts) > 1:
            raise ValueError(f"{path}: quote values containing spaces at line {line_number}")
        values[name] = parts[0] if parts else ""
    return values


DECLARED = "GRUMPYLAB_SECRETS"
KEY_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")


def declared_needs(environment: dict[str, str]) -> list[str]:
    """The keys a Make target declares in GRUMPYLAB_SECRETS that are still missing.

    KEY@FILEVAR means KEY only when the file named by FILEVAR is missing or
    empty, such as a key that is only needed to write a key file.
    """
    needs = []
    for word in environment.get(DECLARED, "").split():
        key, at, file_variable = word.partition("@")
        if not KEY_NAME.fullmatch(key) or (at and not KEY_NAME.fullmatch(file_variable)):
            raise ValueError(f"{DECLARED}: {word!r} is not KEY or KEY@FILEVAR")
        if present(environment.get(key, "")):
            continue
        if file_variable:
            path = Path(environment.get(file_variable, ""))
            if present(str(path)) and path.is_file() and path.stat().st_size > 0:
                continue
        needs.append(key)
    return needs


def add_declared_secrets(environment: dict[str, str]) -> None:
    """Fetch what the target declares and neither the environment nor .env has (secrets_runtime)."""
    needs = declared_needs(environment)
    if needs:
        from secrets_runtime import fetch

        environment.update(fetch(needs, environment))


def main() -> int:
    try:
        path = Path(os.environ.get("GRUMPYLAB_ENV_FILE", ".env"))
        environment = dict(os.environ)
        for name, value in read_env(path).items():
            if not present(environment.get(name, "")):
                if present(value):
                    environment[name] = value
                else:
                    environment.pop(name, None)

        checkout = Path.cwd()
        for name in KEY_PATHS:
            if present(environment.get(name, "")):
                environment[name] = redirect(environment[name], checkout)
        key_dir = environment.get("GRUMPYLAB_KEY_DIR", "")
        if not present(key_dir):
            key_dir = str(secrets_dir(checkout))
            environment["GRUMPYLAB_KEY_DIR"] = key_dir
        for name, default in (
            ("ANSIBLE_PRIVATE_KEY_FILE", str(Path(key_dir) / "ansible-automation.key")),
            ("ANSIBLE_PUBLIC_KEY_FILE", str(Path(key_dir) / "ansible-automation.pub")),
        ):
            if not present(environment.get(name, "")):
                environment[name] = default
        if not present(environment.get("TEMPLATE_SSHKEY", "")):
            environment["TEMPLATE_SSHKEY"] = environment["ANSIBLE_PUBLIC_KEY_FILE"]
        add_declared_secrets(environment)
        os.execvpe(sys.argv[1], sys.argv[1:], environment)
    except (OSError, ValueError) as exc:
        print(f"Error loading operator environment: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
