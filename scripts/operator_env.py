#!/usr/bin/env python3
"""Read literal operator environment assignments and run a command.

Every Make recipe runs through it (scripts/make-env-shell). From .env a recipe
gets only what it may use (grumpyLab-config-private#341):

- the settings in SETTINGS and SETTING_PREFIXES, which are no secrets;
- what the target declares in GRUMPYLAB_SECRETS:
  KEY            the secret; if neither the environment nor .env holds it, it
                 is fetched from Secrets Manager first (secrets_runtime.py);
  KEY@FILEVAR    KEY, only when the file FILEVAR names is missing or empty;
  PREFIX*        every .env name that starts with PREFIX, when present; never
                 fetched (the Proxmox tools fetch the one token they need).
                 PREFIX is a whole family's name up to _SECRET or _SECRET_,
                 such as TERRAFORM_TOKEN_SECRET_, so it can't take in others;
  BWS_ACCESS_TOKEN  the read token itself, for tools that fetch on their own.

Every other .env value stays out of the recipe, the Bitwarden token included:
it is used here to fetch, and not handed on. The caller's own environment is
passed as it is. The Makefile clears GRUMPYLAB_SECRETS, so a caller can't widen
a target's declaration.
"""

import os
from pathlib import Path
import re
import shlex
import sys
from typing import Sequence

from checkout_paths import KeyFolderError, redirect, secrets_dir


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
# A prefix names one family: everything up to its _SECRET, nothing shorter.
PREFIX_NAME = re.compile(r"^[A-Z][A-Z0-9_]*_SECRET_?$")
TOKEN = "BWS_ACCESS_TOKEN"

# Settings in .env that every recipe may have: addresses, names, paths and public
# keys, no secrets (.env.example). A new setting is added here, a new secret is
# declared by the target that needs it.
SETTINGS = frozenset({
    "BWS_PROJECT_ID", "BWS_PROJECT_ID_AGENTS",
    "INTERNAL_DNS_HOST", "INTERNAL_DNS_PORT", "INTERNAL_DNS_KEY_NAME", "INTERNAL_DNS_KEY_ALGORITHM",
    "LDAP_BIND_METHOD", "OPNSENSE_API_URL", "ARGOCD_SERVER", "RD_URL",
    "GRUMPYLAB_KEY_DIR", "ANSIBLE_PRIVATE_KEY_FILE", "ANSIBLE_PUBLIC_KEY", "ANSIBLE_PUBLIC_KEY_FILE",
    "TEMPLATE_SSHKEY", "TF_VAR_ssh_public_key",
    "GRUMPYLAB_AGENT_SOURCE_CIDR", "AGENT_RO_SSH_USER", "AGENT_RO_SSH_PUBLIC_KEY",
    "AGENT_RW_SSH_USER", "AGENT_RW_SSH_PUBLIC_KEY", "AGENT_SSH_JUMP_HOST",
    "PROXMOX_BOOTSTRAP_SSH_USER", "PROXMOX_BOOTSTRAP_HOSTS",
})
# Settings that repeat per node (the Makefile's OPERATOR_ENV_PER_NODE, without the secrets).
SETTING_PREFIXES = ("PROXMOX_API_URL_", "AGENT_RO_TOKEN_ID_")


def declarations(environment: dict[str, str]) -> list[tuple[str, str]]:
    """The target's GRUMPYLAB_SECRETS as (key, file variable) pairs; a prefix ends in "*"."""
    pairs = []
    for word in environment.get(DECLARED, "").split():
        key, at, file_variable = word.partition("@")
        prefix = key.endswith("*")
        name = key[:-1] if prefix else key
        if (not (PREFIX_NAME if prefix else KEY_NAME).fullmatch(name)
                or (at and not KEY_NAME.fullmatch(file_variable))
                or (prefix and at) or (key == TOKEN and at)):
            raise ValueError(f"{DECLARED}: {word!r} is not KEY, KEY@FILEVAR or PREFIX* (PREFIX up to _SECRET)")
        pairs.append((key, file_variable))
    return pairs


def allowed(name: str, declared: list[tuple[str, str]]) -> bool:
    """Whether a .env name may reach the recipe."""
    if name in SETTINGS or name.startswith(SETTING_PREFIXES):
        return True
    return any(name == key or (key.endswith("*") and name.startswith(key[:-1])) for key, _ in declared)


def declared_needs(environment: dict[str, str]) -> list[str]:
    """The keys a Make target declares in GRUMPYLAB_SECRETS that are still missing.

    KEY@FILEVAR means KEY only when the file named by FILEVAR is missing or
    empty, such as a key that is only needed to write a key file. A prefix and
    the Bitwarden token are never fetched.
    """
    needs = []
    for key, file_variable in declarations(environment):
        if key.endswith("*") or key == TOKEN or present(environment.get(key, "")):
            continue
        if file_variable:
            path = Path(environment.get(file_variable, ""))
            if present(str(path)) and path.is_file() and path.stat().st_size > 0:
                continue
        needs.append(key)
    return needs


def add_declared_secrets(environment: dict[str, str], settings: dict[str, str] | None = None) -> None:
    """Fetch what the target declares and neither the environment nor .env has (secrets_runtime).

    settings: where the token and the project settings are looked up, when not
    in `environment` (the whole of .env, which the recipe doesn't get).
    """
    needs = declared_needs(environment)
    if needs:
        from secrets_runtime import fetch

        environment.update(fetch(needs, {**(settings or {}), **environment}))


def public_key_in(path: Path, warn: bool) -> str:
    """The public key in a file, or "". Every recipe line comes through here, so a bad file stops none of
    them, and only the command that needs the key warns."""
    if not path.is_file():
        return ""
    try:
        text = path.read_text().strip()
    except (OSError, ValueError):
        text = "?"
    if text and not text.startswith(("ssh-", "ecdsa-", "sk-")):
        if warn:
            print(f"Warning: {path.name} is not a readable public key; TF_VAR_ssh_public_key stays unset", file=sys.stderr)
        return ""
    return text


def recipe_environment(caller: dict[str, str], file_values: dict[str, str], checkout: Path,
                       add_secrets=add_declared_secrets, command: Sequence[str] = ()) -> dict[str, str]:
    """The environment for `command`, a recipe line: the caller's, and from .env what it may use."""
    environment = dict(caller)
    declared = declarations(environment)
    for name, value in file_values.items():
        if not allowed(name, declared):
            continue
        if not present(environment.get(name, "")):
            if present(value):
                environment[name] = value
            else:
                environment.pop(name, None)

    try:
        for name in KEY_PATHS:
            if present(environment.get(name, "")):
                environment[name] = redirect(environment[name], checkout)
        key_dir = environment.get("GRUMPYLAB_KEY_DIR", "")
        if not present(key_dir):
            key_dir = str(secrets_dir(checkout))
            environment["GRUMPYLAB_KEY_DIR"] = key_dir
    except KeyFolderError:
        # Every recipe line comes through here, and most need no key. Without a configuration there is no key folder:
        # a target that declares a key file (KEY@FILEVAR) stops, and the others get no path that would look like one.
        if any(file_variable for _, file_variable in declared):
            raise
        for name in KEY_PATHS:
            if not Path(environment.get(name, "")).is_absolute():
                environment.pop(name, None)
        add_secrets(environment, {name: value for name, value in file_values.items() if present(value)})
        return environment
    for name, default in (
        ("ANSIBLE_PRIVATE_KEY_FILE", str(Path(key_dir) / "ansible-automation.key")),
        ("ANSIBLE_PUBLIC_KEY_FILE", str(Path(key_dir) / "ansible-automation.pub")),
    ):
        if not present(environment.get(name, "")):
            environment[name] = default
    if not present(environment.get("TEMPLATE_SSHKEY", "")):
        environment["TEMPLATE_SSHKEY"] = environment["ANSIBLE_PUBLIC_KEY_FILE"]
    # The public half that cloud-init puts on every VM: no step by hand. A value that is set wins.
    if not present(environment.get("TF_VAR_ssh_public_key", "")):
        public = environment.get("ANSIBLE_PUBLIC_KEY", "")
        if not present(public):
            public = public_key_in(checkout / environment["ANSIBLE_PUBLIC_KEY_FILE"],
                                   warn=any(name in word for word in command for name in ("private-tf", "vm_replace_plan")))
        if present(public):
            environment["TF_VAR_ssh_public_key"] = public
    # The token and the project settings from .env serve the fetch only.
    add_secrets(environment, {name: value for name, value in file_values.items() if present(value)})
    return environment


def main() -> int:
    try:
        path = Path(os.environ.get("GRUMPYLAB_ENV_FILE", ".env"))
        environment = recipe_environment(dict(os.environ), read_env(path), Path.cwd(), command=sys.argv[1:])
        os.execvpe(sys.argv[1], sys.argv[1:], environment)
    except (OSError, ValueError) as exc:
        print(f"Error loading operator environment: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
