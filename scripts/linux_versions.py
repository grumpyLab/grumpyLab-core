#!/usr/bin/env python3
"""Which Linux versions are kept as templates: `linux_versions` in proxmox-templates.yaml.

  linux_versions:
    debian: [LTS]
    ubuntu: ["24.04", LTS]

`LTS` stands for the newest long-term release that the core's image catalog offers. The rules:
docs/specifications/technical-specification.md#linux-versions. proxmox_config.py turns the setting into each
target's images; this module holds the choice itself.

  linux_versions.py releases    ask the vendors whether they have a newer long-term release than
                                the catalog offers (make linux-releases); changes nothing
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
import re
import sys
from typing import Callable, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parent))

import cloud_images as ci  # noqa: E402

LTS = "LTS"
SETTING = "linux_versions"
LEVEL = re.compile(r"x86-64-v([1-4])")


class VersionError(ValueError):
    pass


def level(value: object) -> int | None:
    """1 to 4 for `x86-64-v1` to `x86-64-v4`; None for anything else."""
    found = LEVEL.fullmatch(value) if isinstance(value, str) else None
    return int(found[1]) if found else None


def offered(catalog: dict, distribution: str) -> dict[str, dict]:
    """{release: image} of the catalog's enabled plain images of a distribution, the newest release last."""
    images = [image for image in catalog.get("images") or []
              if image.get("distribution") == distribution and image.get("enabled")]
    return {str(image["release"]): image for image in sorted(images, key=lambda i: ci.natural_key(str(i["release"])))}


def newest_lts(catalog: dict, distribution: str) -> dict | None:
    return next((image for image in reversed(offered(catalog, distribution).values()) if image.get("lts")), None)


def _line(distribution: str, versions: Iterable[str]) -> str:
    return f"{distribution}: [{', '.join(v if v == LTS else chr(34) + v + chr(34) for v in versions)}]"


def choose(catalog: dict, wanted: object, where: str = SETTING) -> tuple[list[str], dict[str, str]]:
    """The images that a `linux_versions` setting asks for, and {distribution: release} for each LTS in it."""
    if not isinstance(wanted, dict) or not wanted:
        raise VersionError(f"{where}: expected distributions with their versions, for example {_line('debian', [LTS])}")
    known = catalog.get("distributions") or {}
    chosen: list[str] = []
    stands_for: dict[str, str] = {}
    for distribution, versions in wanted.items():
        if distribution not in known:
            raise VersionError(f"{where}: unknown distribution {distribution!r}; the catalog has {', '.join(known)}")
        if not isinstance(versions, list) or not versions:
            raise VersionError(f"{where}.{distribution}: expected a list of versions, for example [{LTS}]; "
                               "leave the line out to keep none")
        releases = offered(catalog, distribution)
        for version in versions:
            if not isinstance(version, str):
                raise VersionError(f"{where}.{distribution}: put the version {version} in quotes; "
                                   "without them YAML reads a number, and 24.10 becomes 24.1")
            if version == LTS:
                image = newest_lts(catalog, distribution)
                if not image:
                    raise VersionError(f"{where}.{distribution}: the catalog has no long-term release of {distribution}")
                stands_for[distribution] = str(image["release"])
            elif version in releases:
                image = releases[version]
            else:
                reason = (known[distribution].get("not_offered") or {}).get(version)
                raise VersionError(f"{where}.{distribution}: unknown version {version!r}; the catalog offers "
                                   f"{', '.join([*releases, LTS])}" + (f". {version} isn't offered: {reason}" if reason else ""))
            if image["id"] not in chosen:
                chosen.append(image["id"])
    return chosen, stands_for


def runnable_line(catalog: dict, distribution: str, versions: list[str], node_level: int) -> str:
    """The line to write instead of `versions`, so that a CPU of `node_level` runs all of them."""
    releases = offered(catalog, distribution)
    runs = [release for release, image in releases.items() if (level(image.get("cpu_level")) or 1) <= node_level]
    kept = []
    for version in versions:
        image = newest_lts(catalog, distribution) if version == LTS else releases.get(version)
        fits = image is not None and str(image["release"]) in runs
        replacement = version if fits else (runs[-1] if runs else None)
        if replacement and replacement not in kept:
            kept.append(replacement)
    return _line(distribution, kept) if kept else f"no line for {distribution}, because none of its versions runs there"


def catalog_errors(catalog: dict) -> list[str]:
    """What is wrong with the catalog's distributions, and with the version fields of its images."""
    errors = []
    distributions = catalog.get("distributions") or {}
    seen: dict[tuple[str, str], str] = {}
    for name, entry in distributions.items():
        where = f"cloud-images.yaml distribution {name}"
        for key in ("name", "lts_means"):
            if not (entry or {}).get(key):
                errors.append(f"{where}: {key} is required")
        releases = (entry or {}).get("releases") or {}
        if not str(releases.get("url", "")).startswith("https://"):
            errors.append(f"{where}: releases.url must use https")
        try:
            if "release" not in re.compile(releases.get("match") or "").groupindex:
                errors.append(f"{where}: releases.match needs a group named release")
        except re.error as exc:
            errors.append(f"{where}: invalid releases.match: {exc}")
        if any(not isinstance(release, str) or not reason for release, reason in ((entry or {}).get("not_offered") or {}).items()):
            errors.append(f"{where}: not_offered needs a release in quotes, and its reason")
    for image in catalog.get("images") or []:
        where = f"cloud-images.yaml image {image.get('id')}"
        needs = level(image.get("cpu_level"))
        distribution = image.get("distribution")
        if distribution is None:
            if "source" in image:
                errors.append(f"{where}: distribution is required")
            theirs = [field for field in ("lts", "cpu_level", "supported_until") if field in image]
            if image.get("base") and theirs:
                errors.append(f"{where}: {', '.join(theirs)}: a derived image takes this from its base {image['base']}; leave it out here")
            continue
        if distribution not in distributions:
            errors.append(f"{where}: unknown distribution {distribution}")
        if not isinstance(image.get("release"), str):
            errors.append(f"{where}: release must be a text in quotes")
        elif (distribution, image["release"]) in seen:
            errors.append(f"{where}: {distribution} {image['release']} is also {seen[distribution, image['release']]}")
        else:
            seen[distribution, image["release"]] = image.get("id")
        if not isinstance(image.get("lts"), bool):
            errors.append(f"{where}: lts must be true or false")
        if not isinstance(image.get("supported_until"), dt.date):
            errors.append(f"{where}: supported_until must be a date, for example 2030-06-30")
        if needs is None:
            errors.append(f"{where}: cpu_level must be x86-64-v1 to x86-64-v4")
            continue
        # The CPU type that the image's VMs get; `host` is whatever the node has.
        cpu = re.match(r"x86-64-v[1-4]", str((image.get("guest") or {}).get("cpu") or ""))
        if cpu and level(cpu[0]) < needs:
            errors.append(f"{where}: guest.cpu {image['guest']['cpu']} is less than its cpu_level {image['cpu_level']}")
    return errors


def newer_releases(catalog: dict, fetch: Callable[[str], bytes] = ci.https_fetch) -> tuple[list[str], int]:
    """One line for each distribution, and the exit code: 0 nothing to do, 1 a release that the catalog
    doesn't know, 2 a vendor that couldn't be asked."""
    lines, status = [], 0
    for distribution, entry in (catalog.get("distributions") or {}).items():
        name, image = entry["name"], newest_lts(catalog, distribution)
        ours = str(image["release"]) if image else None
        start = f"{name}: {LTS} is {ours or 'nothing'}"
        try:
            page = fetch(entry["releases"]["url"]).decode(errors="replace")
        except ci.ResolveError as exc:
            lines.append(f"{start}; the vendor couldn't be asked: {exc}")
            status = 2
            continue
        found = {match["release"] for match in re.finditer(entry["releases"]["match"], page)}
        if not found:
            lines.append(f"{start}; no release found at {entry['releases']['url']}: its page has changed")
            status = 2
            continue
        newer = sorted((r for r in found if ours is None or ci.natural_key(r) > ci.natural_key(ours)), key=ci.natural_key)
        if not newer:
            lines.append(f"{start}, the vendor's newest")
            continue
        reasons = entry.get("not_offered") or {}
        for release in newer:
            if release in reasons:
                lines.append(f"{start}, but not the vendor's newest: {name} {release} exists and isn't offered here. {reasons[release]}")
            else:
                lines.append(f"{start}, but {name} {release} exists and the catalog doesn't know it: "
                             "it has to be checked and added (docs/specifications/technical-specification.md#linux-versions)")
                status = max(status, 1)
    return lines, status


def main(argv: list[str], fetch: Callable[[str], bytes] = ci.https_fetch) -> int:
    from proxmox_config import PATHS, ROOT, load_yaml

    if argv != ["releases"]:
        print(__doc__, file=sys.stderr)
        return 2
    lines, status = newer_releases(load_yaml(ROOT / PATHS["catalog"]), fetch)
    print("\n".join(lines))
    return status


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
