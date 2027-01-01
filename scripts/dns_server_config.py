"""Validate the private DNS settings and the machines that host them:
metadata/config/private/dns-server.yaml, hosts/infra/infra-vms.yaml, and the physical
secondaries in the optional hosts/infra/infra-physical.yaml.

`validate(root)` returns (errors, pending) for a checkout or a
checkout_paths.Tree. Errors are malformed values; pending items are values still left empty with a DISCOVER:/DECIDE: comment, which the
production converge refuses to run without.
"""

from __future__ import annotations

import ipaddress
from pathlib import Path
import re

import yaml

from checkout_paths import named_file, tree, yaml_problem
from operators_config import inventory

CONFIG = Path("metadata/config/private/dns-server.yaml")
VMS = Path("hosts/infra/infra-vms.yaml")
HOSTS = Path("hosts/infra/infra-physical.yaml")
OCTODNS = Path("services/dns/config.yaml")
DOMAIN_DEFAULTS = Path("metadata/config/shared/defaults/services.yaml")
SEGMENTS = Path("metadata/networks/segments.yaml")
INFRA_ROLES = ("dns-primary", "dns-secondary", "ldap")
POOLS = ("foundation", "production")
# Keys the private Terraform root reads from each VM (vms.tf); protection and
# size_overrides are optional. Sizes are checked by vm_size_classes.py.
VM_KEYS = ("name", "name_confirmed", "fqdn", "roles", "segment", "template_image", "pool", "node",
           "address", "vmid", "size_class", "datastore_id")
# A physical host is always a secondary.
HOST_KEYS = ("name", "fqdn", "roles", "segment", "address", "host_type", "location")
HOST_OPTIONAL = ("service_addresses",)
# Record types the bind9_server zone template renders.
RECORD_TYPES = {"A", "AAAA", "CNAME", "MX", "NS", "PTR", "SRV", "TXT"}
PROFILES = ("production", "sandbox")
# BIND's built-in policies the bind9_server role takes (none: no signing).
DNSSEC_POLICIES = ("none", "default", "insecure")
ABSOLUTE_NAME = re.compile(r"^[A-Za-z0-9_.-]+\.$")
HOST_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")
# A public name without the trailing dot, as the validate playbook passes to dig.
PUBLIC_NAME = re.compile(r"^([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}$")
KEY_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
KEY_ALGORITHM = re.compile(r"^hmac-sha(224|256|384|512)$")
# The service names that service_names derives from the roles: the n-th DNS VM's
# and the n-th LDAP VM's, counting from 1. Any installation gets the same ones.
DERIVED_NAMES = {"dns": "ns{}", "ldap": "ldap{:02d}"}
DERIVED_MAX = 99  # more servers of one kind than any installation runs
# With recursion on, every query source must be inside these (no open resolver).
RFC1918 = tuple(ipaddress.IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def _entries(entry) -> list[dict]:
    return [entry] if isinstance(entry, dict) else list(entry or [])


def _zone_errors(root: Path, zones) -> tuple[list[str], dict[str, dict]]:
    errors: list[str] = []
    loaded: dict[str, dict] = {}
    if not isinstance(zones, list) or not zones:
        return ["zones: list at least one zone"], loaded
    for zone in zones:
        name = zone.get("name") if isinstance(zone, dict) else None
        if not name or not isinstance(name, str) or name.endswith("."):
            errors.append(f"zones: invalid zone name {name!r} (no trailing dot)")
            continue
        try:
            source = named_file(root, zone.get("source"), (".yaml", ".yml"))
        except ValueError as exc:
            errors.append(f"zone {name}: source {exc}")
            continue
        if not source.is_file():
            errors.append(f"zone {name}: source {zone['source']!r} does not exist")
            continue
        try:
            records = yaml.safe_load(source.read_text()) or {}
        except yaml.YAMLError as exc:
            errors.append(f"zone {name}: source {zone['source']!r} is {yaml_problem(exc)}")
            continue
        if not isinstance(records, dict):
            errors.append(f"zone {name}: source is not a mapping of records")
            continue
        for owner, entry in records.items():
            for record in _entries(entry):
                rtype = record.get("type") if isinstance(record, dict) else None
                if rtype not in RECORD_TYPES:
                    errors.append(f"zone {name}: record {owner!r} has unsupported type {rtype!r}")
        loaded[name] = records
    return errors, loaded


def _network_errors(label: str, values, kind) -> list[str]:
    errors = []
    if not isinstance(values, list):
        return [f"{label}: expected a list"]
    for value in values:
        try:
            kind(str(value))
        except ValueError:
            errors.append(f"{label}: invalid value {value!r}")
    return errors


def _profile(name: str, profile) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    pending: list[str] = []
    where = f"profiles.{name}"
    if not isinstance(profile, dict):
        return [f"{where}: missing"], pending
    for field in ("name", "fqdn", "address", "secondaries"):
        if field in profile:
            errors.append(f"{where}.{field}: servers and peers belong in {VMS}")

    rname = profile.get("soa_rname")
    if rname is None:
        pending.append(f"dns-server.yaml {where}.soa_rname is not set (DISCOVER)")
    elif not ABSOLUTE_NAME.fullmatch(str(rname)):
        errors.append(f"{where}.soa_rname: must be an absolute name ending in a dot")

    recursion = profile.get("recursion")
    if recursion is None:
        pending.append(f"dns-server.yaml {where}.recursion is not set (DECIDE)")
    elif not isinstance(recursion, bool):
        errors.append(f"{where}.recursion: must be true or false")

    if "query_sources" in profile:
        sources = profile["query_sources"]
        source_errors = _network_errors(f"{where}.query_sources", sources, ipaddress.IPv4Network)
        errors += source_errors
        if not sources:
            errors.append(f"{where}.query_sources: list at least one CIDR")
        elif recursion is True and not source_errors:
            # Recursion is for internal clients only, never an open resolver.
            public = [str(cidr) for cidr in sources
                      if not any(ipaddress.IPv4Network(str(cidr)).subnet_of(net) for net in RFC1918)]
            if public:
                errors.append(f"{where}.query_sources: recursion is on, so every source must be "
                              f"inside RFC 1918, not {', '.join(public)} (no open resolver)")
    elif name == "production":
        errors.append(f"{where}.query_sources: missing")
    forwarders = profile.get("forwarders", [])
    if forwarders is None:
        if recursion is not False:
            pending.append(f"dns-server.yaml {where}.forwarders is not set; [] means full recursion (DISCOVER)")
        forwarders = []
    errors += _network_errors(f"{where}.forwarders", forwarders, ipaddress.IPv4Address)
    if forwarders and recursion is False:
        errors.append(f"{where}.forwarders: set only with recursion")

    key = profile.get("update_key")
    if not isinstance(key, dict):
        errors.append(f"{where}.update_key: missing")
    elif key.get("generate"):
        if not KEY_NAME.fullmatch(str(key.get("name", ""))):
            errors.append(f"{where}.update_key.name: invalid key name")
        if not KEY_ALGORITHM.fullmatch(str(key.get("algorithm", ""))):
            errors.append(f"{where}.update_key.algorithm: use hmac-sha224/256/384/512")
        if "secret" in key:
            errors.append(f"{where}.update_key: the primary makes the key; never values here")
    else:
        for field in ("name_env", "secret_env", "algorithm_env"):
            if not ENV_NAME.fullmatch(str(key.get(field, ""))):
                errors.append(f"{where}.update_key.{field}: give an environment variable name")
        if "secret" in key or "name" in key:
            errors.append(f"{where}.update_key: name environment variables only, never values")

    # Optional: without it, transfers between the servers are limited by address.
    transfer = profile.get("transfer_key")
    if transfer is not None:
        if name != "production":
            errors.append(f"{where}.transfer_key: only production has one; a sandbox test gets a throwaway key")
        elif not isinstance(transfer, dict) or set(transfer) != {"name", "algorithm"}:
            errors.append(f"{where}.transfer_key: give name and algorithm; the primary makes the key, never values here")
        else:
            if not KEY_NAME.fullmatch(str(transfer["name"])):
                errors.append(f"{where}.transfer_key.name: invalid key name")
            elif isinstance(key, dict) and transfer["name"] == key.get("name"):
                errors.append(f"{where}.transfer_key.name: the update key has that name; this one may not change a zone")
            if not KEY_ALGORITHM.fullmatch(str(transfer["algorithm"])):
                errors.append(f"{where}.transfer_key.algorithm: use hmac-sha224/256/384/512")

    policy = profile.get("dnssec_policy", "none")
    if policy not in DNSSEC_POLICIES:
        errors.append(f"{where}.dnssec_policy: use {', '.join(DNSSEC_POLICIES)}")

    if name == "production" and not profile.get("validate_clients"):
        pending.append(f"dns-server.yaml {where}.validate_clients is empty (DECIDE)")
    return errors, pending


def _reverse_errors(reverse, zones: dict) -> list[str]:
    if reverse is None:
        return []
    if not isinstance(reverse, dict):
        return ["reverse_zones: expected a mapping"]
    errors = []
    if reverse.get("from") not in zones:
        errors.append(f"reverse_zones.from: {reverse.get('from')!r} is not one of the zones")
    nets = []
    for value in reverse.get("networks") or []:
        try:
            net = ipaddress.IPv4Network(str(value))
        except ValueError:
            errors.append(f"reverse_zones.networks: invalid network {value!r}")
            continue
        if net.prefixlen not in (8, 16, 24):
            errors.append(f"reverse_zones.networks: {value} must be a /8, /16 or /24")
        if any(net.overlaps(other) for other in nets):
            errors.append(f"reverse_zones.networks: {value} overlaps another network")
        nets.append(net)
    for address, target in (reverse.get("ptr_names") or {}).items():
        try:
            ipaddress.IPv4Address(str(address))
        except ValueError:
            errors.append(f"reverse_zones.ptr_names: invalid address {address!r}")
        if not ABSOLUTE_NAME.fullmatch(str(target)):
            errors.append(f"reverse_zones.ptr_names.{address}: must be an absolute name ending in a dot")
    return errors


def load_vms(root: Path) -> list:
    path = root / VMS
    if not path.exists():
        return []
    return (yaml.safe_load(path.read_text()) or {}).get("infra_vms") or []


def load_physical(root: Path) -> list:
    path = root / HOSTS
    if not path.exists():
        return []
    data = yaml.safe_load(path.read_text()) or {}
    return data.get("infra_physical_hosts") or [] if isinstance(data, dict) else []  # validate refuses another shape


def load_machines(root: Path) -> list:
    """Everything with a DNS or LDAP role: the VMs, then the physical hosts. A list of another shape is validate's to refuse."""
    return [machine for found in (load_vms(root), load_physical(root)) if isinstance(found, list)
            for machine in found if isinstance(machine, dict)]


def private_domain(root: Path) -> str:
    """The installation's private domain (defaults.private_domain in the shared services defaults)."""
    data = yaml.safe_load((root / DOMAIN_DEFAULTS).read_text()) or {}
    return data["defaults"]["private_domain"]


def service_names(vms: list, zone: str) -> dict[str, dict]:
    """Service names derived from roles: {name: {"type": "A"|"CNAME", "value": ...}}.

    DNS servers in list order, primaries first and physical hosts last, are ns1, ns2, ... as A records on
    the VM's first service address, or else its address (the zone's NS records
    name them, and an NS target may not be a CNAME); ldap VMs are ldapNN (counting from 01) as CNAMEs to the VM.
    """
    names: dict[str, dict] = {}
    vms = [vm for vm in vms if isinstance(vm, dict)]
    dns = [vm for vm in vms if "dns-primary" in (vm.get("roles") or [])]
    dns += [vm for vm in vms if "dns-secondary" in (vm.get("roles") or []) and vm not in dns]
    for index, vm in enumerate(dns, 1):
        # A service address, when the VM has one, carries the name: it can move to
        # another VM without the name changing (service_addresses in the VM data).
        service = vm.get("service_addresses")
        address = service[0] if isinstance(service, list) and service else vm.get("address")
        names[DERIVED_NAMES["dns"].format(index)] = {"type": "A", "value": address, "vm": vm.get("name")}
    for index, vm in enumerate((vm for vm in vms if "ldap" in (vm.get("roles") or [])), 1):
        names[DERIVED_NAMES["ldap"].format(index)] = {"type": "CNAME", "value": f"{vm.get('name')}.{zone}.", "vm": vm.get("name")}
    return names


def derived_name(name: str) -> bool:
    """Whether a short name is one that service_names derives, such as ldap01: a name of the core's, not a lab's."""
    return any(name == form.format(index) for form in DERIVED_NAMES.values() for index in range(1, DERIVED_MAX + 1))


def _vms(root: Path) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    pending: list[str] = []
    if not (root / VMS).exists():
        return [f"missing {VMS}"], pending
    raw = (yaml.safe_load((root / VMS).read_text()) or {}).get("infra_vms", "missing")
    if not isinstance(raw, list):
        return [f"{VMS}: infra_vms must be a list (infra_vms: [] when empty)"], pending
    vms = raw
    if not vms:
        return errors, pending
    domain = private_domain(root)
    segments = {}
    if (root / SEGMENTS).exists():
        segments = (yaml.safe_load((root / SEGMENTS).read_text()) or {}).get("network_segments") or {}
    seen: dict[str, set] = {"name": set(), "address": set(), "vmid": set()}
    service_seen: set[str] = set()
    primary_nodes, secondary_nodes = set(), set()
    for vm in vms:
        if not isinstance(vm, dict):
            errors.append(f"{VMS}: each VM must be a mapping")
            continue
        name = str(vm.get("name", ""))
        where = f"{VMS} {name or '?'}"
        missing = [key for key in VM_KEYS if key not in vm]
        if missing:
            errors.append(f"{where}: missing keys {', '.join(missing)}")
        if not HOST_NAME.fullmatch(name):
            errors.append(f"{where}: invalid host name {name!r}")
        if vm.get("fqdn") != f"{name}.{domain}":
            errors.append(f"{where}.fqdn: must be {name}.{domain}")
        if vm.get("name_confirmed") is not True:
            pending.append(f"{where}.name is a proposal; set name_confirmed: true once decided (DECIDE)")
        roles = vm.get("roles")
        if not isinstance(roles, list) or not roles:
            errors.append(f"{where}.roles: list at least one of {', '.join(INFRA_ROLES)}")
            roles = []
        for role in roles:
            if role not in INFRA_ROLES:
                errors.append(f"{where}.roles: unknown role {role!r} (use {', '.join(INFRA_ROLES)})")
        if "dns-primary" in roles and "dns-secondary" in roles:
            errors.append(f"{where}.roles: a VM is dns-primary or dns-secondary, not both")
        if vm.get("pool") not in POOLS:
            errors.append(f"{where}.pool: use {' or '.join(POOLS)}")
        if not isinstance(vm.get("protection", True), bool):
            errors.append(f"{where}.protection: must be true or false (default true)")
        for field in ("node", "address", "vmid"):
            if vm.get(field) is None:
                pending.append(f"{where}.{field} is not set (DECIDE)")
        address = vm.get("address")
        if address is not None:
            try:
                parsed = ipaddress.IPv4Address(str(address))
            except ValueError:
                errors.append(f"{where}.address: invalid IPv4 address {address!r}")
            else:
                cidr = (segments.get(vm.get("segment")) or {}).get("cidr")
                if cidr and parsed not in ipaddress.IPv4Network(cidr):
                    errors.append(f"{where}.address: {address} is outside segment {vm.get('segment')} ({cidr})")
        service = vm.get("service_addresses", [])
        if not isinstance(service, list):
            errors.append(f"{where}.service_addresses: must be a list of IPv4 addresses")
            service = []
        for value in service:
            try:
                parsed = ipaddress.IPv4Address(str(value))
            except ValueError:
                errors.append(f"{where}.service_addresses: invalid IPv4 address {value!r}")
                continue
            cidr = (segments.get(vm.get("segment")) or {}).get("cidr")
            if cidr and parsed not in ipaddress.IPv4Network(cidr):
                errors.append(f"{where}.service_addresses: {value} is outside segment {vm.get('segment')} ({cidr})")
            if str(value) in service_seen:
                errors.append(f"{where}.service_addresses: {value} is used by another VM")
            service_seen.add(str(value))
        if not vm.get("template_image") or not vm.get("datastore_id"):
            errors.append(f"{where}: set template_image and datastore_id")
        vmid = vm.get("vmid")
        if vmid is not None and (not isinstance(vmid, int) or vmid < 100):
            errors.append(f"{where}.vmid: must be an integer of 100 or more")
        for field in ("name", "address", "vmid"):
            value = vm.get(field)
            if value is not None:
                if value in seen[field]:
                    errors.append(f"{where}.{field}: {value!r} is used by another VM")
                seen[field].add(value)
        node = vm.get("node")
        if node is not None:
            if "dns-primary" in roles:
                primary_nodes.add(node)
            elif "dns-secondary" in roles:
                secondary_nodes.add(node)
    if not any(isinstance(vm, dict) and "dns-primary" in (vm.get("roles") or []) for vm in vms):
        errors.append(f"{VMS}: give at least one VM the dns-primary role")
    for value in sorted(service_seen & {str(address) for address in seen["address"]}):
        errors.append(f"{VMS}: service address {value} is also a VM's own address")
    if primary_nodes & secondary_nodes:
        errors.append(f"{VMS}: a DNS secondary shares a Proxmox node with a primary "
                      f"({', '.join(sorted(primary_nodes & secondary_nodes))})")
    return errors, pending


def _physical(root: Path) -> list[str]:
    """hosts/infra/infra-physical.yaml: physical hosts that serve as DNS secondaries."""
    if not (root / HOSTS).exists():
        return []
    data = yaml.safe_load((root / HOSTS).read_text()) or {}
    if not isinstance(data, dict):
        return [f"{HOSTS}: the file must be a mapping with infra_physical_hosts, not a {type(data).__name__}"]
    hosts = data.get("infra_physical_hosts", "missing")
    if not isinstance(hosts, list):
        return [f"{HOSTS}: infra_physical_hosts must be a list (or leave the file out)"]
    if not hosts:
        return [f"{HOSTS}: infra_physical_hosts is empty; leave the file out until there is a host"]
    segments = {}
    if (root / SEGMENTS).exists():
        segments = (yaml.safe_load((root / SEGMENTS).read_text()) or {}).get("network_segments") or {}
    managed = inventory(root).get("managed_linux", set())
    errors: list[str] = []
    vms = [vm for vm in load_vms(root) if isinstance(vm, dict)]
    names = {str(vm.get("name")) for vm in vms}
    taken = {str(value) for vm in vms for value in [vm.get("address"), *(vm.get("service_addresses") or [])] if value is not None}
    for host in hosts:
        if not isinstance(host, dict):
            errors.append(f"{HOSTS}: each host must be a mapping")
            continue
        name = str(host.get("name", ""))
        where = f"{HOSTS} {name or '?'}"
        missing = [key for key in HOST_KEYS if not host.get(key)]
        unknown = sorted(set(host) - {*HOST_KEYS, *HOST_OPTIONAL})
        if missing:
            errors.append(f"{where}: missing {', '.join(missing)}")
        if unknown:
            errors.append(f"{where}: unknown keys {', '.join(unknown)} (use {', '.join(HOST_KEYS + HOST_OPTIONAL)})")
        if not HOST_NAME.fullmatch(name):
            errors.append(f"{where}: invalid host name {name!r}")
        elif name in names:
            errors.append(f"{where}: the name is used by another machine")
        names.add(name)
        if name not in managed:
            errors.append(f"{where}: it gets the base, so it belongs to managed_linux in the inventory")
        if host.get("fqdn") != f"{name}.{private_domain(root)}":
            errors.append(f"{where}.fqdn: must be {name}.{private_domain(root)}")
        if host.get("host_type") not in ("physical", None):
            errors.append(f"{where}.host_type: must be physical; a VM belongs in {VMS}")
        if host.get("roles") != ["dns-secondary"]:
            errors.append(f"{where}.roles: a physical host is a secondary, so give [dns-secondary]")
        segment = host.get("segment") if isinstance(host.get("segment"), str) else None
        if segment not in segments:
            errors.append(f"{where}.segment: {host.get('segment')!r} is not in {SEGMENTS}")
        cidr = (segments.get(segment) or {}).get("cidr")
        service = host.get("service_addresses") or []
        if not isinstance(service, list):
            errors.append(f"{where}.service_addresses: must be a list of IPv4 addresses")
            service = []
        for field, value in [("address", host.get("address")), *(("service_addresses", value) for value in service)]:
            try:
                parsed = ipaddress.IPv4Address(str(value))
            except ValueError:
                errors.append(f"{where}.{field}: invalid IPv4 address {value!r}")
                continue
            if cidr and parsed not in ipaddress.IPv4Network(cidr):
                errors.append(f"{where}.{field}: {value} is outside segment {host.get('segment')} ({cidr})")
            if str(value) in taken:
                errors.append(f"{where}.{field}: {value} is used by another machine")
            taken.add(str(value))
    return errors


def _outside_name_errors(data: dict, zones: dict[str, dict]) -> list[str]:
    """The names the validate playbook resolves when a profile has recursion on."""
    if not any(isinstance(profile, dict) and profile.get("recursion") is True
               for profile in (data.get("profiles") or {}).values()):
        return []
    errors = []
    outside = data.get("validate_outside_names")
    if not isinstance(outside, list) or len(outside) < 2:
        errors.append("validate_outside_names: recursion is on, so list several public names (one misses partial failures)")
        outside = []
    for field, names in (("validate_outside_names", outside),
                         ("validate_broken_dnssec_name", [data.get("validate_broken_dnssec_name")])):
        for name in names:
            if not isinstance(name, str) or not PUBLIC_NAME.fullmatch(name):
                errors.append(f"{field}: {name!r} must be a public DNS name without a trailing dot")
            elif any(name == zone or name.endswith(f".{zone}") for zone in zones):
                errors.append(f"{field}: {name} is in a zone these servers answer themselves")
    return errors


def _outside_secondary_errors(data: dict, vms: list) -> list[str]:
    """outside_secondaries: DNS servers that this configuration does not manage, that
    every DNS server here allows to transfer and sends NOTIFY to, until a managed server replaces them."""
    raw = data.get("outside_secondaries", [])
    if not isinstance(raw, list):
        return ["outside_secondaries: must be a list ([] or left out when none)"]
    owned = {str(vm.get("address")) for vm in vms if isinstance(vm, dict) and vm.get("address") is not None}
    owned |= {str(value) for vm in vms if isinstance(vm, dict)
              for value in (vm.get("service_addresses") or []) if isinstance(vm.get("service_addresses"), list)}
    errors: list[str] = []
    names: set[str] = set()
    addresses: set[str] = set()
    for index, entry in enumerate(raw):
        where = f"outside_secondaries[{index}]"
        if not isinstance(entry, dict):
            errors.append(f"{where}: must be a mapping with name, address and reason")
            continue
        unknown = sorted(set(entry) - {"name", "address", "reason"})
        if unknown:
            errors.append(f"{where}: unknown keys {', '.join(unknown)} (use name, address, reason)")
        name = entry.get("name")
        if not isinstance(name, str) or not HOST_NAME.fullmatch(name):
            errors.append(f"{where}.name: {name!r} must be a host name")
        elif name in names:
            errors.append(f"{where}.name: {name} is listed twice")
        else:
            names.add(name)
        if not isinstance(entry.get("reason"), str) or not entry["reason"].strip():
            errors.append(f"{where}.reason: say why it is not managed here and what replaces it")
        try:
            address = ipaddress.IPv4Address(str(entry.get("address")))
        except ValueError:
            errors.append(f"{where}.address: invalid IPv4 address {entry.get('address')!r}")
            continue
        if not any(address in net for net in RFC1918):
            errors.append(f"{where}.address: {address} must be inside RFC 1918 (transfers stay internal)")
        if str(address) in owned:
            errors.append(f"{where}.address: {address} belongs to a machine in {VMS.parent}; list it there only")
        if str(address) in addresses:
            errors.append(f"{where}.address: {address} is listed twice")
        addresses.add(str(address))
    return errors


def _octodns_key_errors(root: Path, key) -> list[str]:
    """octoDNS signs with the primary's key, so its provider must name the same one."""
    path = root / OCTODNS
    if not isinstance(key, dict) or not key.get("generate") or not path.exists():
        return []
    want = {"key_name": key.get("name"), "key_algorithm": key.get("algorithm"), "key_secret": "env/INTERNAL_DNS_KEY_SECRET"}
    return [f"{OCTODNS} {name}.{field}: must be {value}, as {CONFIG} has it"
            for name, provider in ((yaml.safe_load(path.read_text()) or {}).get("providers") or {}).items()
            if isinstance(provider, dict) and provider.get("class") == "octodns_bind.Rfc2136Provider"
            for field, value in want.items() if provider.get(field) != value]


def validate(root: Path) -> tuple[list[str], list[str]]:
    path = root / CONFIG
    if not path.exists():
        return [f"missing {CONFIG}"], []
    data = yaml.safe_load(path.read_text()) or {}
    errors, loaded = _zone_errors(root, data.get("zones"))
    pending: list[str] = []

    soa = data.get("soa") or {}
    if not ABSOLUTE_NAME.fullmatch(str(soa.get("mname", ""))):
        errors.append("soa.mname: must be an absolute name ending in a dot")
    for field in ("refresh", "retry", "expire", "minimum"):
        if not isinstance(soa.get(field), int) or soa[field] <= 0:
            errors.append(f"soa.{field}: must be a positive integer")

    names = data.get("validate_names") or []
    first_zone = next(iter(loaded.values()), None)
    if not names:
        errors.append("validate_names: list at least one record name")
    elif first_zone is not None:
        for name in names:
            if name not in first_zone:
                errors.append(f"validate_names: {name!r} is not a record in the first zone")

    errors += _reverse_errors(data.get("reverse_zones"), loaded)
    errors += _outside_name_errors(data, loaded)

    profiles = data.get("profiles") or {}
    for name in PROFILES:
        profile_errors, profile_pending = _profile(name, profiles.get(name))
        errors += profile_errors
        pending += profile_pending
    for name in profiles:
        if name not in PROFILES:
            errors.append(f"profiles.{name}: unknown profile (use {', '.join(PROFILES)})")
    vm_errors, vm_pending = _vms(root)
    production = profiles.get("production")
    if isinstance(production, dict) and production.get("dnssec_policy", "none") != "none":
        primaries = [vm for vm in load_vms(root) if isinstance(vm, dict) and "dns-primary" in (vm.get("roles") or [])]
        if len(primaries) != 1:
            # Each primary would sign with keys of its own, and secondaries would mix them.
            errors.append(f"profiles.production.dnssec_policy: signing needs exactly one dns-primary VM in {VMS}, "
                          f"not {len(primaries)}")
    if isinstance(production, dict) and production.get("transfer_key"):
        primaries = [vm for vm in load_vms(root) if isinstance(vm, dict) and "dns-primary" in (vm.get("roles") or [])]
        if len(primaries) != 1:
            # Each primary would make a key of its own under the same name.
            errors.append(f"profiles.production.transfer_key: needs exactly one dns-primary VM in {VMS}, not {len(primaries)}")
    errors += _address_clashes(loaded, load_machines(root))
    errors += _octodns_key_errors(root, production.get("update_key") if isinstance(production, dict) else None)
    errors += _outside_secondary_errors(data, load_machines(root))
    return errors + vm_errors + _physical(root), pending + vm_pending


def _address_clashes(zones: dict[str, dict], vms: list) -> list[str]:
    """A records of other names on an infra VM's address (a stale or reused address).

    The server's own ns name is none: without a service address, service_names puts it there."""
    owners = {str(vm["address"]): str(vm.get("name")) for vm in vms
              if isinstance(vm, dict) and vm.get("address") is not None}
    errors = []
    for zone, records in zones.items():
        derived = {name: str(want["value"]) for name, want in service_names(vms, zone).items() if want["type"] == "A"}
        for owner, entry in (records or {}).items():
            for record in _entries(entry):
                if not isinstance(record, dict) or record.get("type") != "A":
                    continue
                for value in [record.get("value")] + list(record.get("values") or []):
                    if str(value) in owners and owner != owners[str(value)] and derived.get(owner) != str(value):
                        errors.append(f"zone {zone}: {owner!r} A {value} uses the address of "
                                      f"{owners[str(value)]} ({VMS.parent})")
    return errors


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--names", action="store_true",
                        help="print the service names derived from the machines' roles")
    args = parser.parse_args()
    root = tree()  # the configuration tree: GRUMPYLAB_CONFIG_DIR, or this checkout
    if args.names:
        print(json.dumps(service_names(load_machines(root), private_domain(root)), indent=2))
    else:
        found_errors, found_pending = validate(root)
        for line in found_errors:
            print(f"error: {line}")
        for line in found_pending:
            print(f"pending: {line}")
        raise SystemExit(1 if found_errors else 0)
