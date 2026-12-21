"""The firewall aliases in the configuration, checked and compared with what OPNsense has.

opnsense_alias_errors(aliases) lists what is wrong with the configuration's list.
opnsense_alias_diff(aliases, rows) compares it with the rows the alias search returns:
the names that are missing on the firewall, and for each alias that differs, the fields
that do. Aliases on the firewall that the list doesn't name are not compared: the
configuration manages only the ones it names.

The search's field formats are assumed from the OPNsense API and are to be confirmed
against the live release, like the API paths: `type` as a key (`host`) or a label
(`Host(s)`), and `content` as a list or one string with entries separated by commas or
line breaks.
"""

from __future__ import annotations

import ipaddress
import re

NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,31}")
TYPES = ("host", "network", "port")
LABELS = {"host(s)": "host", "network(s)": "network", "port(s)": "port"}
PORT = re.compile(r"\d{1,5}(:\d{1,5})?")
HOSTNAME = re.compile(r"(?=.{1,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?")


def _entry_error(kind: str, entry: str) -> str | None:
    if kind == "host":
        try:
            ipaddress.ip_address(entry)
            return None
        except ValueError:
            return None if HOSTNAME.fullmatch(entry) and not entry.replace(".", "").isdigit() else "not an address or a host name"
    if kind == "network":
        try:
            ipaddress.ip_network(entry, strict=True)
            return None
        except ValueError:
            return "not a network in CIDR form, with no host bits set"
    if not PORT.fullmatch(entry):
        return "not a port or a range such as 8000:8080"
    ports = [int(part) for part in entry.split(":")]
    if not all(1 <= port <= 65535 for port in ports) or ports != sorted(ports):
        return "outside 1-65535, or a range that runs backwards"
    return None


def opnsense_alias_errors(aliases) -> list[str]:
    if not isinstance(aliases, list):
        return ["aliases: must be a list"]
    errors, seen = [], set()
    for index, alias in enumerate(aliases):
        where = f"aliases[{index}]"
        if not isinstance(alias, dict):
            errors.append(f"{where}: must be a mapping")
            continue
        if extra := sorted(set(alias) - {"name", "type", "content", "description"}):
            errors.append(f"{where}: unknown keys {', '.join(extra)}")
        name = str(alias.get("name", ""))
        if not NAME.fullmatch(name):
            errors.append(f"{where}: name {name!r} must be a letter or _, then letters, digits or _, 32 at most")
        elif name.lower() in seen:
            errors.append(f"{where}: name {name} appears twice")
        seen.add(name.lower())
        kind = alias.get("type")
        if kind not in TYPES:
            errors.append(f"{where} ({name}): type must be one of {', '.join(TYPES)}")
            continue
        content = alias.get("content")
        if not isinstance(content, list) or not content:
            errors.append(f"{where} ({name}): content must be a list with at least one entry")
            continue
        for entry in content:
            if problem := _entry_error(kind, str(entry)):
                errors.append(f"{where} ({name}): {entry!r} is {problem}")
        if len(set(map(str, content))) != len(content):
            errors.append(f"{where} ({name}): content lists an entry twice")
    return errors


def _content(value) -> list[str]:
    if isinstance(value, list):
        entries = value
    else:
        entries = re.split(r"[,\n]", str(value or ""))
    return sorted({str(entry).strip() for entry in entries if str(entry).strip()})


def _kind(value) -> str:
    value = str(value or "").strip()
    return LABELS.get(value.lower(), value.lower())


def opnsense_alias_diff(aliases, rows) -> dict:
    have = {str(row.get("name")): row for row in rows or [] if isinstance(row, dict)}
    missing, different = [], []
    for alias in aliases:
        row = have.get(alias["name"])
        if row is None:
            missing.append(alias["name"])
            continue
        fields = []
        if _kind(row.get("type")) != alias["type"]:
            fields.append(f"type: {_kind(row.get('type'))} here, {alias['type']} wanted")
        here, wanted = _content(row.get("content")), _content(alias["content"])
        if here != wanted:
            if extra := [e for e in here if e not in wanted]:
                fields.append(f"content: {', '.join(extra)} not wanted")
            if lacking := [e for e in wanted if e not in here]:
                fields.append(f"content: {', '.join(lacking)} missing")
        if str(row.get("description") or "") != str(alias.get("description") or ""):
            fields.append("description differs")
        if str(row.get("enabled", "1")) not in ("1", "True", "true"):
            fields.append("disabled")
        if fields:
            different.append({"name": alias["name"], "fields": fields})
    return {"missing": missing, "different": different}


class FilterModule:
    def filters(self):
        return {"opnsense_alias_errors": opnsense_alias_errors, "opnsense_alias_diff": opnsense_alias_diff}
