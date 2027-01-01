"""Run a repository playbook against one agent sandbox guest (Tier 2).

`sandbox converge` is the only path for Ansible onto sandbox guests that runs
without a prompt, so it refuses anything that is not plainly a sandbox guest:

- the name must be `sbx-*` and appear in the generated SSH config written by
  `sandbox ssh-config` (host keys read out of band through the guest agent);
- the guest's address in that config must be inside the nested NAT subnet
  (`inner.nat.cidr` in agent-sandbox.yaml);
- the playbook must be a file directly under orchestration/ansible/playbooks;
- the inventory is generated with only that guest, reached with the agent SSH
  configuration and strict host key checking, and the run is limited to it.

Only a fixed set of ansible-playbook options passes through (check mode, extra
variables, tags, verbosity), so an inventory, connection, or limit override
cannot widen the run; extra variables may not name `ansible_*` variables,
load a file, or hold a template, which Ansible would evaluate here.
"""

from __future__ import annotations

from dataclasses import dataclass
import ipaddress
import json
from pathlib import Path
import re
import tempfile
from typing import Callable

import yaml

from checkout_paths import tree
from proxmox_config import ROOT, Config, ssh_env
from sandbox_vms import TEST_NETWORK

GUEST_NAME = re.compile(r"^sbx-[a-z0-9][a-z0-9-]{0,62}$")
PLAYBOOK_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*\.ya?ml$")
GROUP_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
PLAYBOOK_DIR = "orchestration/ansible/playbooks"
AGENT_SSH_CONFIG = "metadata/config/private/ssh/agent_ssh_config"
# Implicit groups and patterns that would not place the guest in a real group.
IMPLICIT_GROUPS = {"all", "ungrouped", "localhost"}

# Every guest is in it, as every real host with the base is. Otherwise
# converge-base.yml with another --group would match no host and pass.
BASE_GROUP = "managed_linux"


class ConvergeError(RuntimeError):
    pass


@dataclass
class ConvergePlan:
    guest: str
    address: str
    playbook: Path
    groups: list[str]
    inventory: dict
    argv: list[str]


def generated_hosts(path: Path, option: str = "hostname") -> dict[str, str]:
    """Map `Host` names to `HostName` addresses, or to another option, in a generated SSH config."""
    hosts: dict[str, str] = {}
    if not path.exists():
        return hosts
    current: list[str] = []
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, _, value = line.partition(" ")
        key, value = key.lower(), value.strip()
        if key == "host":
            current = value.split()
        elif key == option:
            for name in current:
                hosts.setdefault(name, value)
    return hosts


def playbook_groups(playbook: Path) -> list[str]:
    """Inventory groups named by the plays' `hosts:` patterns, in order.

    An import of converge-base.yml names its group in `base_hosts`. A templated
    pattern gives the group in its `default('...')`, if it has one."""
    plays = yaml.safe_load(playbook.read_text()) or []
    if not isinstance(plays, list):
        raise ConvergeError(f"{playbook.name}: expected a list of plays")
    groups: list[str] = []
    for play in plays:
        if not isinstance(play, dict):
            continue
        hosts = play.get("hosts") or (play.get("vars") or {}).get("base_hosts", "")
        if "{{" in str(hosts):
            hosts = re.findall(r"default\('([^']+)'\)", str(hosts))
        patterns = hosts if isinstance(hosts, list) else re.split(r"[,:]", str(hosts))
        for pattern in patterns:
            name = str(pattern).strip().lstrip("&!")
            if GROUP_NAME.fullmatch(name) and name not in IMPLICIT_GROUPS and name not in groups:
                groups.append(name)
    return groups


def resolve_guest(config: Config, guest: str, root: Path) -> str:
    """The guest's address, or a refusal: shared by converge, exec, and copy."""
    if not GUEST_NAME.fullmatch(guest):
        raise ConvergeError(f"refusing {guest!r}: only sbx-* sandbox guests are allowed")
    inner = config.sandbox["inner"]
    hosts = generated_hosts(tree(root) / inner["ssh_config"])
    if guest not in hosts:
        raise ConvergeError(f"{guest} is not in {inner['ssh_config']}; "
                            "run `sandbox ssh-config` once the guest is running")
    address = hosts[guest]
    try:
        inside = (ipaddress.ip_address(address) in ipaddress.ip_network(inner["nat"]["cidr"])
                  and address != inner["nat"]["gateway"])  # the sandbox host itself
    except ValueError:
        inside = False
    if not inside and _on_test_network(address):
        raise ConvergeError(f"refusing {guest}: it is on the isolated test network alone, where no playbook finds its "
                            "packages; create it with --network both")
    if not inside:
        raise ConvergeError(f"refusing {guest}: address {address} is outside the sandbox NAT subnet "
                            f"{inner['nat']['cidr']}")
    return address


def _on_test_network(address: str) -> bool:
    try:
        return ipaddress.ip_address(address) in TEST_NETWORK
    except ValueError:
        return False


def resolve_way(config: Config, guest: str, root: Path) -> tuple[str, tuple[str, str] | None]:
    """The guest's address and, on the test network alone, the name and address of the guest before it."""
    path = tree(root) / config.sandbox["inner"]["ssh_config"]
    address, through = generated_hosts(path).get(guest, ""), generated_hosts(path, "proxyjump").get(guest)
    if GUEST_NAME.fullmatch(guest) and through and _on_test_network(address):
        return address, (through, resolve_guest(config, through, root))  # that one is in the NAT network
    return resolve_guest(config, guest, root), None


TEMPLATE = re.compile(r"\{[{%]")


def _strings(data: object):
    if isinstance(data, str):
        yield data
    elif isinstance(data, dict):
        for key, item in data.items():
            yield from _strings(key)
            yield from _strings(item)
    elif isinstance(data, list):
        for item in data:
            yield from _strings(item)


def check_extra_vars(value: str) -> None:
    """Refuse an extra variable that could widen the run or run a command on the controller.

    Extra variables win over inventory variables, so they could redirect the
    connection (ansible_host, ansible_ssh_common_args, ...). And Ansible
    evaluates a template in them on the controller, where a lookup such as
    `pipe` runs a command. The check reads the value as Ansible does: a value
    that starts with { or [ as YAML, after its escapes are decoded; anything
    else as key=value, where a backslash is refused because an escape could
    spell either.
    """
    if value.lstrip().startswith("@"):
        raise ConvergeError(f"refusing extra variables {value!r}: no files")
    texts = [value]
    if value[:1] in ("{", "["):
        try:
            texts += list(_strings(yaml.safe_load(value)))
        except yaml.YAMLError:
            raise ConvergeError(f"refusing extra variables {value!r}: not plain YAML or JSON") from None
    elif "\\" in value:
        raise ConvergeError(f"refusing extra variables {value!r}: no backslashes in key=value form")
    if any("ansible_" in text for text in texts):
        raise ConvergeError(f"refusing extra variables {value!r}: no ansible_* variables")
    if any(TEMPLATE.search(text) for text in texts):
        raise ConvergeError(f"refusing extra variables {value!r}: no templates ({{{{ or {{%), which Ansible "
                            "would evaluate on this machine")


def plan_converge(config: Config, guest: str, playbook: str, *, groups: list[str] | None = None,
                  check: bool = False, extra_vars: list[str] | None = None, tags: str | None = None,
                  verbosity: int = 0, root: Path | None = None) -> ConvergePlan:
    """Validate the request and build the inventory and ansible-playbook argv."""
    root = root or config.root
    address = resolve_guest(config, guest, root)
    if not PLAYBOOK_NAME.fullmatch(playbook):
        raise ConvergeError(f"refusing playbook {playbook!r}: give a file name under {PLAYBOOK_DIR}")
    path = root / PLAYBOOK_DIR / playbook
    if not path.is_file():
        raise ConvergeError(f"no playbook {PLAYBOOK_DIR}/{playbook}")
    groups = list(groups) if groups else playbook_groups(path)
    for group in groups:
        if not GROUP_NAME.fullmatch(group) or group in IMPLICIT_GROUPS:
            raise ConvergeError(f"invalid group {group!r}")
    if not groups:
        raise ConvergeError(f"{playbook} names no inventory group; pass --group")
    host_vars = {
        "ansible_host": guest,
        "ansible_ssh_common_args": f"-F {tree(root) / AGENT_SSH_CONFIG}",
        # Whatever the settings say: with the check off, Ansible would add
        # StrictHostKeyChecking=no and override the pinned keys.
        "ansible_host_key_checking": True,
        "sandbox_guest": True,
    }
    inventory = {"all": {"hosts": {guest: host_vars},
                         "children": {group: {"hosts": {guest: {}}} for group in [BASE_GROUP, *groups]}}}
    argv = ["ansible-playbook", "--limit", guest, str(path),
            "-e", f"@{root / PLAYBOOK_DIR / 'vars/own-connections.yml'}"]
    if check:
        argv += ["--check", "--diff"]
    for value in extra_vars or []:
        check_extra_vars(value)
        argv += ["--extra-vars", value]
    if tags:
        argv += ["--tags", tags]
    if verbosity:
        argv.append("-" + "v" * min(verbosity, 4))
    return ConvergePlan(guest, address, path, groups, inventory, argv)


def run_converge(plan: ConvergePlan, runner: Callable[..., object], *, root: Path = ROOT,
                 environ: dict | None = None) -> int:
    """Write the inventory to a temporary file and run ansible-playbook."""
    env = ssh_env(environ, root)
    # This checkout's config and roles, even when the environment (the toolbox)
    # names the main checkout's.
    env["ANSIBLE_CONFIG"] = str(root / "orchestration/ansible/ansible.cfg")
    env["ANSIBLE_HOST_KEY_CHECKING"] = "True"
    with tempfile.TemporaryDirectory(prefix="sandbox-converge-") as tmp:
        inventory = Path(tmp) / "inventory.json"
        inventory.write_text(json.dumps(plan.inventory))
        argv = plan.argv[:1] + ["-i", str(inventory)] + plan.argv[1:]
        result = runner(argv, env=env, check=False)
        return int(getattr(result, "returncode", 1))
