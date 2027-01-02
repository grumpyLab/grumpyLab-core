#!/usr/bin/env python3
"""Check a configuration tree against the core's layout list (metadata/configuration-layout.tsv).

  make config-check                     the tree in GRUMPYLAB_CONFIG_DIR, or this checkout's
  scripts/config_check.py [FOLDER]      another tree

Refuses a link that doesn't lead to another of the configuration's files, before
anything is read through it, a YAML file that isn't valid, a required path that is
missing, a file that matches no line of the list (unknown), firewall rules in the settings that all hosts
share, wrong settings for sshd (sshd_config.py), a file that holds a password's hash, days of a certificate's renewal
that don't fit together (certificate_days.py), a page of example names that no longer
matches its list (example_names.py), hosts that serve together and are in no pair (maintenance_pairs.py), and a node's pinned CA file with another
certificate in it than it may hold (node_pins.py). Only the configuration's side is looked at (scripts/checkout_paths.py
CONFIG_PATHS); the files are Git's (tracked, and untracked but not ignored), or
every file when the tree is not a Git checkout. The YAML is read here first, so that
no later step prints a line of a file it can't read.
"""

from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys

import yaml

import certificate_days
import example_names
import maintenance_pairs
import node_pins
import package_cache_config
import sshd_config
from checkout_paths import CONFIG_PATHS, CORE, CORE_EXCEPTIONS, config_dir, outside_links, yaml_problem

LAYOUT = CORE / "metadata/configuration-layout.tsv"
OLD_NAMES = CORE / "orchestration/ansible/playbooks/files/old-variable-names.yml"
# Optional: a configuration without the list has no page either.
EXAMPLE_NAMES = "metadata/config/private/example-names.yaml"
# As in /etc/shadow (docs/specifications/access-specification.md#logins-on-hosts), and OpenLDAP's schemes.
PASSWORD_HASH = re.compile(rb"\$(?:y|gy|7|6|5|2[aby]|1)\$[^\s\"']{20}|\{(?:S?SHA(?:256|384|512)?|S?MD5|CRYPT|ARGON2)\}[A-Za-z0-9+/$=]{16}")


def pattern(text: str) -> re.Pattern:
    """A layout path as a regular expression: ** spans folders, * stays in one."""
    parts = re.split(r"(\*\*/?|\*)", text)
    out = ""
    for part in parts:
        out += {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*"}.get(part, re.escape(part))
    return re.compile(out + r"\Z")


def read_layout(path: Path = LAYOUT) -> list[tuple[str, bool, re.Pattern]]:
    entries = []
    for number, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        name, _, kind = line.partition("\t")
        kind, _, mark = kind.partition("\t")
        if kind not in ("required", "optional", "named") or not re.fullmatch(r"|settings(\t\w+)?", mark):
            raise ValueError(f"{path.name}:{number}: say required or optional or named after a tab, and after another one settings or nothing; "
                             "after settings a group may follow")
        entries.append((name, kind == "required", pattern(name)))
    return entries


def tree_files(folder: Path) -> list[str]:
    prefixes = [p for p in CONFIG_PATHS]
    run = subprocess.run(["git", "-C", str(folder), "ls-files", "-z", "-co", "--exclude-standard", "--", *prefixes],
                         capture_output=True, text=True)
    if run.returncode == 0 and (folder / ".git").exists():
        names = [name for name in run.stdout.split("\0") if name]
    else:
        names = [str(path.relative_to(folder)) for prefix in prefixes for path in
                 ([folder / prefix] if (folder / prefix).is_file() else sorted((folder / prefix).rglob("*")))
                 if path.is_file()]
    return sorted(name for name in set(names)
                  if not any(name == e or name.startswith(e + "/") for e in CORE_EXCEPTIONS))


def unreadable(folder: Path) -> list[str]:
    """What no check may read: links that lead elsewhere, or else YAML files that aren't valid."""
    if links := outside_links(folder):
        return [f"{link} is a link that doesn't lead to one of the configuration's files" for link in links]
    errors = []
    for name in tree_files(folder):
        if name.endswith((".yaml", ".yml")) and (folder / name).is_file():
            try:
                list(yaml.safe_load_all((folder / name).read_text()))
            except yaml.YAMLError as error:
                errors.append(f"{name} is {yaml_problem(error)}")
            except ValueError:  # a date that doesn't exist, or text that isn't UTF-8
                errors.append(f"{name} is not valid YAML")
    return errors


def shared_firewall_rules(folder: Path) -> list[str]:
    """Host firewall rules come from the playbook of the service that needs them, never from this shared file."""
    path = folder / "metadata/config/shared/defaults/legacy-baseline.yaml"
    settings = yaml.safe_load(path.read_text()) if path.is_file() else {}
    return [f"{path.name}: {key}: remove it; a host gets its firewall rules from the playbook of each service, with "
            "that service's own settings" for key in ("ufw_firewall_rules", "ufw_firewall_application_rules") if key in (settings or {})]


def old_variable_names(folder: Path) -> list[str]:
    """Role variables that a file still sets by their old names: the role would take its own empty default instead."""
    old = yaml.safe_load(OLD_NAMES.read_text())

    def keys(node):
        for key, value in node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ():
            yield key
            yield from keys(value)

    # A file may hold more than one YAML document, and a folder's name may end like a file's.
    return [f"{path.relative_to(folder)}: {key} is called {old[key]} now" for part in ("metadata/config", "metadata/inventory")
            for path in sorted((folder / part).rglob("*.y*ml")) if path.is_file()
            for key in sorted({key for key in keys(list(yaml.safe_load_all(path.read_text()))) if key in old})]


def names_page(folder: Path) -> list[str]:
    """What is wrong between the list of example names and the page that is written from it (make example-names)."""
    errors: list[str] = []
    if (folder / EXAMPLE_NAMES).is_file():
        example_names.main(["check", EXAMPLE_NAMES, "--config-dir", str(folder)], out=lambda _: None, err=errors.append)
    return errors


def check(folder: Path, layout: list | None = None) -> list[str]:
    if errors := unreadable(folder):
        return errors
    layout = read_layout() if layout is None else layout
    files = tree_files(folder)
    errors = [f"missing required path: {name}" for name, required, regex in layout
              if required and not any(regex.match(file) for file in files)]
    errors += [f"unknown path (not in metadata/configuration-layout.tsv): {file}" for file in files
               if not any(regex.match(file) for _, _, regex in layout)]
    # The name only, never the value.
    errors += [f"{file} holds a password's hash; a password is set on the host or in the directory, never here" for file in files
               # A program that Terraform fetched holds such text too; Git ignores that folder.
               if "/.terraform/" not in f"/{file}" and (folder / file).is_file() and PASSWORD_HASH.search((folder / file).read_bytes())]
    return (errors + old_variable_names(folder) + shared_firewall_rules(folder) + package_cache_config.validate(folder)
            + certificate_days.validate(folder) + names_page(folder) + maintenance_pairs.validate(folder) + node_pins.validate(folder)
            + sshd_config.validate(folder))


def main(argv: list[str]) -> int:
    folder = Path(argv[0]) if argv else config_dir()
    errors = check(folder)
    for error in errors:
        print(f"config-check: {error}", file=sys.stderr)
    if errors:
        return 1
    print(f"config-check: {folder} matches the layout")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
