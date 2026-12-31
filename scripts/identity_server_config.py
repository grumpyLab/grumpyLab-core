"""Validate the private LDAP settings in metadata/config/private/ldap/directory.yaml
against the VMs with the ldap role in hosts/infra/infra-vms.yaml and the DMZ in
metadata/networks/segments.yaml.

`validate(root)` returns (errors, pending) for a checkout or a
checkout_paths.Tree. Errors are malformed values; pending items are values still left empty with a DISCOVER:/DECIDE: comment, which the
production converge refuses to run without. `unknown_logins(root)` returns the warnings: login rules that cover no host.
"""

from __future__ import annotations

from collections import Counter
import ipaddress
from pathlib import Path, PurePosixPath
import re

import yaml

CONFIG = Path("metadata/config/private/ldap/directory.yaml")
VMS = Path("hosts/infra/infra-vms.yaml")
SEGMENTS = Path("metadata/networks/segments.yaml")
INVENTORY = Path("metadata/inventory/private/hosts.yml")
HOSTS = Path("metadata/config/shared/defaults/hosts.yaml")
AGENTS = Path("metadata/config/shared/defaults/agent-access.yaml")
PROFILES = ("production", "sandbox")
BASE_DN = re.compile(r"^dc=[a-z0-9-]+(,dc=[a-z0-9-]+)*$")
LDAPS_URI = re.compile(r"^ldaps://[a-z0-9][a-z0-9.-]*$")
HOST_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")
SCHEMA_NAME = re.compile(r"^[a-z0-9_-]+$")
GROUP_NAME = re.compile(r"^[a-z_][a-z0-9_-]*$")
# An inventory group (ldap_clients) or a host name (app01), as login_groups keys use them.
HOST_OR_GROUP = re.compile(r"^[a-z0-9_][a-z0-9_-]*$")
# No client is outside these, so the directory is never open to the internet.
RFC1918 = tuple(ipaddress.IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def _names(where: str, values, pattern: re.Pattern) -> list[str]:
    if not isinstance(values, list) or not values:
        return [f"{where}: list at least one value"]
    return [f"{where}: invalid value {value!r}" for value in values if not pattern.fullmatch(str(value))]


def _dmz(root: Path) -> ipaddress.IPv4Network:
    segments = (yaml.safe_load((root / SEGMENTS).read_text()) or {}).get("network_segments") or {}
    return ipaddress.IPv4Network(segments["dmz"]["cidr"])


def _directory(ldap: dict, dmz: ipaddress.IPv4Network) -> list[str]:
    base_dn = str(ldap.get("base_dn"))
    errors = [] if BASE_DN.fullmatch(base_dn) else [f"ldap.base_dn: invalid value {base_dn!r}"]
    errors += _names("ldap.uris", ldap.get("uris"), LDAPS_URI)
    for dn in ldap.get("bind_users") or []:
        if not str(dn).endswith(f",{base_dn}"):
            errors.append(f"ldap.bind_users: {dn!r} is outside {base_dn}")
    subnets = ldap.get("allowed_subnets")
    if not isinstance(subnets, list) or not subnets:
        errors.append("ldap.allowed_subnets: list at least one CIDR")
    for subnet in subnets or []:
        try:
            network = ipaddress.IPv4Network(str(subnet))
        except ValueError:
            errors.append(f"ldap.allowed_subnets: invalid value {subnet!r}")
            continue
        if not any(network.subnet_of(net) for net in RFC1918):
            errors.append(f"ldap.allowed_subnets: {subnet} is outside RFC 1918")
        # Any overlap: a wider network or a single DMZ host opens LDAP to the DMZ too.
        if network.overlaps(dmz):
            errors.append(f"ldap.allowed_subnets: {subnet} overlaps the DMZ ({dmz}), which gets no LDAP")
    return errors


def _server(server: dict, base_dn: str) -> list[str]:
    errors = []
    if not str(server.get("reader_dn")).endswith(f",{base_dn}"):
        errors.append(f"identity_server.reader_dn: must be inside {base_dn}")
    bind_dn = str(server.get("bind_dn"))
    if not bind_dn.endswith(f",{base_dn}"):
        errors.append(f"identity_server.bind_dn: must be inside {base_dn}")
    # The reader can read password hashes, so it must never be the clients' account.
    if bind_dn.lower() == str(server.get("reader_dn")).lower():
        errors.append("identity_server.bind_dn: must not be the reader account")
    for key in ("reader_dn_env", "reader_password_env"):
        if not ENV_NAME.fullmatch(str(server.get(key))):
            errors.append(f"identity_server.{key}: not an environment variable name")
    errors += _names("identity_server.tls_service_names", server.get("tls_service_names"), HOST_NAME)
    days = server.get("tls_min_days")
    if not isinstance(days, int) or isinstance(days, bool) or days < 1:
        errors.append("identity_server.tls_min_days: must be a positive whole number")
    return errors


def _production(profile: dict) -> tuple[list[str], list[str]]:
    where = "identity_server_profiles.production"
    schemas = profile.get("schemas")
    if schemas is None:
        return [], [f"{where}.schemas is not set (DISCOVER)"]
    return _names(f"{where}.schemas", schemas, SCHEMA_NAME), []


def _local_homes(root) -> list[str]:
    """The homes of Ansible's login and of the agents' accounts."""
    login, agents = ((yaml.safe_load((root / path).read_text()) or {}) if (root / path).exists() else {} for path in (HOSTS, AGENTS))
    return [f"/home/{(login.get('host_defaults') or {}).get('ansible_user') or 'ansible'}", f"{agents.get('agent_access_home_base') or '/local/home'}/agent-ro"]


def _client(client, local_homes) -> tuple[list[str], list[str]]:
    """identity_client, for the hosts with personal directory logins (role ldap_client). Optional:
    without it no host can be converged as a client."""
    if client is None:
        return [], []
    if not isinstance(client, dict):
        return ["identity_client: must be a mapping"], []
    errors = [] if ENV_NAME.fullmatch(str(client.get("bind_password_env"))) else [
        "identity_client.bind_password_env: not an environment variable name"]
    pending = []
    group = client.get("admin_group")
    if group is None:
        pending.append("identity_client.admin_group is not set (DECIDE; \"\" gives nobody sudo)")
    elif group != "" and not GROUP_NAME.fullmatch(str(group)):
        errors.append(f"identity_client.admin_group: invalid group name {group!r}")
    lowest, homes = client.get("min_id", 65536), client.get("homes", {})
    if type(lowest) is not int or not 1000 < lowest <= 65536:
        errors.append("identity_client.min_id: must be a number from 1001 to 65536")
    if homes != {} and not (isinstance(homes, dict) and set(homes) == {"mountpoint", "source"} and str(homes["mountpoint"]).startswith("/")):
        errors.append("identity_client.homes: must have mountpoint, a whole path, and source, server:/export")
    elif homes and any(PurePosixPath(here).is_relative_to(homes["mountpoint"]) for here in local_homes):
        errors.append(f"identity_client.homes.mountpoint: {homes['mountpoint']} holds the home of Ansible's login or the agents', and the share would hide it")
    # Inventory group or host name -> the directory groups that may log in there.
    logins = client.get("login_groups")
    if logins is None:
        pending.append("identity_client.login_groups is not set (DECIDE: which directory groups may log in where)")
    elif not isinstance(logins, dict):
        errors.append("identity_client.login_groups: map inventory groups or host names to lists of directory groups")
    else:
        for where, groups in logins.items():
            if not HOST_OR_GROUP.fullmatch(str(where)):
                errors.append(f"identity_client.login_groups: invalid inventory group or host name {where!r}"
                              + (": a key has no dots; name one of the host's inventory groups instead" if "." in str(where) else ""))
            if not isinstance(groups, list) or not all(GROUP_NAME.fullmatch(str(g)) for g in groups):
                errors.append(f"identity_client.login_groups.{where}: must be a list of directory group names")
    return errors, pending


def _inventory_names(root: Path) -> set[str]:
    """Every group and host of the inventory, at any depth. Not `all`: Ansible never lists it among a host's groups."""
    path = root / INVENTORY
    names: set[str] = set()

    def walk(group) -> None:
        group = group or {}
        names.update(group.get("hosts") or {})
        for name, child in (group.get("children") or {}).items():
            names.add(name)
            walk(child)

    walk((yaml.safe_load(path.read_text()) or {}).get("all") if path.exists() else None)
    return names


def unknown_logins(root: Path) -> list[str]:
    """login_groups keys that name nothing in the inventory, so that they let nobody in anywhere."""
    client = (yaml.safe_load((root / CONFIG).read_text()) or {}).get("identity_client")
    logins = client.get("login_groups") if isinstance(client, dict) else None
    if not isinstance(logins, dict):
        return []
    known = _inventory_names(root)
    return [f"directory.yaml: identity_client.login_groups.{key}: the inventory has no group or host of this name, so it covers no host"
            for key in logins if key not in known and HOST_OR_GROUP.fullmatch(str(key))]


def validate(root: Path) -> tuple[list[str], list[str]]:
    config = yaml.safe_load((root / CONFIG).read_text()) or {}
    vms = [vm for vm in (yaml.safe_load((root / VMS).read_text()) or {}).get("infra_vms") or []
           if "ldap" in vm.get("roles", [])]
    errors = _directory(config.get("ldap") or {}, _dmz(root))
    errors += _server(config.get("identity_server") or {}, str((config.get("ldap") or {}).get("base_dn")))

    # The last octet is each server's replication ID.
    octets = Counter(str(vm["address"]).rsplit(".", 1)[-1] for vm in vms if vm.get("address"))
    errors += [f"{VMS}: two ldap VMs have an address ending in .{octet}, which is their server ID"
               for octet, count in octets.items() if count > 1]

    profiles = config.get("identity_server_profiles") or {}
    errors += [f"identity_server_profiles.{name}: missing" for name in PROFILES if name not in profiles]
    pending: list[str] = []
    if "production" in profiles:
        found, pending = _production(profiles["production"])
        errors += found
    if "sandbox" in profiles:
        errors += _names("identity_server_profiles.sandbox.schemas", profiles["sandbox"].get("schemas"), SCHEMA_NAME)
    found, waiting = _client(config.get("identity_client"), _local_homes(root))
    errors += found
    pending += waiting
    return [f"directory.yaml: {error}" for error in errors], [f"directory.yaml: {item}" for item in pending]
