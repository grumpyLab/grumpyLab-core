"""Records of the weekly Proxmox VE patch test (docs/runbooks/test-proxmox-patches.md).

One file per test day in metadata/config/private/proxmox/patch-sets/: the result
and, for a set that passed, the exact version of every installed package.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import yaml

DIRECTORY = "metadata/config/private/proxmox/patch-sets"
DUE_DAYS = 7
# How long a set that passed waits before a real node may get it.
WAIT = {False: dt.timedelta(days=7), True: dt.timedelta(hours=24)}
TIME = "%Y-%m-%dT%H:%MZ"
HEADER = "# Written by `make sandbox-host-patch-test`; don't edit. docs/runbooks/test-proxmox-patches.md\n"


def parse_packages(lines: list[str]) -> dict[str, str]:
    """`dpkg-query` lines (status, name:architecture, version) of the installed packages."""
    rows = [line.split() for line in lines]
    return {row[1]: row[2] for row in rows if len(row) == 3 and row[0] == "ii"}


def build(tested: dt.datetime, *, host: str, urgent: bool, failed_step: str | None, state: dict | None,
          previous: dict | None) -> dict:
    record: dict = {"environment": "private", "designation": "private", "tested_on": host,
                    "tested_at": tested.strftime(TIME), "urgent": urgent,
                    "result": "failed" if failed_step else "passed"}
    if failed_step:
        record["failed_step"] = failed_step
    else:
        record["production_from"] = (tested + WAIT[urgent]).strftime(TIME)
    if state:
        packages = parse_packages(state["packages"])
        record["pveversion"] = state["pveversion"]
        if previous:
            old = previous["packages"]
            record["changed_since"] = previous["tested_at"]
            record["changed"] = {name: f"{old.get(name, 'new')} -> {packages.get(name, 'removed')}"
                                 for name in sorted(old.keys() | packages.keys()) if old.get(name) != packages.get(name)}
        record["packages"] = dict(sorted(packages.items()))
    return record


def write(root: Path, record: dict) -> Path:
    path = root / DIRECTORY / f"{record['tested_at'][:10]}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\n" + HEADER + yaml.safe_dump(record, sort_keys=False, width=200))
    return path


def records(root: Path) -> list[dict]:
    """Every record, oldest first."""
    return [yaml.safe_load(path.read_text()) for path in sorted((root / DIRECTORY).glob("*.yaml"))]


def newest_passed(root: Path) -> dict | None:
    return next((r for r in reversed(records(root)) if r["result"] == "passed"), None)


def describe(root: Path, now: dt.datetime) -> str:
    """One line for `sandbox list`."""
    found = records(root)
    if not found:
        return "patch test: due (no record yet)"
    tested = dt.datetime.strptime(found[-1]["tested_at"], TIME).replace(tzinfo=dt.timezone.utc)
    due = " and due again" if now - tested >= dt.timedelta(days=DUE_DAYS) else ""
    return f"patch test: {found[-1]['result']} on {tested:%Y-%m-%d}{due}"


def ready(root: Path, now: dt.datetime) -> dict | None:
    """The set a real node may get: the newest that passed and whose production_from is over."""
    for record in reversed(records(root)):
        if record["result"] != "passed":
            continue
        start = dt.datetime.strptime(record["production_from"], TIME).replace(tzinfo=dt.timezone.utc)
        if start <= now:
            return record
    return None


# ---------------------------------------------------------------- Debian versions

def _order(char: str) -> int:
    """dpkg's sort weight of one character outside a run of digits."""
    if char == "~":
        return -1
    if char.isalpha():
        return ord(char)
    return ord(char) + 256


def _compare_part(left: str, right: str) -> int:
    """dpkg's comparison of an upstream version or a Debian revision."""
    i = j = 0
    while i < len(left) or j < len(right):
        first = 0
        while (i < len(left) and not left[i].isdigit()) or (j < len(right) and not right[j].isdigit()):
            a = _order(left[i]) if i < len(left) and not left[i].isdigit() else 0
            b = _order(right[j]) if j < len(right) and not right[j].isdigit() else 0
            if a != b:
                return -1 if a < b else 1
            i, j = i + 1, j + 1
        while i < len(left) and left[i] == "0":
            i += 1
        while j < len(right) and right[j] == "0":
            j += 1
        while i < len(left) and left[i].isdigit() and j < len(right) and right[j].isdigit():
            if not first:
                first = ord(left[i]) - ord(right[j])
            i, j = i + 1, j + 1
        if i < len(left) and left[i].isdigit():
            return 1
        if j < len(right) and right[j].isdigit():
            return -1
        if first:
            return -1 if first < 0 else 1
    return 0


def _split(version: str) -> tuple[int, str, str]:
    epoch, _, rest = version.partition(":") if ":" in version else ("0", "", version)
    upstream, _, revision = rest.rpartition("-") if "-" in rest else (rest, "", "")
    return int(epoch or 0), upstream, revision


def compare_versions(left: str, right: str) -> int:
    """-1, 0 or 1, as `dpkg --compare-versions` orders two Debian versions."""
    a, b = _split(left), _split(right)
    if a[0] != b[0]:
        return -1 if a[0] < b[0] else 1
    return _compare_part(a[1], b[1]) or _compare_part(a[2], b[2])


# ---------------------------------------------------------------- what a node takes

def plan(tested: dict[str, str], installed: dict[str, str], available: dict[str, list[str]]) -> dict:
    """What one node installs from a tested set, and what it leaves.

    tested and installed map name:architecture to a version; available maps a bare
    package name to the versions the node's package sources offer. Only exact tested versions are installed,
    never newer ones, and only for packages the node has.
    """
    result: dict = {"install": {}, "current": [], "not_in_set": [], "waiting": [], "newer_on_node": []}
    for name, version in sorted(installed.items()):
        wanted = tested.get(name)
        if wanted is None:
            result["not_in_set"].append(name)
        elif version == wanted:
            result["current"].append(name)
        elif compare_versions(version, wanted) > 0:
            result["newer_on_node"].append(name)
        elif wanted in available.get(name.split(":")[0], []):
            result["install"][name] = wanted
        else:
            result["waiting"].append(name)
    return result


def parse_madison(lines: list[str]) -> dict[str, list[str]]:
    """`apt-cache madison` lines ("name | version | source"): the versions the package
    sources offer, by package name. madison shows the index's architecture, also for
    an `all` package, so the name alone is the key; the installed copy is not listed.
    """
    found: dict[str, list[str]] = {}
    for line in lines:
        parts = [part.strip() for part in line.split("|")]
        if len(parts) == 3 and parts[2].endswith("Packages"):
            found.setdefault(parts[0], []).append(parts[1])
    return found


def install_arguments(install: dict[str, str]) -> list[str]:
    """apt-get's name:architecture=version arguments, in name order."""
    return [f"{name}={version}" for name, version in sorted(install.items())]


def not_as_tested(tested: dict[str, str], before: dict[str, str], after: dict[str, str]) -> list[str]:
    """Each package that the install changed to something other than the tested version.

    A package that came in as a new dependency counts too, and so does one that went.
    """
    problems = []
    for name in sorted(before.keys() | after.keys()):
        old, new = before.get(name), after.get(name)
        if old == new:
            continue
        if new is None:
            problems.append(f"{name}: removed")
        elif tested.get(name) != new:
            problems.append(f"{name}: {old or 'new'} -> {new}, the set has {tested.get(name, 'none')}")
    return problems
