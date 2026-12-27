"""Which DNSSEC signing keys a primary has, and which its secondary keeps for it. Only names of files, never what is in them.

named names a key K<zone>.+<algorithm>+<number>, and gives it three files: .key, .state and .private.
"""

from __future__ import annotations

import os.path
import re

KEY = re.compile(r"K(?P<zone>.+)\.\+\d{3}\+\d{5}\Z")


def _keys(paths: list[str]) -> dict[str, set[str]]:
    """{zone: its keys}. A key counts once its private half is there: the two task files write that one last."""
    found: dict[str, set[str]] = {}
    for path in paths:
        name, end = os.path.splitext(os.path.basename(path))
        match = KEY.match(name)
        if match and end == ".private":
            found.setdefault(match["zone"].lower(), set()).add(name)
    return found


def in_order(paths: list[str]) -> list[str]:
    """The files of keys, the private halves last."""
    return sorted((path for path in paths if KEY.match(os.path.splitext(os.path.basename(path))[0])),
                  key=lambda path: (path.endswith(".private"), path))


def zones_with_keys(paths: list[str]) -> list[str]:
    return sorted(_keys(paths))


def compare(zones: list[str], own: list[str], kept: list[str]) -> dict[str, list[str]]:
    """For the zones that a primary serves:

    new      those without a key of its own
    strange  those whose own keys are none of the kept ones, although there are kept ones
    back     the kept files that belong to the new ones, the private halves last
    """
    mine, theirs = _keys(own), _keys(kept)
    new = [zone for zone in zones if zone.lower() not in mine]
    names = set().union(*(theirs.get(zone.lower(), set()) for zone in new))
    return {
        "new": new,
        "strange": [zone for zone in zones if zone.lower() in mine and theirs.get(zone.lower()) and not mine[zone.lower()] & theirs[zone.lower()]],
        "back": [path for path in in_order(kept) if os.path.splitext(os.path.basename(path))[0] in names],
    }


class FilterModule:
    def filters(self):
        return {"dnssec_compare": compare, "dnssec_in_order": in_order, "dnssec_zones_with_keys": zones_with_keys}
