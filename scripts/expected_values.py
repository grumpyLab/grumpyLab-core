#!/usr/bin/env python3
"""An installation's own decisions, held to the values it expects.

The core's tests run on invented test data (tests/config), so no core test can pin
one installation's values: its addresses, VMIDs and choices. An installation lists
them in `metadata/config/private/expected-values.yaml`, and `make config-check`
fails when one no longer matches (tests/test_installation_values.py, marked
real_configuration). The file is optional: an installation without it pins nothing.

    ---
    pins:
      - file: hosts/infra/infra-vms.yaml          # a YAML file of the configuration
        key: [infra_vms, {name: infra01}, vmid]   # mapping keys, list indexes, {field: value} picks
        value: 1053
        why: a decision recorded on the ticket    # optional; shown when the pin doesn't hold
      - file: services/dns/zones/lab.example.net.yaml
        key: [retired-host]
        absent: true                              # instead of a value: the mapping has no such key
      - fact: dns.reverse_ptr_count               # a value the core works out
        value: 10
      - fact: ansible.play_hosts
        args: [converge-proxmox-node.yml]
        value: [node01, node02, node03]

The facts are in FACTS below. A pin whose file, key or fact is missing fails, as
does one whose value differs: a decision that disappears is a change to notice.

`absent` fails when the file, or a key before the last, is missing, and when the mapping
has nearly the same key: other capitals, spaces around it, or a number for a text. What no
check can find is a real typo, or the full name where the file has the short one: both look
like a name that is gone. So whoever adds an `absent` pin first tries it on a version of the
file that still has the name, and sees it fail.
"""

from __future__ import annotations

import ipaddress
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any, Callable

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "orchestration/ansible/playbooks/filter_plugins"))
import checkout_paths  # noqa: E402
import dns_reverse  # noqa: E402

FILE = "metadata/config/private/expected-values.yaml"
PIN_FIELDS = {"file", "fact", "key", "args", "value", "absent", "why"}
PLAYBOOKS = ROOT / "orchestration/ansible/playbooks"
INVENTORY = "metadata/inventory/private/hosts.yml"


class Missing(LookupError):
    """A key, a file or a fact the pin names isn't there."""


def load(path: Path) -> Any:
    try:
        return yaml.safe_load(path.read_text())
    except FileNotFoundError as error:
        raise Missing(f"{path.name} not found") from error
    except yaml.YAMLError as error:  # two documents, for one
        raise Missing(f"{path.name} is not one valid YAML document") from error


def plain(key: Any) -> bool:
    """A text or a whole number: a key that reads the same in the file and in the pin."""
    return isinstance(key, (str, int)) and not isinstance(key, bool)


def why_not_absent(mapping: Any, key: Any) -> str | None:
    """None when the mapping has no such key, nor one that may be meant."""
    if not isinstance(mapping, dict):
        return "absent looks for a key in a mapping"
    if not plain(key):
        return f"YAML reads the last key as {key!r}; write it in quotes"
    if key in mapping:
        return "is there, expected to be absent"
    odd = [k for k in mapping if not plain(k)]
    if odd:  # an unquoted no, yes, on or off, or a date: it could be the name itself
        return f"can't tell: YAML reads a key of the mapping as {odd[0]!r}; write it in quotes"
    near = [k for k in mapping if str(k).strip().casefold() == str(key).strip().casefold()]
    return f"{near[0]!r} is there, nearly the same key" if near else None


def lookup(data: Any, key: list) -> Any:
    """The value at `key`: mapping keys, list indexes, and {field: value} for the one list item that matches."""
    for step in key:
        if isinstance(step, dict):
            if len(step) != 1 or not isinstance(data, list):
                raise Missing(f"{step} picks one item of a list by one field")
            [(field, wanted)] = step.items()
            matches = [item for item in data if isinstance(item, dict) and item.get(field) == wanted]
            if len(matches) != 1:
                raise Missing(f"{len(matches)} items have {field}: {wanted}")
            data = matches[0]
        elif isinstance(data, list) and isinstance(step, int) and not isinstance(step, bool):
            if not -len(data) <= step < len(data):
                raise Missing(f"no item {step}")
            data = data[step]
        elif isinstance(data, dict) and step in data:
            data = data[step]
        else:
            raise Missing(f"no key {step!r}")
    return data


def config_file(config: Path, relative: str) -> Path:
    """A YAML file of the configuration, never one outside it or of the core."""
    try:
        return checkout_paths.named_file(config, relative, (".yaml", ".yml"))
    except ValueError as error:
        raise Missing(str(error)) from None


# --- facts: values the core works out from the configuration ---

def reverse_ptrs(config: Path) -> dict[str, str]:
    """Each address the DNS servers' reverse zones answer for, with its name."""
    settings = load(config_file(config, "metadata/config/private/dns-server.yaml"))
    reverse = settings["reverse_zones"]
    forward = next(zone for zone in settings["zones"] if zone["name"] == reverse["from"])
    records = load(config_file(config, forward["source"]))
    found = {}
    for zone in dns_reverse.octodns_reverse_zones(records, forward["name"], reverse["networks"],
                                                  reverse.get("ptr_names")):
        prefix = list(reversed(zone["name"].removesuffix(".in-addr.arpa").split(".")))
        for name, record in zone["records"].items():
            if name and record.get("type") == "PTR":
                address = ".".join(prefix + list(reversed(name.split("."))))
                found[str(ipaddress.ip_address(address))] = record["value"]
    return found


# The only options a pin may pass on to ansible-playbook, each followed by its value.
PLAY_OPTIONS = ("--limit", "--tags")


def play_options(args: tuple) -> list[str]:
    """The pin's options for ansible-playbook: only --limit and --tags, each with a value."""
    options, rest = [], list(args)
    while rest:
        option = rest.pop(0)
        name, equals, value = str(option).partition("=")
        if name not in PLAY_OPTIONS:
            raise Missing(f"{option!r}: a pin passes only {' and '.join(PLAY_OPTIONS)} to ansible-playbook")
        if not equals:
            if not rest:
                raise Missing(f"{name} needs a value")
            value = str(rest.pop(0))
        if not value or value.startswith("-"):
            raise Missing(f"{name} needs a value")
        options += [name, value]
    return options


def play_hosts(config: Path, playbook: str, *args: str) -> list[str]:
    """The hosts a playbook's plays reach in the configuration's inventory, localhost aside.

    The playbook reads the same configuration as the inventory: GRUMPYLAB_CONFIG_DIR is
    set to it, whatever the caller's environment says.
    """
    if Path(playbook).name != playbook or not (PLAYBOOKS / playbook).is_file():
        raise Missing(f"no playbook {playbook}")
    config = Path(config).resolve()
    result = subprocess.run(
        ["ansible-playbook", "-i", str(config / INVENTORY), "--list-hosts", *play_options(args),
         str(PLAYBOOKS / playbook)],
        capture_output=True, text=True, check=False, cwd=tempfile.gettempdir(),
        env={**os.environ, "ANSIBLE_CONFIG": str(ROOT / "orchestration/ansible/ansible.cfg"),
             checkout_paths.CONFIG_VARIABLE: str(config)})
    if result.returncode:
        raise Missing(f"ansible-playbook --list-hosts {playbook} failed: {result.stderr.strip()[-300:]}")
    hosts = set()
    for play in re.split(r"^\s+play #", result.stdout, flags=re.M)[1:]:
        hosts |= set(re.findall(r"^      (\S+)$", play, re.M))
    return sorted(hosts - {"localhost"})


FACTS: dict[str, Callable[..., Any]] = {
    "dns.reverse_ptrs": reverse_ptrs,
    "dns.reverse_ptr_count": lambda config: len(reverse_ptrs(config)),
    "ansible.play_hosts": play_hosts,
}


def describe(pin: dict) -> str:
    where = pin.get("file") or f"fact {pin.get('fact')}"
    extra = pin.get("args") or pin.get("key")
    return f"{where} {extra}" if extra else str(where)


def because(pin: dict) -> str:
    """The pin's reason, for whoever has to decide whether the file or the pin is wrong."""
    why = " ".join(str(pin.get("why") or "").split())
    return f" (why it is pinned: {why})" if why else ""


def check_pin(config: Path, pin: Any) -> str | None:
    """None when the pin holds, or what is wrong with it."""
    if not isinstance(pin, dict) or ("value" in pin) == ("absent" in pin) or ("file" in pin) == ("fact" in pin):
        return f"{pin!r}: a pin has a value or absent, and either a file or a fact"
    unknown = set(pin) - PIN_FIELDS
    if unknown:
        return f"{describe(pin)}: unknown field(s) {', '.join(sorted(unknown))}"
    key = pin.get("key", [])
    if not isinstance(key, list) or any(isinstance(step, list) for step in key):
        return f"{describe(pin)}: key is a list of keys, indexes and {{field: value}} picks"
    if "absent" in pin and (pin["absent"] is not True or not key):
        return f"{describe(pin)}: absent is true, and goes with a key"
    try:
        if "file" in pin:
            if "args" in pin:
                return f"{describe(pin)}: args go with a fact, a file takes a key"
            data = load(config_file(config, pin["file"]))
        else:
            if pin["fact"] not in FACTS:
                return f"{describe(pin)}: unknown fact; known: {', '.join(sorted(FACTS))}"
            data = FACTS[pin["fact"]](config, *(pin.get("args") or []))
        if "absent" in pin:
            problem = why_not_absent(lookup(data, key[:-1]), key[-1])
            return f"{describe(pin)}: {problem}{because(pin)}" if problem else None
        found = lookup(data, key)
    except Missing as error:
        return f"{describe(pin)}: {error}"
    if found != pin["value"]:
        return f"{describe(pin)}: expected {pin['value']!r}, found {found!r}{because(pin)}"
    return None


def check(config: Path) -> list[str]:
    """What doesn't match in the configuration's expected values; nothing when it has none."""
    config = Path(config).resolve()
    path = config / FILE
    if not path.is_file():
        return []
    try:
        data = load(path) or {}
    except Missing as error:
        return [str(error)]
    if not isinstance(data, dict) or set(data) - {"pins"} or not isinstance(data.get("pins") or [], list):
        return [f"{FILE}: a mapping with one key, pins, a list"]
    return [problem for pin in data.get("pins") or [] if (problem := check_pin(config, pin))]


def main(argv: list[str]) -> int:
    config = Path(argv[0]) if argv else checkout_paths.config_dir()
    problems = check(config)
    for problem in problems:
        print(f"expected-values: {problem}", file=sys.stderr)
    if not problems:
        print(f"expected-values: every pin holds in {config}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
