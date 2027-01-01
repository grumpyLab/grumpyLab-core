"""Filters for a directory that comes back from an export (identity-bring-up.yml with FROM). An export holds every password hash, so
what is said of it are counts, times, line numbers and the accounts of the configuration, never another name and never a value."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import os
import re
import stat

CSN = re.compile(r"(contextCSN|entryCSN): *(\d{14})", re.I)
CORE = os.path.abspath(os.path.join(os.path.dirname(__file__), *[os.pardir] * 4))
PEOPLE = ",ou=people,"  # as in files/directory-state.py


class Unreadable(ValueError):
    """Why the file is no whole export."""


def _plain(name: str) -> str:
    """A DN in one form, so that two can be compared."""
    return ",".join(part.strip() for part in name.lower().split(","))


def _lines(path: str) -> list[str]:
    try:
        with open(path, encoding="utf-8", newline="") as file:
            return file.read().split("\n")
    except (OSError, UnicodeDecodeError) as error:
        raise Unreadable(f"it can't be read ({type(error).__name__})") from None


def _entries(lines: list[str]) -> list[tuple[str, list[tuple[int, int, str]]]]:
    """[(DN, [(its first line, the line behind it, the whole attribute)])], as the numbers of the file's own lines, from 0."""
    # slapcat ends each entry with an empty line, also the last one. Without it the rest is missing.
    if lines[-2:] != ["", ""]:
        raise Unreadable(f"it ends in the middle of an entry, at line {len(lines)}: it was cut off")
    found, entry = [], []
    for number, line in enumerate(lines):
        if line.startswith(" ") and entry:
            first, _, text = entry[-1]
            entry[-1] = (first, number + 1, text + line[1:])
        elif line and not line.startswith("#"):
            entry.append((number, number + 1, line))
        elif not line and entry:
            if not (len(entry) == 1 and entry[0][2].startswith("version:")):
                found.append(entry)
            entry = []
    named, seen = [], set()
    for entry in found:
        number, _, line = entry[0]
        name, separator, value = line.partition(":")
        if name.lower() != "dn" or not separator:
            raise Unreadable(f"line {number + 1} begins an entry and is no DN")
        try:
            dn = _plain(base64.b64decode(value[1:].strip(), validate=True).decode() if value.startswith(":") else value)
        except ValueError:
            raise Unreadable(f"the DN in line {number + 1} can't be read") from None
        for first, _, text in entry:
            if not re.match(r"[A-Za-z][A-Za-z0-9.-]*(;[A-Za-z0-9-]+)*:", text):
                raise Unreadable(f"line {first + 1} is damaged")
        if dn in seen:
            raise Unreadable(f"line {number + 1} begins an entry that is there already")
        seen.add(dn)
        named.append((dn, entry))
    if not named:
        raise Unreadable("it has no entry")
    return named


def _place(path: str, key_folder: str, checkouts: list[str]) -> list[str]:
    """Why the file may not lie there or in that way."""
    if not os.path.isabs(path):
        return ["it needs its full path"]
    try:
        there = os.lstat(path)
    except OSError as error:
        return [f"nobody can look at it ({error.strerror})"]
    if not stat.S_ISREG(there.st_mode):
        return ["it is no plain file"]
    problems = [f"others than its owner have rights on it (chmod 600 {path})"] if there.st_mode & 0o077 else []
    real = os.path.realpath(path)
    within = lambda folder: bool(folder) and (real + "/").startswith(os.path.realpath(folder) + "/")  # noqa: E731
    if any(within(CORE if folder == "the core" else folder) for folder in checkouts) and not within(key_folder):
        problems.append("it lies in a checkout, where it could get into a commit. Move it into the configuration's key folder")
    return problems


def _age(marks: list[tuple[str, str]], now: datetime) -> str:
    """When it was changed last, for the person who types the word."""
    if not marks:
        return "It does not say when it was changed last"
    last = max(mark for _, mark in marks)
    when = datetime.strptime(last, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    days = (now - when).days
    said = f"Its last change is from {when:%Y-%m-%d %H:%M} UTC, {'less than a day' if days < 1 else 'one day' if days == 1 else f'{days} days'} ago"
    if last > max((mark for kind, mark in marks if kind.lower() == "entrycsn"), default=""):
        said += ". No entry in it has that time: it was a deletion, or the file is not whole. Compare the numbers with the backup"
    return said


def directory_export(path: str, base: str, accounts: list, key_folder: str = "", checkouts: list | None = None, now: datetime | None = None) -> dict:
    """{entries, people, age, sum, problems} of an export: how much it holds, its checksum, and why it can't become this installation's directory."""
    empty = {"entries": 0, "people": 0, "age": "", "sum": ""}
    if problems := _place(path, key_folder, checkouts or []):
        return {**empty, "problems": problems}
    try:
        lines = _lines(path)
        entries = dict(_entries(lines))
    except Unreadable as error:
        return {**empty, "problems": [str(error)]}
    base = _plain(base)
    if base not in entries or any(dn != base and not dn.endswith(f",{base}") for dn in entries):
        problems.append(f"it isn't an export of {base} alone")
    for account in accounts:
        found = entries.get(_plain(account))
        if found is None:
            problems.append(f"it has no {account}")
        elif sum(bool(re.match(r"userPassword[;:]", text, re.I)) for _, _, text in found) != 1:
            problems.append(f"{account} doesn't have exactly one password in it")
    marks = [match.groups() for entry in entries.values() for _, _, text in entry if (match := CSN.match(text))]
    return {"entries": len(entries), "people": sum(PEOPLE in dn for dn in entries), "problems": problems,
            "sum": hashlib.sha256("\n".join(lines).encode()).hexdigest(), "age": _age(marks, now or datetime.now(timezone.utc))}


def export_with_passwords(path: str, hashes: dict) -> str:
    """The export with these accounts' passwords, {DN: hash}, in place of those that it has. Every other line stays, with its number."""
    lines, entries = _lines(path), None
    entries = dict(_entries(lines))
    for account, value in hashes.items():
        [(first, behind)] = [(first, behind) for first, behind, text in entries[_plain(account)] if re.match(r"userPassword[;:]", text, re.I)]
        lines[first:behind] = [f"userPassword: {value}"] + ["#"] * (behind - first - 1)
    return "\n".join(lines)


class FilterModule:
    def filters(self):
        return {"directory_export": directory_export, "export_with_passwords": export_with_passwords}
