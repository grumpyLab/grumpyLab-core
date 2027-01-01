"""Filters for the directory's bring-up from scratch (identity-bring-up.yml)."""

from __future__ import annotations

import os
import re

CERTIFICATE = "/etc/ldap/tls/server.crt"
RUNBOOK = "docs/runbooks/converge-identity-server.md"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def directory_bring_up(states: list, source: str = "") -> dict:
    """What the bring-up may do with servers in this state: {do: new, finish, finish-export or refuse, why}. In doubt it refuses.

    `states` is [{name, entries, csn, note, why}] (files/directory-state.py), the server that gets the entries first. A directory
    in use is told from an unfinished run by the note that the loading left, and by the mark of the last change, which every
    change moves: so a person who was added since then is noticed. `source` is the checksum of the export that FROM names, or "".
    The note has that of the export that was loaded: with FROM, only a run that loaded the same one goes on.
    """
    if not states:
        return {"do": "refuse", "why": "no VM has the role ldap in hosts/infra/infra-vms.yaml"}
    if unread := [f"{one['name']}: {one['why']}" for one in states if one["why"]]:
        return {"do": "refuse", "why": f"nobody knows whether these servers hold a directory: {'; '.join(unread)}"}
    first, others = states[0], states[1:]
    holding = [one["name"] for one in states if one["entries"]]
    if not holding:
        return {"do": "new", "why": "every server is empty"}
    if first["entries"] and first["csn"] and first["note"] and first["note"]["csn"] == first["csn"] \
            and all(not one["entries"] or one["csn"] == first["csn"] for one in others):
        loaded = first["note"].get("export", "")
        said = f"{first['name']} was loaded by this command at {first['note']['time']}, {'from an export' if loaded else 'without an export, so nobody is in it'}"
        if source and source != loaded:
            return {"do": "refuse", "why": f"{said}{', and FROM names another one' if loaded else ', and FROM names one'}. To begin again with FROM, see \"A bring-up with the wrong entries\" in {RUNBOOK}"}
        return {"do": "finish-export" if loaded else "finish", "why": f"{said}{', the one that FROM names' if source else ''}, and nothing has changed since then"}
    if len(holding) == len(states) and others:
        return {"do": "refuse", "why": f"{', '.join(holding)} hold a directory in use. This command only makes a new one"}
    lost = f"{', '.join(holding)} holds a directory, and {', '.join(one['name'] for one in others + [first] if not one['entries']) or 'no other server is there'}" \
        + (" doesn't" if len(holding) < len(states) else "")
    return {"do": "refuse", "why": f"{lost}. If a server was lost, change nothing on the one that is left, and follow \"One server lost\" in {RUNBOOK}. "
                                   f"If this command was killed while it loaded a new directory, see \"A bring-up that was killed\" there"}


def directory_certificates(entries: object, servers: list) -> dict:
    """{names: the certificates of these servers in their order, problems}: each needs one of its own in certificates.yaml."""
    names, problems = [], []
    for server in servers:
        found = [entry.get("name") for entry in entries or [] if isinstance(entry, dict) for target in entry.get("targets") or []
                 if server in (target.get("hosts") or []) and CERTIFICATE in [one.get("path") for one in target.get("files") or []]]
        if len(found) != 1 or not NAME.fullmatch(str(found[0])):
            problems.append(f"{server} has {len(found) or 'no'} certificate{'s' if len(found) > 1 else ''} for {CERTIFICATE} in certificates.yaml, and needs one with a plain name")
        else:
            names.append(found[0])
    return {"names": names, "problems": problems}


def without_a_value(names: list) -> list:
    """Those of the environment's variables here, on the controller, that are missing or empty. Names only, never a value."""
    return [name for name in names if not os.environ.get(name)]


class FilterModule:
    def filters(self):
        return {"directory_bring_up": directory_bring_up, "directory_certificates": directory_certificates, "without_a_value": without_a_value}
