#!/usr/bin/env python3
"""The part of scripts/automation-host-key that needs the toolbox: `make automation-host-key-read`.

Reads the two public keys that an automation host made itself (role playbook_runner), as agent-ro and with the
host's own key pinned, and works out what the list of extra keys on GitHub's main becomes with it. Prints that as
one line of JSON, and changes nothing. The list is changed as text, so that comments stay, and then compared with
what it has to mean; if a list is written in a way this can't change, it says so instead of guessing.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

import yaml  # noqa: E402

import ansible_login_keys  # noqa: E402
import checkout_paths  # noqa: E402
from operators_config import INVENTORY, inventory, key_problem  # noqa: E402
from pve_guest import fingerprint  # noqa: E402

GROUP = "automation_hosts"
RUNNER = "metadata/config/private/playbook-runner.yaml"
SEGMENTS = "metadata/networks/segments.yaml"
PUBLIC = [f"/usr/local/share/playbook-runner/{name}.pub" for name in ("ansible-login", "deploy-key")]
NEW_LIST = """---
# Keys of the automation hosts for Ansible's login, each accepted from its host's own address only
# (the core's docs/specifications/access-specification.md#extra-ansible-keys). `make automation-host-key` adds them.
ansible_login_keys:
"""


class ReadError(RuntimeError):
    pass


def item_of(name: str, key: str, address: str, indent: str = "  ") -> list[str]:
    return [f"{indent}- name: {name}", f"{indent}  public_key: {key}", f"{indent}  address: {address}"]


def with_entry(text: str | None, name: str, key: str, address: str) -> str:
    """The list with this entry, in the place of an older one of the same name."""
    wanted = {"name": name, "public_key": key, "address": address}
    if text is None:
        return NEW_LIST + "\n".join(item_of(name, key, address)) + "\n"
    before = yaml.safe_load(text)
    if not isinstance(before, dict) or not isinstance(before.get("ansible_login_keys"), list):
        raise ReadError(f"{ansible_login_keys.CONFIG} on GitHub's main has no list ansible_login_keys")
    entries = before["ansible_login_keys"]
    if any(not isinstance(entry, dict) for entry in entries):
        raise ReadError(f"{ansible_login_keys.CONFIG} on GitHub's main has an entry that is no mapping")
    names = [entry.get("name") for entry in entries]
    after = {**before, "ansible_login_keys": [wanted if entry.get("name") == name else entry for entry in entries] + ([] if name in names else [wanted])}
    if after == before:
        return text

    lines = text.splitlines()
    top = next(number for number, line in enumerate(lines) if re.match(r"ansible_login_keys\s*:", line))
    if not entries:
        lines[top:top + 1] = ["ansible_login_keys:", *item_of(name, key, address)]
    else:
        end = next((number for number in range(top + 1, len(lines)) if re.match(r"[^\s#-]", lines[number])), len(lines))
        starts = [number for number in range(top + 1, end) if re.match(r"\s*- ", lines[number])]
        if len(starts) == len(entries):  # one dash for each entry
            indent = re.match(r"\s*", lines[starts[0]])[0]
            if name in names:
                first = starts[names.index(name)]
                last = first + 1
                while last < end and re.match(rf"{indent}\s+[^\s#]", lines[last]):
                    last += 1
                lines[first:last] = item_of(name, key, address, indent)
            else:
                last = max(number for number in range(starts[-1], end) if lines[number].strip() and not lines[number].lstrip().startswith("#"))
                lines[last + 1:last + 1] = item_of(name, key, address, indent)
    changed = "\n".join(lines) + "\n"
    try:
        sound = yaml.safe_load(changed) == after
    except yaml.YAMLError:
        sound = False
    if not sound:
        raise ReadError(f"{ansible_login_keys.CONFIG} is written in a way this command can't change. Put the entry in by hand: "
                        f"name {name}, public_key {key}, address {address}")
    return changed


def address_in(hosts: dict, name: str) -> str | None:
    """The host's address, wherever in the inventory it stands."""
    def walk(node):
        if isinstance(node, dict):
            own = (node.get("hosts") or {}).get(name) if isinstance(node.get("hosts"), dict) else None
            if isinstance(own, dict) and own.get("ansible_host"):
                yield str(own["ansible_host"])
            for value in node.values():
                yield from walk(value)
    found = set(walk(hosts))
    return found.pop() if len(found) == 1 else None


def on_main(config: Path, name: str) -> str | None:
    """A file as GitHub's main has it, from the last fetch; None if it isn't there."""
    git = ["git", "-c", f"safe.directory={config}", "-C", str(config)]
    listed = subprocess.run([*git, "ls-tree", "--name-only", "origin/main", "--", name], capture_output=True, text=True, check=False)
    if listed.returncode != 0:
        raise ReadError(f"git can't read origin/main of the configuration: {listed.stderr.strip()[:300]}")
    if not listed.stdout.strip():
        return None
    return subprocess.run([*git, "show", f"origin/main:{name}"], capture_output=True, text=True, check=True).stdout


def ask(host: str) -> str:
    """Both public halves, read as agent-ro; the host's own key is checked against the pinned one."""
    result = subprocess.run([str(checkout_paths.CORE / "scripts/agent-ssh"), "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                             f"agent-ro@{host}", "cat " + " ".join(PUBLIC)], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise ReadError(f"{host} doesn't show its keys. Has `make playbook-runner-converge` run there? {result.stderr.strip()[-300:]}")
    return result.stdout


def read(root, name: str, asker=ask) -> dict:
    """Everything that the pull request and the messages need."""
    if name not in inventory(root).get(GROUP, set()):
        raise ReadError(f"{name} is not in the inventory group {GROUP}")
    address = address_in(yaml.safe_load((root / INVENTORY).read_text()), name)
    if not address:
        raise ReadError(f"{INVENTORY} gives {name} no single ansible_host")
    domain = ((yaml.safe_load((root / SEGMENTS).read_text()) or {}).get("dns") or {}).get("search_domain")
    lines = asker(name if "." in name else f"{name}.{domain}").splitlines()
    if len(lines) != 2 or any(key_problem(line) or not line.startswith("ssh-ed25519 ") for line in lines):
        raise ReadError(f"{name} doesn't show two ed25519 public keys")
    login, deploy = (" ".join(line.split()[:2]) for line in lines)
    if login == deploy:
        raise ReadError(f"{name} shows the same key twice; each use has a key of its own")

    text = on_main(root.config, str(ansible_login_keys.CONFIG))
    short = name.split(".")[0]
    after = with_entry(text, short, login, address)
    errors = ansible_login_keys.validate(root, yaml.safe_load(after))
    if errors:
        raise ReadError("the list would be wrong with this entry: " + "; ".join(errors))
    old = [entry for entry in ((yaml.safe_load(text) or {}).get("ansible_login_keys") or [] if text else []) if entry.get("name") == short]
    runner = yaml.safe_load((root / RUNNER).read_text()) if (root / RUNNER).exists() else {}
    repository = (((runner or {}).get("playbook_runner") or {}).get("configuration") or {}).get("repository") or ""
    return {"host": name, "name": short, "address": address, "key": login, "fingerprint": fingerprint(login), "deploy_key": f"{deploy} {short}",
            "deploy_fingerprint": fingerprint(deploy), "repository": repository, "text": after, "changed": after != text,
            "old": [{"fingerprint": fingerprint(str(entry.get("public_key"))), "address": str(entry.get("address"))} for entry in old]}


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: automation_host_key_read.py HOST", file=sys.stderr)
        return 2
    try:
        print(json.dumps(read(checkout_paths.tree(config=checkout_paths.require_live()), argv[0])))
    except (ReadError, OSError, subprocess.CalledProcessError, yaml.YAMLError) as exc:
        print(f"automation-host-key: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
