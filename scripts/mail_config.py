"""Check the mail settings offline: metadata/config/private/mail.yaml, against the inventory and the secrets catalog.

`validate(root)` returns the errors, none for a configuration without the file. `make config-validate` runs this.
Every host of the group managed_linux is in the group mail_relays, or left out with a reason.
"""

from __future__ import annotations

import ipaddress
from pathlib import Path
import re

import yaml

from secrets_manager_catalog import catalog_keys

CATALOG = Path("metadata/config/shared/secrets-manager-catalog.yaml")
CONFIG = Path("metadata/config/private/mail.yaml")
INVENTORY = Path("metadata/inventory/private/hosts.yml")
NAME = re.compile(r"([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]([a-z0-9-]*[a-z0-9])?")
ENV_NAME = re.compile(r"[A-Z][A-Z0-9_]*")
HUB = {"provider", "recipients", "return_address"}
ADDRESS = re.compile(r"[A-Za-z0-9._+-]+@" + NAME.pattern)


def _load(path) -> dict:
    return (yaml.safe_load(path.read_text()) or {}) if path.exists() else {}


def members(inventory: dict, wanted: str) -> set[str]:
    """The hosts of an inventory group, its child groups included. A group's parts may be in several places."""
    hosts: dict[str, set] = {}
    children: dict[str, set] = {}

    def read(name: str, group) -> None:
        group = group or {}
        hosts.setdefault(name, set()).update(group.get("hosts") or {})
        for child, content in (group.get("children") or {}).items():
            children.setdefault(name, set()).add(child)
            read(child, content)

    def below(name: str, seen: frozenset = frozenset()) -> set:
        return hosts.get(name, set()).union(*(below(child, seen | {name}) for child in children.get(name, ()) if child not in seen))

    read("all", inventory.get("all"))
    return below(wanted)


def _container_errors(host: str, settings) -> list[str]:
    where = f"containers.{host}"
    if not isinstance(settings, dict) or set(settings) != {"address", "network"}:
        return [f"{where}: give address, the host's own in its containers' network, and network"]
    try:
        address, network = ipaddress.IPv4Address(str(settings["address"])), ipaddress.IPv4Network(str(settings["network"]))
    except ValueError:
        return [f"{where}: address and network must be IPv4"]
    errors = [] if address in network else [f"{where}: {address} isn't in {network}"]
    # Otherwise the relay would send mail for other machines.
    return errors + ([] if network.is_private and network.prefixlen >= 16 else [f"{where}: {network} is too wide for a container network"])


def _hub_errors(mail: dict) -> list[str]:
    """What the hub itself needs; none of it while the hub isn't set up yet."""
    if not HUB & set(mail):
        return []
    provider, recipients, found = mail.get("provider"), mail.get("recipients") or [], []
    if not isinstance(provider, dict) or set(provider) - {"port"} != {"server", "user_env", "password_env"}:
        found.append("provider: give server, user_env and password_env, and port if it isn't 587")
    else:
        if not NAME.fullmatch(str(provider["server"])):
            found.append("provider.server: must be the server's full name, which its certificate has")
        if type(provider.get("port", 587)) is not int or provider.get("port", 587) not in (587, 2587):
            found.append("provider.port: must be 587 or 2587, where the connection starts and then turns to TLS")
        found += [f"provider.{key}: must name the secret, never hold it" for key in ("user_env", "password_env") if not ENV_NAME.fullmatch(str(provider[key]))]
    if not ADDRESS.fullmatch(str(mail.get("return_address"))):
        found.append("return_address: must be one address, where a failed mail goes")
    if not isinstance(recipients, list) or not all(ADDRESS.fullmatch(str(one)) for one in recipients):
        found.append("recipients: list single addresses, never a whole domain")
    elif mail.get("root_to") and mail["root_to"] not in recipients:
        found.append("root_to: isn't in recipients, so the hub would refuse root's mail")
    return found


def errors(mail, relays: set[str], managed: set[str]) -> list[str]:
    if not isinstance(mail, dict) or set(mail) - {"hub", "root_to", "left_out", "containers"} - HUB:
        return ["use only hub, root_to, left_out, containers, provider, recipients and return_address"]
    hub, found = mail.get("hub"), []
    if not isinstance(hub, dict) or set(hub) - {"name", "port"} or not NAME.fullmatch(str(hub.get("name"))):
        found.append("hub: give name, the hub's full name, and port if it isn't 8025")
    elif type(hub.get("port", 8025)) is not int or not 0 < hub.get("port", 8025) < 65536:
        found.append("hub.port: must be a port number")
    if mail.get("root_to") is not None and not ADDRESS.fullmatch(str(mail["root_to"])):
        found.append("root_to: must be one address, or empty to keep root's mail on each host")
    left_out = mail.get("left_out") or {}
    found += [f"left_out.{host}: " + ("managed_linux has no such host" if host not in managed else "say why")
              for host, reason in left_out.items() if host not in managed or not str(reason or "").strip()]
    found += [f"{host} is in the group mail_relays and in left_out" for host in sorted(relays & set(left_out))]
    found += [f"{host} is neither in the group mail_relays nor in left_out" for host in sorted(managed - relays - set(left_out))]
    found += [f"{host} is in mail_relays but not in managed_linux" for host in sorted(relays - managed)]
    for host, settings in (mail.get("containers") or {}).items():
        found += [f"containers.{host}: isn't in the group mail_relays"] if host not in relays else _container_errors(host, settings)
    return found + _hub_errors(mail)


def validate(root) -> list[str]:
    if not (root / CONFIG).exists():
        return []
    inventory, mail = _load(root / INVENTORY), _load(root / CONFIG).get("mail")
    found = errors(mail, members(inventory, "mail_relays"), members(inventory, "managed_linux"))
    if not found and mail.get("provider"):
        # make mail-hub-converge fetches the secrets of these names, so they must be in the catalog.
        known = catalog_keys(root / CATALOG)
        found = [f"provider.{key}: {mail['provider'][key]} is not in the secrets catalog" for key in ("user_env", "password_env") if mail["provider"][key] not in known]
        if len(members(inventory, "mail_hub")) != 1:
            found.append("the inventory needs a group mail_hub with exactly one host")
    return [f"mail.yaml: {error}" for error in found]
