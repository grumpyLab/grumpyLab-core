"""Find secrets in the notes of VMs, containers and nodes, and say only where (scripts/pve-notes-check).

  pve-notes-check [NODE ...]      make pve-notes-check

Reads, as the Tier 1 identity (agent-ro, PVEAuditor), the notes ("Description") of every VM, container and snapshot of
each node, and the node's own. Everyone who may see a VM's settings can read them, and they are in each of its backups
(docs/specifications/access-specification.md#leakage-prevention). It names the machine and the kind of thing it found, never a value, a
line or a length, also not in an error.

It goes by what secrets look like, so it can miss one, and it can name a harmless word. A person looks at the notes then.
It doesn't look at the datacenter's own notes, nor at those of single backups in a storage.

Exit 0: nothing found. 1: a finding. 2: the configuration or a node could not be read.
"""

from __future__ import annotations

import argparse
from http.client import HTTPException
import re
import sys
from typing import Callable, Iterator

from proxmox_config import TIER1_IDENTITY, Config, ConfigError, node_api
from pve_api import ApiError

KINDS = (
    ("a password behind its name", re.compile(r"(?i)\b(?:pass(?:word|wort|wd|phrase|code)?|pwd|pw|kennwort|secret|pin)\b[\"'*_` ]{0,4}(?:[:=]|\bis\b)\s*\S")),
    ("a login in an address", re.compile(r"\b[A-Za-z][A-Za-z0-9+.-]*://[^\s/:@]+:[^\s/@]+@")),
    ("a key behind its name", re.compile(r"(?i)\b(?:key|token)\b[\"'*_` ]{0,4}[:=]\s*[\"'`]?[A-Za-z0-9+/=_.-]{16}")),
    ("a product key", re.compile(r"\b[A-Z0-9]{5}(?:-[A-Z0-9]{5}){4}\b")),
    ("a private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY")),
    ("a token", re.compile(r"\b(?:gh[pousr]_|github_pat_|glpat-|xox[abprs]-|AKIA|eyJ[A-Za-z0-9_-]{8,}\.)[A-Za-z0-9_-]{8,}|![A-Za-z0-9-]+=[0-9a-f]{8}-[0-9a-f]{4}-")),
    ("a password's hash", re.compile(r"\$(?:y|gy|7|6|5|2[aby]|1)\$[^\s\"']{20}")),
)
ALONE = "a word on a line of its own that could be a password"
LOGIN = "a word behind a login or the word password that could be one"
# "admin / WORD" on its own or behind a name such as "login:", "password WORD" anywhere in a line, also with a verb between
# them, and "WORD (admin)".
BEHIND_A_LOGIN = (re.compile(r"(?:^|[:=]\s*)[\w.@-]+\s*/\s*(\S+)$"),
                  re.compile(r"(?i)\b(?:pass(?:word|wort|wd|phrase|code)?|pwd|pw|kennwort)\b(?:\s+(?:is|was|ist|war|lautet))?\s+(\S+)"),
                  re.compile(r"(?i)^(\S+)\s+\((?:admin\w*|root|user|login|account|operator|benutzer|konto)\)$"))
BULLET = re.compile(r"^(?:[-+*>\u2022]|\d+[.)])\s+")
# What often stands alone on a line and is no password: an address of any kind, a path, a file, a date, a version.
HARMLESS = re.compile(r"https?://\S+|[\w.+-]+@[\w.-]+|[\w-]+(?:\.[\w-]+)+|[~/\\]\S*|(?=[0-9a-f]*[:.])[0-9a-f:.]+(?:/\d+)?|v?\d[\d.:-]*", re.I)


def could_be_a_password(word: str) -> bool:
    """8 to 64 characters of at least two kinds; one capital letter at the start is only a name."""
    if not 8 <= len(word) <= 64 or HARMLESS.fullmatch(word):
        return False
    inner = word[1:]
    kinds = (any(c.islower() for c in word), any(c.isupper() for c in inner), any(c.isdigit() for c in word),
             any(not c.isalnum() and c not in "-_" for c in word))
    return sum(kinds) >= 2


def kinds_in(notes: str) -> list[str]:
    """The kinds of secret that a text seems to hold, each once."""
    found = [kind for kind, pattern in KINDS if pattern.search(notes)]
    lines = [BULLET.sub("", line.strip()).strip("*_`") for line in notes.splitlines()]
    if any(could_be_a_password(word.strip("*_`\"'(),;.")) for line in lines for pattern in BEHIND_A_LOGIN for word in pattern.findall(line)):
        found.append(LOGIN)
    if any(" " not in word and could_be_a_password(word) and not any(p.search(word) for _, p in KINDS) for word in lines):
        found.append(ALONE)
    return found


def notes_of(api, node: str) -> Iterator[tuple[str, str]]:
    """(where, notes) for the node, each VM and container on it, and their snapshots."""
    yield f"{node} (the node itself)", (api.get(f"/nodes/{node}/config") or {}).get("description") or ""
    for kind, word in (("qemu", "VM"), ("lxc", "container")):
        for guest in sorted(api.get(f"/nodes/{node}/{kind}") or [], key=lambda one: int(one["vmid"])):
            vmid = int(guest["vmid"])
            where = f"{node} {word} {vmid} {re.sub(r'[^A-Za-z0-9.-]', '?', str(guest.get('name') or ''))}".rstrip()
            yield where, (api.get(f"/nodes/{node}/{kind}/{vmid}/config") or {}).get("description") or ""
            for snapshot in api.get(f"/nodes/{node}/{kind}/{vmid}/snapshot") or []:
                if snapshot.get("name") != "current":
                    yield f"{where}, a snapshot", snapshot.get("description") or ""


def main(argv: list[str], config: Config | None = None, api_factory: Callable | None = None, out=print, err=None) -> int:
    err = err or (lambda message: print(message, file=sys.stderr))
    parser = argparse.ArgumentParser(prog="pve-notes-check", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("nodes", nargs="*", metavar="NODE", help="only these nodes (default: all)")
    args = parser.parse_args(argv)
    findings, looked, unread = 0, 0, 0
    try:
        config = config or Config()
        nodes = args.nodes or config.hypervisor_names()
    except ConfigError as exc:
        err(f"pve-notes-check: {exc}")
        return 2
    for node in nodes:
        try:
            api = (api_factory or (lambda name: node_api(config, name, TIER1_IDENTITY)))(node)
            for where, notes in notes_of(api, node):
                looked += 1
                found = kinds_in(str(notes))
                if found:
                    findings += 1
                    out(f"FOUND  {where}: {'; '.join(found)}")
        except ConfigError as exc:
            unread += 1
            err(f"pve-notes-check: {node} could not be read: {exc}")
        except ApiError as exc:  # not the server's own text
            unread += 1
            err(f"pve-notes-check: {node} could not be read: {exc.path} gave the status {exc.status}")
        except (OSError, HTTPException) as exc:
            unread += 1
            err(f"pve-notes-check: {node} could not be read ({type(exc).__name__})")
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            unread += 1
            err(f"pve-notes-check: {node} gave an unexpected answer ({type(exc).__name__})")  # its text could hold notes
    out(f"{looked} notes looked at, {findings} with something that looks like a secret"
        + (f"; {unread} of {len(nodes)} nodes not read" if unread else ""))
    return 2 if unread else 1 if findings else 0
