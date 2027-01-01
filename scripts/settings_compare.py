#!/usr/bin/env python3
"""What would change if every play got its settings from the vars plugin grumpylab_settings, not from vars_files (grumpyLab-core#36).

  make settings-compare                         for the configuration in GRUMPYLAB_CONFIG_DIR
  scripts/settings_compare.py [PLAYBOOK ...]    only these

It loads each playbook the way Ansible does and asks Ansible itself for the variables of each play and host, twice: as it is, and
with the plugin and without the settings files in vars_files. It contacts no host. It prints names of settings, never a value:

  CHANGES     the play has another value for this host then
  APPEARS     the play has no such setting today, but an expression of it or of its roles uses the name, and no role that it takes in has the
              same value as its default
  GOES        the play has it today, and wouldn't have it then
  STILL WINS  a task loads the file with include_vars, which wins over a host's own setting as vars_files does
  NO HOST     a word of the play itself, such as hosts, uses a setting; the plugin's settings aren't there yet when it is read
"""

from __future__ import annotations

import collections
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import yaml

import settings_files
from checkout_paths import CORE, offline_config_dir

ANSIBLE = CORE / "orchestration/ansible"
PLAYBOOKS = ANSIBLE / "playbooks"
IGNORED = {"vars", "hostvars", "groups", "environment", "play_hosts", "ansible_play_hosts", "ansible_play_hosts_all", "ansible_play_batch",
           "ansible_role_names"}  # Ansible's own
# A host that no inventory names yet: some plays run on hosts that an earlier play adds.
STAND_IN = "a host that is added during the run"
LOADED = re.compile(r"grumpylab_path',\s*'([^']+)'")
BARE = {"when", "that", "until", "failed_when", "changed_when", "var"}
TASK_FILE = re.compile(r"(?:import|include)_tasks:\s*(?:\n\s*file:\s*)?['\"]?([\w./-]+\.yml)")
ROLE_NAME = re.compile(r"(?:import|include)_role:\s*\n(?:\s+\w+:.*\n)*?\s+name:\s*([\w.]+)")


def uses(text: str) -> set[str]:
    """The words of an expression that can be variables: not a key, not an attribute, not a part of a path or of a text in quotes."""
    text = re.sub(r"'[^'\n]*'|\"[^\"\n]*\"", "''", text)
    return set(re.findall(r"(?<![\w.'\"/-])[A-Za-z_]\w*(?![\w'\"/:-])", text))


def in_templates(text: str) -> set[str]:
    """What the templates in a text use, without the names that they make themselves. Other words are only text."""
    pieces = re.findall(r"\{\{.*?\}\}|\{%.*?%\}", text, re.S)
    own = {name for piece in pieces for found in re.findall(r"\{%-?\s*(?:set|for)\s+([\w, ]+?)\s*(?:=|\bin\b)", piece) for name in found.replace(",", " ").split()}
    return {name for piece in pieces for name in uses(piece)} - own


def in_tasks(node: object, passed: set[str] | None = None) -> set[str]:
    """The same for what YAML says: some words of a task take an expression without braces. `passed` gets what a role is given by name,
    which wins over every setting."""
    if isinstance(node, dict):
        taken = node if "role" in node else node.get("vars") if any("_role" in str(key) for key in node) else None
        if passed is not None and isinstance(taken, dict):
            passed.update(taken)
        bare = {name for key, value in node.items() if key in BARE for name in uses(" ".join(map(str, value)) if isinstance(value, list) else str(value))}
        return bare.union(*(in_tasks(value, passed) for value in node.values()))
    if isinstance(node, list):
        return set().union(*(in_tasks(one, passed) for one in node))
    return in_templates(node) if isinstance(node, str) else set()


def digest(value: object) -> str:
    return hashlib.sha256(repr(value).encode()).hexdigest()


def is_settings(entry: object, marked: list[re.Pattern]) -> bool:
    return any(regex.match(name) for name in LOADED.findall(str(entry)) for regex in marked)


def variables(playbooks: list[str], with_plugin: bool) -> list[dict]:
    """In a process of its own, whose environment enables the plugin or not: each play with each host's variables, as digests."""
    from ansible import context
    from ansible.inventory.host import Host
    from ansible.inventory.manager import InventoryManager
    from ansible.module_utils.common.collections import ImmutableDict
    from ansible.parsing.dataloader import DataLoader
    from ansible.playbook import Playbook
    from ansible.plugins.loader import init_plugin_loader
    from ansible.template import Templar
    from ansible.vars.manager import VariableManager

    context.CLIARGS = ImmutableDict(syntax=True)  # no host is contacted, so an example configuration will do
    init_plugin_loader()
    marked, plays = settings_files.patterns(), []
    for name in playbooks:
        loader = DataLoader()
        loader.set_basedir(str(PLAYBOOKS))
        inventory = InventoryManager(loader=loader, sources=[str(ANSIBLE / "inventory.yml")])
        manager = VariableManager(loader=loader, inventory=inventory)
        for number, play in enumerate(Playbook.load(str(PLAYBOOKS / name), variable_manager=manager, loader=loader).get_plays(), 1):
            if with_plugin:
                play.vars_files = [entry for entry in play.vars_files or [] if not is_settings(entry, marked)]
            pattern = Templar(loader=loader, variables=manager.get_vars(play=play)).template(play.hosts, fail_on_undefined=False)
            hosts = inventory.get_hosts(pattern) or [Host(STAND_IN)]
            plays.append({"playbook": name, "number": number, "play": play.get_name(), "source": play.get_path().rsplit(":", 1)[0],
                          "text": yaml.safe_dump(json.loads(json.dumps(play.get_ds(), default=str)), width=100000),
                          "roles": sorted({role.get_name() for role in play.roles}),
                          "hosts": {host.name: {key: digest(value) for key, value in manager.get_vars(play=play, host=host).items() if key not in IGNORED}
                                    for host in hosts}})
    return plays


def ask(playbooks: list[str], with_plugin: bool) -> list[dict]:
    environ = {**os.environ, "ANSIBLE_CONFIG": str(ANSIBLE / "ansible.cfg"), "ANSIBLE_VARS_PLUGINS": str(ANSIBLE / "plugins/vars"),
               "ANSIBLE_VARS_ENABLED": "grumpylab_settings" if with_plugin else "host_group_vars"}
    if with_plugin:
        environ["ANSIBLE_PRECEDENCE"] = settings_files.PRECEDENCE
    done = subprocess.run([sys.executable, __file__, "--variables", "with" if with_plugin else "without", *playbooks],
                          capture_output=True, text=True, check=False, env=environ, cwd=ANSIBLE)
    if done.returncode:
        raise SystemExit(f"settings-compare: Ansible can't load the playbooks:\n{done.stderr.strip()[-2000:]}")
    return json.loads(done.stdout.splitlines()[-1])


def used_by(play: str, source: Path, roles: list[str]) -> tuple[set[str], set[str], dict[str, set[str]]]:
    """What a play uses, with the task files it takes in and all its roles; what it gives a role by name; and the roles' defaults."""
    passed: set[str] = set()
    seen, found, defaults = set(), in_tasks(yaml.load(play, _Loose), passed), collections.defaultdict(set)
    todo = [folder / name for name in TASK_FILE.findall(play) for folder in (source.parent, PLAYBOOKS)]
    waiting = [ANSIBLE / "roles" / role for role in [*roles, *ROLE_NAME.findall(play)]]
    while todo or waiting:
        if waiting:
            role = waiting.pop()
            if role.is_dir() and role not in seen:
                seen.add(role)
                todo += [path for path in role.rglob("*") if path.suffix in (".yml", ".yaml", ".j2")]
                for name, value in (yaml.load((role / "defaults/main.yml").read_text(), _Loose) or {} if (role / "defaults/main.yml").is_file() else {}).items():
                    defaults[name].add(digest(value))
            continue
        path = todo.pop().resolve()
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        text = "\n".join(line for line in path.read_text().splitlines() if not line.lstrip().startswith("#"))
        found |= in_templates(text) if path.suffix == ".j2" else in_tasks(yaml.load(text, _Loose), passed)
        todo += [folder / name for name in TASK_FILE.findall(text) for folder in (path.parent, PLAYBOOKS)]
        waiting += [ANSIBLE / "roles" / name for name in ROLE_NAME.findall(text)]
    return found, passed, defaults


def compare(before: list[dict], after: list[dict]) -> list[str]:
    """One line for each finding, the hosts that share it together."""
    found: dict[tuple, list[str]] = collections.defaultdict(list)
    for old, new in zip(before, after, strict=True):
        used, passed, defaults = used_by(old["text"], Path(old["source"]), old["roles"])
        for host, had in old["hosts"].items():
            has = new["hosts"][host]
            for name in sorted((had.keys() | has.keys()) - passed):
                kind = "GOES" if name not in has else "CHANGES" if name in had and had[name] != has[name] else "APPEARS" if name not in had and name in used and has[name] not in defaults[name] else ""
                if kind:
                    found[kind, old["playbook"], f"{old['number']} ({old['play']})", name].append(host)
    return [f"{kind}: {playbook}, play {play}: {name}, on {', '.join(hosts)}" for (kind, playbook, play, name), hosts in sorted(found.items())]


def by_text(settings: set[str], marked: list[re.Pattern]) -> list[str]:
    """What Ansible's variables of a play don't show: include_vars in a task, and settings in a play's own words."""
    found = []
    for path in sorted(PLAYBOOKS.rglob("*.yml")):
        here = path.relative_to(PLAYBOOKS)
        text = path.read_text()
        for match in re.finditer(r"include_vars:(.*(?:\n\s+file:.*)?)", text):
            if is_settings(match[1], marked):
                found.append(f"STILL WINS: {here}: {LOADED.search(match[1])[1]}")
        content = yaml.load(text, _Loose)
        for play in content if isinstance(content, list) else []:
            if isinstance(play, dict) and "hosts" in play:
                for word, value in play.items():
                    if word in ("tasks", "pre_tasks", "post_tasks", "handlers", "roles", "vars", "name"):
                        continue
                    used = {name for piece in re.findall(r"\{\{.*?\}\}", str(value)) for name in uses(piece)} & settings
                    found += [f"NO HOST: {here}: {word} of the play {play.get('name', '')!r}: {name}" for name in sorted(used)]
    return found


class _Loose(yaml.SafeLoader):
    """Reads a playbook with tags such as !unsafe."""


_Loose.add_multi_constructor("!", lambda loader, suffix, node: None)


def main(argv: list[str]) -> int:
    if argv[:1] == ["--variables"]:
        print(json.dumps(variables(argv[2:], argv[1] == "with")))
        return 0
    config, marked = offline_config_dir(), settings_files.patterns()
    playbooks = argv or sorted(path.name for path in PLAYBOOKS.glob("*.yml"))
    settings = {name for level in ("shared", *settings_files.SCOPES) for path in settings_files.files(config, level, marked) for name in settings_files.names(path)}
    lines = compare(ask(playbooks, False), ask(playbooks, True)) + (by_text(settings, marked) if not argv else [])
    for line in lines:
        print(line)
    count = collections.Counter(line.split(":")[0] for line in lines)
    print(f"settings-compare: {len(playbooks)} playbooks; " + (", ".join(f"{number} {kind}" for kind, number in sorted(count.items())) or "nothing would change"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
