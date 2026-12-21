"""Filters for certificates-bootstrap.yml (grumpyLab-core#262)."""

from __future__ import annotations

import posixpath
import re


def _unescape(field: str) -> str:
    """A path as /proc/self/mountinfo writes it: space, tab, newline and backslash as octal escapes."""
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), field)


def certificates_mounts_over(mountinfo: str, path: str) -> list[str]:
    """The mount points, other than /, at the path, above it or below it.

    The store must be in the container's own file system: a mount at or above it
    would keep the keys outside the container, and one below it would put a part of
    the store there.
    """
    path = posixpath.normpath(path)
    found = []
    for line in mountinfo.splitlines():
        fields = line.split()
        if len(fields) < 5:
            continue
        point = posixpath.normpath(_unescape(fields[4]))
        if point == "/":
            continue
        if path == point or path.startswith(point + "/") or point.startswith(path + "/"):
            found.append(point)
    return sorted(set(found))


class FilterModule:
    def filters(self):
        return {"certificates_mounts_over": certificates_mounts_over}
