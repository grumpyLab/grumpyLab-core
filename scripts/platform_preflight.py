#!/usr/bin/env python3
"""Is the platform there that a bootstrap builds on? Reads only, as agent-ro (Tier 1).

  platform_preflight.py [--without-hosts]     make preflight [PREFLIGHT_ARGS=--without-hosts]

From the configuration, it asks:

- each hypervisor: does it let agent-ro in, over the management network;
- the firewall pair's shared address on the management segment: does a jump host reach it;
- each NFS export: does a hypervisor see it from its own leg in the storage segment;
- each host of the inventory that has the agents' login: could Ansible work there (Python answers).

Every question goes through scripts/agent-ssh, so host keys are checked against the pinned ones.
Hosts without that login (appliances) are named and not asked: `make ansible-ping-private` asks
them with Ansible's own login, which is Tier 3. --without-hosts leaves out the last question, for
a bootstrap that has built none of them yet.

Exit codes: 0 everything answered, 1 something didn't, 2 the configuration lacks what a check needs.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import ipaddress
from pathlib import Path
import shlex
import subprocess
import sys
from typing import Callable, NamedTuple

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agent_access_config import jump_hosts  # noqa: E402
import checkout_paths  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
USER = "agent-ro"
SEGMENTS = "metadata/networks/segments.yaml"
ACCESS = "metadata/config/private/agent-access.yaml"
HYPERVISORS = "hosts/hypervisors/proxmox-standalone-nodes.yaml"
STORAGE = "hosts/storage/nfs-server.yaml"
INVENTORY = "metadata/inventory/private/hosts.yml"
# Every host with the base is in it, and the base makes the agents' login.
BASE_GROUP = "managed_linux"
TIMEOUT = 45


class Result(NamedTuple):
    what: str
    ok: bool | None  # None: not asked
    text: str
    count: int = 1   # how many machines the line stands for


class Missing(Exception):
    """The configuration lacks something that a check needs."""


def clean(text: str) -> str:
    """A host's text on one line, without characters that could steer the terminal."""
    return "".join(char if char.isprintable() else " " for char in text).strip()


def ask(host: str, command: str, runner: Callable = subprocess.run) -> tuple[bool, str]:
    """Run one read on a host as agent-ro: whether it worked, and its output or the last line of the error."""
    try:
        done = runner([str(ROOT / "scripts/agent-ssh"), "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", f"{USER}@{host}", command],
                      stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        return False, f"no answer in {TIMEOUT} s"
    if done.returncode == 0:
        return True, done.stdout
    said = [clean(line) for line in done.stderr.splitlines() if clean(line)]
    # ssh's own words when the hop through a jump host fails; the reason is in a line before.
    lost = ("UNKNOWN port 65535", "stdio forwarding failed")
    said = [line for line in said if not any(text in line for text in lost)] or said
    return False, said[-1] if said else f"exit code {done.returncode}"


def load(tree, relative: str) -> dict:
    path = tree / relative
    if not path.is_file():
        raise Missing(f"{relative} is missing")
    try:
        data = yaml.safe_load(path.read_text())
    except yaml.YAMLError as error:
        raise Missing(f"{relative} is {checkout_paths.yaml_problem(error)}") from None
    except ValueError:  # a date that doesn't exist, or text that isn't UTF-8
        raise Missing(f"{relative} is not valid YAML") from None
    if not isinstance(data, dict):
        raise Missing(f"{relative} holds no settings")
    return data


def group_hosts(inventory: dict, wanted: str) -> set[str]:
    """The hosts of a group, those of the groups below it included."""
    groups: dict[str, dict] = {}

    def collect(name: str, body) -> None:
        entry = groups.setdefault(name, {"hosts": set(), "children": set()})
        body = body or {}
        entry["hosts"] |= set(body.get("hosts") or {})
        for child, below in (body.get("children") or {}).items():
            entry["children"].add(child)
            collect(child, below)

    collect("all", inventory.get("all"))
    found: set[str] = set()
    seen: set[str] = set()
    todo = [wanted]
    while todo:
        name = todo.pop()
        if name in seen or name not in groups:
            continue
        seen.add(name)
        found |= groups[name]["hosts"]
        todo += groups[name]["children"]
    return found


def exports(storage: dict) -> list[str]:
    listed = [str(entry["path"]) for entry in storage.get("synology_nfs_exports") or []]
    return listed or [str(path) for path in storage.get("exports") or []]


def storage_address(storage: dict, segments: dict) -> str:
    """The storage host's address in the storage segment."""
    address = (storage.get("addresses") or {}).get("fs") or storage.get("ansible_endpoint")
    cidr = ((segments.get("network_segments") or {}).get("fs") or {}).get("cidr")
    try:
        inside = ipaddress.ip_address(str(address)) in ipaddress.ip_network(str(cidr))
    except ValueError:
        inside = False
    if not inside:
        raise Missing(f"{STORAGE}: {address} is not an address in the storage segment fs ({cidr})")
    return str(address)


def check_hypervisors(nodes: list[dict], domain: str, asker: Callable) -> list[Result]:
    def one(node):
        ok, text = asker(f"{node['name']}.{domain}", "true")
        return Result(f"hypervisor {node['name']}", ok, "answers" if ok else text)
    with ThreadPoolExecutor(8) as pool:
        return list(pool.map(one, nodes))


def check_firewall(address: str, jumps: list[str], asker: Callable) -> Result:
    """From the first jump host that lets us in; the firewall doesn't answer one that is down itself."""
    what, tried = f"firewall address {address}", []
    for jump in jumps:
        entered, text = asker(jump, "true")
        if not entered:
            tried.append(f"{jump}: {text}")
            continue
        ok, text = asker(jump, f"ping -c 3 -W 2 {address} >/dev/null")
        return Result(what, ok, f"answers {jump}" if ok else f"doesn't answer {jump}" + ("" if text.startswith("exit code") else f": {text}"))
    return Result(what, False, "no jump host to ask from: " + "; ".join(tried))


def check_exports(address: str, wanted: list[str], nodes: list[dict], domain: str, asker: Callable) -> list[Result]:
    """Each hypervisor with a leg in the storage segment asks for the list of exports."""
    asking = [node for node in nodes if (node.get("addresses") or {}).get("fs")]
    if not asking:
        raise Missing(f"{HYPERVISORS}: no hypervisor has an address in the storage segment (addresses.fs)")

    def one(node):
        what = f"NFS from {node['name']}"
        # From its own leg in that segment: the route says so, and a detour through a firewall doesn't count.
        leg = node["addresses"]["fs"]
        ok, text = asker(f"{node['name']}.{domain}",
                         f"ip -4 route get {address} | grep -qw {shlex.quote(f'src {leg}')} || "
                         f"{{ echo 'the way to {address} does not start at {leg}' >&2; exit 3; }}; "
                         f"PATH=$PATH:/usr/sbin timeout 20 showmount --no-headers --exports {address}")
        if not ok:
            return Result(what, False, text)
        # A path may hold spaces; the clients after the last blank never do.
        seen = {line.rsplit(None, 1)[0] if len(line.split()) > 1 else line.strip() for line in text.splitlines() if line.strip()}
        lost = [path for path in wanted if path not in seen]
        return Result(what, not lost, f"{len(wanted)} exports there" if not lost else f"missing: {', '.join(lost)}")
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(one, asking))
    return results + [Result(f"NFS from {node['name']}", None, "has no address in the storage segment (addresses.fs)")
                      for node in nodes if node not in asking]


def check_hosts(inventory: dict, domain: str, asker: Callable, leave_out: bool) -> list[Result]:
    everyone = sorted(group_hosts(inventory, "all"))
    if leave_out:
        return [Result("hosts", None, f"{len(everyone)} in the inventory, left out by --without-hosts", len(everyone))]
    if not everyone:
        raise Missing(f"{INVENTORY} lists no hosts; use --without-hosts if that is right")
    ours = group_hosts(inventory, BASE_GROUP)

    def one(name):
        if name not in ours:
            return Result(f"host {name}", None, "has no agent login; ask it with make ansible-ping-private (Tier 3)")
        ok, text = asker(name if "." in name else f"{name}.{domain}", "python3 -c 'print(\"pong\")'")
        good = ok and text.strip() == "pong"
        return Result(f"host {name}", good, "answers" if good else clean(text) or "Python doesn't answer")
    with ThreadPoolExecutor(8) as pool:
        return list(pool.map(one, everyone))


def run(tree, without_hosts: bool, asker: Callable) -> list[Result]:
    segments, inventory = load(tree, SEGMENTS), load(tree, INVENTORY)
    nodes = load(tree, HYPERVISORS).get("hypervisors") or []
    domain = (segments.get("dns") or {}).get("search_domain")
    gateway = ((segments.get("firewall_ha") or {}).get("shared_gateway") or {}).get("primary")
    if not nodes or not domain or not gateway:
        raise Missing(f"{HYPERVISORS} must list hypervisors, and {SEGMENTS} dns.search_domain and firewall_ha.shared_gateway.primary")
    if not all(isinstance(node, dict) and node.get("name") for node in nodes):
        raise Missing(f"{HYPERVISORS}: a hypervisor has no name")
    try:  # it goes into a command on a jump host
        gateway = str(ipaddress.ip_address(str(gateway)))
    except ValueError:
        raise Missing(f"{SEGMENTS}: firewall_ha.shared_gateway.primary is not an IP address") from None
    storage = load(tree, STORAGE)
    wanted = exports(storage)
    if not wanted:
        raise Missing(f"{STORAGE} lists no exports")
    address = storage_address(storage, segments)
    try:
        jumps = jump_hosts(load(tree, ACCESS))
    except ValueError as exc:
        raise Missing(f"{ACCESS}: {exc}") from None

    if not without_hosts and not group_hosts(inventory, "all"):
        check_hosts(inventory, domain, asker, without_hosts)  # says so before anything is asked
    results = check_hypervisors(nodes, domain, asker)
    results.append(check_firewall(gateway, jumps, asker))
    results += check_exports(address, wanted, nodes, domain, asker)
    return results + check_hosts(inventory, domain, asker, without_hosts)


def main(argv: list[str] | None = None, asker: Callable = ask) -> int:
    parser = argparse.ArgumentParser(description="Check the platform before a bootstrap; reads only.")
    parser.add_argument("--without-hosts", action="store_true", help="leave out the inventory's hosts, which aren't built yet")
    args = parser.parse_args(argv)
    config = checkout_paths.config_dir()
    checkout_paths.require_live(config)
    try:
        results = run(checkout_paths.tree(ROOT, config), args.without_hosts, asker)
    except Missing as exc:
        print(f"preflight: {exc}", file=sys.stderr)
        return 2
    for what, ok, text, _ in results:
        print(f"{'not asked' if ok is None else 'ok' if ok else 'FAILED':<10} {what}: {text}")
    failed, asked = sum(result.ok is False for result in results), sum(result.ok is not None for result in results)
    left = sum(result.count for result in results if result.ok is None)
    print("preflight: " + (f"{failed} of {asked} checks failed" if failed else f"all {asked} checks passed")
          + (f"; {left} not asked, see above" if left else "; nothing was left out"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
