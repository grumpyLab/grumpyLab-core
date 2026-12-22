"""The key pair for Ansible's login: its names, and when two values are the same key.

For scripts/env_set.py (ansible-key) and scripts/push-secrets-manager.py. Two
values are the same key when their public halves are: line breaks and comments
don't count. A private value is only ever handed to ssh-keygen through a pipe,
never written to a file, and no message here holds a value.
"""

from __future__ import annotations

import base64
import subprocess

PRIVATE, PUBLIC = "ANSIBLE_PRIVATE_KEY_B64", "ANSIBLE_PUBLIC_KEY"


def ssh_keygen(*args: str, private: str | None = None) -> str:
    """ssh-keygen's output; `private` is a private key for its standard input."""
    given = {"stdin": subprocess.DEVNULL} if private is None else {"input": private}
    run = subprocess.run(["ssh-keygen", *args], capture_output=True, text=True, check=False, **given)
    if run.returncode:
        raise ValueError("ssh-keygen could not make or read the key")
    return run.stdout


def public_body(line: str) -> str:
    """A public key without its comment."""
    fields = line.split()
    if len(fields) < 2 or not fields[0].startswith(("ssh-", "ecdsa-", "sk-")):
        raise ValueError("not a readable public key")
    return " ".join(fields[:2])


def private_body(encoded: str) -> str:
    """The public key of a private key in base64."""
    try:
        text = base64.b64decode(encoded).decode()
    except ValueError:
        raise ValueError("not a private key in base64") from None
    try:
        # -P with no passphrase: a key that has one is refused here, instead of ssh-keygen asking on the terminal.
        line = ssh_keygen("-y", "-P", "", "-f", "/dev/stdin", private="\n".join(text.split("\r\n")).strip() + "\n")
    except ValueError:
        raise ValueError("not a readable private key, or one with a passphrase, which can't be used here") from None
    return public_body(line)


def body(name: str, value: str) -> str:
    """The public key behind a stored value, by the name it is stored under."""
    return private_body(value) if name == PRIVATE else public_body(value)
