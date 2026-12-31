"""Filters for certificates-bootstrap.yml (grumpyLab-core#262)."""

from __future__ import annotations

import posixpath
import re


def _unescape(field: str) -> str:
    """A path as /proc/self/mountinfo writes it: space, tab, newline and backslash as octal escapes."""
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), field)


def certificates_mounts_within(mountinfo: str, path: str) -> list[str]:
    """The mount points at the path or below it."""
    path = posixpath.normpath(path)
    found = []
    for line in mountinfo.splitlines():
        fields = line.split()
        if len(fields) < 5:
            continue
        point = posixpath.normpath(_unescape(fields[4]))
        if point == path or point.startswith(path.rstrip("/") + "/"):
            found.append(point)
    return sorted(set(found))


def certificates_store_problem(mountinfo: str, store: str, key_dir: str) -> str:
    """Why the store can't be used, or '' when it can.

    The store is in the configuration's key folder (docs/specifications/toolbox-structure-specification.md#first-case-the-certificate-store),
    which the toolbox reaches through its mount of the checkout: a mount above the store is expected. A mount at
    or below it would put the keys, or a part of them, somewhere else.
    """
    if not store or not key_dir:
        return "CERTIFICATES_STORE and the key folder must both be set."
    if not (posixpath.isabs(store) and posixpath.isabs(key_dir)):
        return f"The store {store} and the key folder {key_dir} must be absolute paths."
    store, key_dir = posixpath.normpath(store), posixpath.normpath(key_dir)
    if not store.startswith(key_dir.rstrip("/") + "/"):
        return f"The store {store} must be inside the configuration's key folder {key_dir}."
    mounts = certificates_mounts_within(mountinfo, store)
    if mounts:
        return f"The store {store} must be in the key folder itself, but {', '.join(mounts)} is mounted there."
    return ""


class FilterModule:
    def filters(self):
        return {"certificates_store_problem": certificates_store_problem}
