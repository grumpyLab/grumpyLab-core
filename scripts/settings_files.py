#!/usr/bin/env python3
"""Which files of a configuration are settings, and in which order they win (docs/specifications/data-specification.md#inheritance-and-override-order).

  scripts/settings_files.py check [FOLDER]    refuse a name that would be set in two places, and list the very general names

The files are those that metadata/configuration-layout.tsv marks with `settings`. Lowest first:

  1. metadata/config/shared/           every host
  2. metadata/config/<scope>/          every host of that scope
  3. metadata/config/<scope>/groups/<group>.yaml
  4. metadata/config/<scope>/hosts/<host>.yaml

The vars plugin grumpylab_settings gives them to Ansible, scripts/settings_compare.py shows what that changes, and both ask here.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
import re
import sys

import yaml

from checkout_paths import CORE, config_dir, yaml_problem
from config_check import LAYOUT, pattern

PLUGIN = "grumpylab_settings"
BASE = "metadata/config"
SCOPES = ("private", "public", "hybrid")
# Ansible's own order puts what the inventory says about a group under the settings of the group `all`, which are the shared ones
# here. With this order a group wins over them, wherever its value stands (ansible.cfg `precedence`).
PRECEDENCE = "all_inventory, all_plugins_inventory, all_plugins_play, groups_inventory, groups_plugins_inventory, groups_plugins_play"
# Words that Ansible sets itself or gives a play or a task: as a setting they are lost, or change how a play runs. Where Ansible is
# installed, as in the toolbox, its own list of the second kind counts too (reserved).
RESERVED = frozenset(("environment", "vars", "hosts", "tasks", "roles", "name", "tags", "when", "become", "become_user", "connection", "port",
                      "remote_user", "gather_facts", "serial", "strategy", "groups", "group_names", "hostvars", "inventory_hostname",
                      "inventory_dir", "omit", "role_name", "role_path", "playbook_dir", "play_hosts", "loop", "register", "notify", "handlers"))


class SettingsError(Exception):
    """The settings can't be used; the message says which file and which name, never a value."""


def patterns(layout: Path = LAYOUT) -> list[re.Pattern]:
    lines = (line.split("\t") for line in layout.read_text().splitlines() if line.strip() and not line.startswith("#"))
    return [pattern(words[0]) for words in lines if words[2:] == ["settings"]]


def files(config: Path, level: str, marked: list[re.Pattern] | None = None) -> list[Path]:
    """The settings files of `shared` or of a scope that are for every host, sorted."""
    marked = patterns() if marked is None else marked
    names = sorted(path.relative_to(config).as_posix() for path in (config / BASE / level).rglob("*.yaml") if path.is_file())
    return [config / name for name in names if any(regex.match(name) for regex in marked)]


def own_file(config: Path, scope: str, kind: str, name: str) -> Path | None:
    """The file of one group (kind `groups`) or one host (kind `hosts`), if there is one."""
    if not re.fullmatch(r"[\w.-]+", name) or name in (".", ".."):
        return None  # such as localhost's path-like stand-ins; no file has that name
    path = config / BASE / scope / kind / f"{name}.yaml"
    return path if path.is_file() else None


def reserved() -> frozenset[str]:
    try:
        from ansible.vars.reserved import get_reserved_names
    except ImportError:
        return RESERVED
    return RESERVED | get_reserved_names()


def enabled() -> bool:
    """Whether Ansible runs the plugin. Until then nobody reads a group's or a host's own file."""
    return PLUGIN in (CORE / "orchestration/ansible/ansible.cfg").read_text()


def names(path: Path) -> list[str]:
    """The names that a file sets, each as often as it stands there."""
    try:
        text = path.read_text()
        node, found = yaml.compose(text, Loader=yaml.SafeLoader), yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise SettingsError(f"is {yaml_problem(error)}") from None
    except ValueError:  # a date that doesn't exist, or text that isn't UTF-8
        raise SettingsError("is not valid YAML") from None
    if found is None:
        return []
    if not isinstance(found, dict) or not all(isinstance(name, str) for name in found):
        raise SettingsError("isn't a list of names with values")
    return [key.value for key, _ in node.value]


def _inventory(config: Path, scope: str) -> tuple[set[str], set[str]]:
    """The groups and the hosts of the scope's inventory; more than one file there counts together."""
    groups, hosts = set(), set()

    def walk(children: dict) -> None:
        for group, content in (children or {}).items():
            groups.add(group)
            hosts.update((content or {}).get("hosts") or {})
            walk((content or {}).get("children"))

    for path in sorted((config / "metadata/inventory" / scope).rglob("*.yml")):
        walk(yaml.safe_load(path.read_text()))
    return groups, hosts


def problems(config: Path, marked: list[re.Pattern] | None = None, plugin: bool | None = None) -> list[str]:
    marked, found, where = patterns() if marked is None else marked, [], {}
    plugin, own_words = enabled() if plugin is None else plugin, reserved()

    def read(path: Path) -> list[str]:
        here = path.relative_to(config).as_posix()
        try:
            said = names(path)
        except SettingsError as error:
            found.append(f"{here} {error}")
            return []
        found.extend(f"{here}: {name} is there {count} times, and only the last one would count" for name, count in Counter(said).items() if count > 1)
        return list(dict.fromkeys(said))

    for level in ("shared", *SCOPES):
        for path in files(config, level, marked):
            for name in read(path):
                here = path.relative_to(config).as_posix()
                if name in own_words or name.startswith("ansible_"):
                    found.append(f"{here}: {name} is a word of Ansible's own; call the setting something else")
                if first := where.get((level, name)):
                    found.append(f"{here}: {name} is set in {first} too, and nothing says which one wins; only a file of a scope wins over a shared one")
                where.setdefault((level, name), here)
    for scope in SCOPES:
        groups, hosts = _inventory(config, scope)
        for kind, known in (("groups", groups - {"all"}), ("hosts", hosts)):
            for path in sorted((config / BASE / scope / kind).glob("*")):
                here = path.relative_to(config).as_posix()
                if not plugin:
                    found.append(f"{here}: nobody reads a {kind[:-1]}'s own settings yet (docs/specifications/data-specification.md#inheritance-and-override-order)")
                    continue
                if path.suffix != ".yaml" or path.stem not in known:
                    found.append(f"{here}: the inventory of {scope} has no such {kind[:-1]}, so no host would get it; the file is called NAME.yaml")
                    continue
                for name in read(path):
                    if name in own_words:
                        found.append(f"{here}: {name} is a word of Ansible's own; call the setting something else")
                    elif not name.startswith("ansible_") and not any((level, name) in where for level in ("shared", scope)):
                        found.append(f"{here}: {name} is in no file for all hosts, so this may be a wrong name; put its usual value in one first")
    return found


def general(config: Path, marked: list[re.Pattern] | None = None) -> list[str]:
    """Names of one plain word: every play sees them, so a play that uses the same word for something of its own gets them."""
    return sorted({name for level in ("shared", *SCOPES) for path in files(config, level, marked) for name in names(path) if "_" not in name})


def main(argv: list[str]) -> int:
    if argv[:1] != ["check"] or len(argv) > 2:
        print("usage: settings_files.py check [FOLDER]", file=sys.stderr)
        return 2
    config = Path(argv[1]) if len(argv) > 1 else config_dir()
    found = problems(config)
    for problem in found:
        print(f"settings: {problem}", file=sys.stderr)
    if found:
        return 1
    words = general(config)
    print(f"settings: no name is set in two places{'; very general names, seen by every play: ' + ', '.join(words) if words else ''}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
