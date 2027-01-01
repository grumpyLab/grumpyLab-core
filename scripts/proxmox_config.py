"""Load and validate the Proxmox template, access, and sandbox configuration.

Sources (all repository files; secrets come only from the environment):
  metadata/virtual-machines/images/cloud-images.yaml   image catalog
  metadata/config/private/proxmox-templates.yaml    template placement targets
  metadata/config/private/proxmox-access.yaml       pools, roles, identities
  metadata/config/private/agent-sandbox.yaml        nested sandbox host
  metadata/config/private/agent-access.yaml         agent jump-host sources
  hosts/hypervisors/proxmox-standalone-nodes.yaml   API URLs and CA files
  hosts/firewalls/firewall-pair.yaml                  network segments (optional)
"""

from __future__ import annotations

import atexit
from dataclasses import dataclass, field
import datetime as dt
import ipaddress
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import time
from typing import Any
from urllib import parse

import yaml

import linux_versions as lv
import vm_size_classes
from cloud_images import tag_safe
from checkout_paths import (agent_keys_dir, inside, named_file, require_live, secrets_dir, tree,  # noqa: F401 (secrets_dir: tests)
                            yaml_problem)

ROOT = Path(__file__).resolve().parents[1]

PATHS = {
    "catalog": "metadata/virtual-machines/images/cloud-images.yaml",
    "placement": "metadata/config/private/proxmox-templates.yaml",
    "access": "metadata/config/private/proxmox-access.yaml",
    "sandbox": "metadata/config/private/agent-sandbox.yaml",
    "agent_access": "metadata/config/private/agent-access.yaml",
    "hypervisors": "hosts/hypervisors/proxmox-standalone-nodes.yaml",
    "known_hosts": "metadata/config/private/ssh/known_hosts",
    # Optional: network segments, used to keep the sandbox NAT subnet disjoint.
    "segments": "hosts/firewalls/firewall-pair.yaml",
}

# Build settings a replicated target does not carry: it restores, never builds.
BUILD_ONLY_KEYS = ("image_cache_storage", "snippets_storage", "build_network", "ssh_jumps", "api_via", "login_user")
# A Linux login name, for login_user.
LOGIN_NAME = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")

IMAGE_ID = re.compile(r"^[a-z][a-z0-9.-]*[a-z0-9]$")
ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")
SIGNATURE_TYPES = {"none", "gpg-detached", "gpg-clearsigned"}
CHECKSUM_ALGORITHMS = {"sha256", "sha512"}
IMAGE_FORMATS = {"qcow2", "raw", "vmdk"}
PACKAGE_MANAGERS = {"apt", "dnf"}
# The Tier 1 Proxmox identity (docs/specifications/access-specification.md#tier-1-proxmox-identity).
TIER1_IDENTITY = "agent-ro"


class ConfigError(ValueError):
    pass


def load_yaml(path: Path) -> dict:
    if not path.exists():
        raise ConfigError(f"missing configuration file: {path}")
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path}: {yaml_problem(exc)}") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: expected a mapping")
    return data


@dataclass(frozen=True)
class Block:
    start: int
    end: int

    def __contains__(self, vmid: object) -> bool:
        return isinstance(vmid, int) and self.start <= vmid <= self.end

    def __iter__(self):
        return iter(range(self.start, self.end + 1))


# The numbers of `replicate --rehearse` on the sandbox host, for the copy and its test clone. No target has them: the
# node digit is 9. Every other command there passes over them, because the copy can look like a current template.
REHEARSAL_BLOCK, REHEARSAL_TEST_BLOCK = Block(9900, 9999), Block(8900, 8999)


def of_a_rehearsal(vmid: int) -> bool:
    return vmid in REHEARSAL_BLOCK or vmid in REHEARSAL_TEST_BLOCK


@dataclass(frozen=True)
class Identity:
    name: str
    user: str
    token: str
    secret_env: str

    @property
    def token_id(self) -> str:
        return f"{self.user}!{self.token}"


@dataclass
class BuildNetwork:
    bridge: str
    addresses: list[str]
    gateway: str | None
    dns_servers: list[str]
    search_domain: str | None


@dataclass
class Target:
    name: str
    kind: str
    node: str
    api_url: str | None
    ca_file: str | None
    identity: Identity
    # None on a replicated target, which never builds.
    image_cache_storage: str | None
    snippets_storage: str | None
    template_storage: str
    template_pool: str
    vmid_block: Block
    test_vmid_block: Block
    build_network: BuildNetwork
    ssh_user: str
    ssh_jumps: list[str]
    images: list[str]
    retention: int
    # Jump host to tunnel the API through when the API port only admits it
    # (the sandbox host's outer firewall); None connects directly.
    api_via: str | None = None
    # Build or test VMs older than this are leftovers of interrupted runs.
    stale_vm_hours: float = 6
    pending: list[str] = field(default_factory=list)
    # Replicated target: the target whose `current` templates it copies by
    # dump and restore (the template pipeline's design), and the storage
    # both nodes mount that carries the dump. None on a building target.
    source: str | None = None
    transfer_storage: str | None = None
    # The login every template of a building target carries as cloud-init's
    # default user (/etc/cloud/cloud.cfg.d), so its VMs need no ciuser. None
    # on a replicated target, whose templates carry their source's.
    login_user: str | None = None
    # What `linux_versions` came to, for the previews: what each LTS stands
    # for, and which images are here only as the base of another.
    version_notes: list[str] = field(default_factory=list)
    # Images that the node's CPU can't run, with the reason.
    unrunnable: dict[str, str] = field(default_factory=dict)

    @property
    def replica(self) -> bool:
        return self.source is not None

    @property
    def vendor_snippet(self) -> str:
        return f"{self.snippets_storage}:snippets/grumpylab-template-vendor.yaml"


def _block(raw: Any, where: str) -> Block:
    if not isinstance(raw, dict) or not isinstance(raw.get("start"), int) or not isinstance(raw.get("end"), int):
        raise ConfigError(f"{where}: expected {{start: int, end: int}}")
    block = Block(raw["start"], raw["end"])
    if not 100 <= block.start <= block.end <= 999_999_999:
        raise ConfigError(f"{where}: invalid VMID range {block.start}-{block.end}")
    return block


def expand_range(start: str, end: str, cidr: str) -> list[str]:
    """Expand an inclusive address range into CIDR-form addresses in `cidr`."""
    network = ipaddress.ip_network(cidr, strict=True)
    first, last = ipaddress.ip_address(start), ipaddress.ip_address(end)
    if first not in network or last not in network or first > last:
        raise ConfigError(f"range {start}-{end} is not inside {cidr}")
    return [f"{ipaddress.ip_address(i)}/{network.prefixlen}" for i in range(int(first), int(last) + 1)]


def realm_errors(realm: Any, roles: dict) -> list[str]:
    """What is wrong with a target's ldap_realm (set-proxmox-ldap-realm.yml)."""
    if not isinstance(realm, dict) or set(realm) != {"name", "group", "directory_group", "role"}:
        return ["give name, group, directory_group and role; the servers and the login come from ldap/directory.yaml"]
    errors = [f"{key} {realm[key]!r} must be lower-case letters, digits and -" for key in ("name", "group")
              if not re.fullmatch(r"[a-z][a-z0-9-]{1,31}", str(realm[key]))]
    if realm["name"] in ("pam", "pve"):
        errors.append(f"name {realm['name']} is one of Proxmox's own realms")
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", str(realm["directory_group"])):
        errors.append(f"directory_group {realm['directory_group']!r} is no group name")
    if realm["role"] != "Administrator" and realm["role"] not in roles and not re.fullmatch(r"PVE[A-Za-z]+", str(realm["role"])):
        errors.append(f"unknown role {realm['role']}")
    return errors


class Config:
    """All Proxmox template and sandbox configuration for one repository."""

    def __init__(self, root: Path = ROOT, config: Path | None = None):
        """`root` is the core checkout; the files come from its configuration tree (checkout_paths.tree)."""
        self.root = Path(root)
        self.tree = tree(self.root, config)
        self.catalog = load_yaml(self.tree / PATHS["catalog"])
        self.placement = load_yaml(self.tree / PATHS["placement"])
        self.access = load_yaml(self.tree / PATHS["access"])
        self.sandbox = load_yaml(self.tree / PATHS["sandbox"])
        self.agent_access = load_yaml(self.tree / PATHS["agent_access"])
        self.hypervisors = load_yaml(self.tree / PATHS["hypervisors"])
        segments_path = self.tree / PATHS["segments"]
        self.segments = (load_yaml(segments_path).get("network_segments") or {}) if segments_path.exists() else {}

    # Image catalog -----------------------------------------------------------

    def images(self) -> dict[str, dict]:
        images = self.catalog.get("images") or []
        return {image.get("id"): image for image in images if isinstance(image, dict)}

    def image(self, image_id: str) -> dict:
        """Return an image with a derived image's base settings merged in."""
        images = self.images()
        if image_id not in images:
            raise ConfigError(f"unknown image {image_id!r}")
        image = dict(images[image_id])
        base_id = image.get("base")
        if base_id:
            base = images.get(base_id)
            if not base:
                raise ConfigError(f"image {image_id}: unknown base {base_id!r}")
            for section in ("guest", "defaults"):
                image[section] = {**(base.get(section) or {}), **(image.get(section) or {})}
            image["provision"] = {**(base.get("provision") or {}), **(image.get("provision") or {})}
        return image

    # Identities --------------------------------------------------------------

    def identity(self, target: str, name: str) -> Identity:
        raw = (((self.access.get("pve_access_targets") or {}).get(target) or {}).get("identities") or {}).get(name)
        if not raw:
            raise ConfigError(f"proxmox-access.yaml: no identity {name!r} for target {target!r}")
        return Identity(name, raw["user"], raw["token"], raw["secret_env"])

    def jump_sources(self) -> list[str]:
        return list(self.agent_access.get("agent_access_key_sources") or [])

    # Linux versions ------------------------------------------------------------

    def cpu_level(self, target_name: str) -> str | None:
        """The CPU level of the node that a target's VMs run on; the sandbox's is its outer node's."""
        targets = self.placement.get("targets") or {}
        raw = targets.get(target_name) or {}
        if raw.get("kind") == "sandbox":
            raw = targets.get((self.sandbox.get("outer") or {}).get("target")) or {}
        return self.hypervisor(raw["hypervisor"]).get("cpu_level") if raw.get("hypervisor") else None

    def _versions(self, name: str) -> tuple[list[str], list[str]]:
        """(images, notes) of a target: the Linux versions that are kept, and what the target lists itself."""
        raw = self.placement["targets"][name]
        listed = list(raw.get("images") or [])
        wanted, own = self.placement.get(lv.SETTING), raw.get(lv.SETTING)
        if wanted is None:
            if own is not None:
                raise ConfigError(f"{lv.SETTING} here only narrows the one at the top of the file, which is missing")
            return listed, []
        images = self.images()
        try:
            chosen, stands_for = lv.choose(self.catalog, wanted)
            if own is not None:
                fewer, stands_for = lv.choose(self.catalog, own, f"target {name}: {lv.SETTING}")
                more = [image_id for image_id in fewer if image_id not in chosen]
                if more:
                    raise ConfigError(f"{lv.SETTING} names {', '.join(more)}, which the one at the top of the file "
                                      "doesn't keep; a target can only name fewer")
                chosen = fewer
        except lv.VersionError as exc:
            raise ConfigError(str(exc)) from None
        plain = [i for i in listed if (images.get(i) or {}).get("distribution")]
        if plain:
            raise ConfigError(f"images lists {', '.join(plain)}: with {lv.SETTING} a plain Linux version stands only there")
        notes = [f"{distribution}: {lv.LTS} is {release}" for distribution, release in stands_for.items()]
        for image_id in listed:
            base = (images.get(image_id) or {}).get("base")
            if base and base not in chosen:
                chosen.append(base)
                notes.append(f"{base} is kept only as the base of {image_id}")
        return chosen + [i for i in listed if i not in chosen], notes

    def _unrunnable(self, name: str, image_ids: list[str]) -> dict[str, str]:
        """The target's images whose version needs a newer CPU than its node has, with what to write instead."""
        node_level = lv.level(self.cpu_level(name))
        if node_level is None:
            return {}
        found = {}
        for image_id in image_ids:
            image = self.images().get(image_id) or {}
            needs = image.get("cpu_level")
            if (lv.level(needs) or 1) <= node_level:
                continue
            distribution, own = image["distribution"], (self.placement["targets"][name].get(lv.SETTING) or {})
            versions = (own or self.placement.get(lv.SETTING) or {}).get(distribution)
            if versions is None:
                advice = f"take {image_id} off this target's images"
            else:
                # The line at the top of the file is for every target, so the oldest CPU decides there.
                levels = [node_level] if own else [n for t in self.target_names() if (n := lv.level(self.cpu_level(t)))]
                advice = f"write {lv.runnable_line(self.catalog, distribution, versions, min(levels))} in " + (
                    f"this target's {lv.SETTING}" if own else lv.SETTING)
                newest = lv.newest_lts(self.catalog, distribution)
                if lv.LTS in versions and newest and newest["id"] == image_id:
                    needs = f"{needs}, and {lv.LTS} stands for it"
            found[image_id] = f"{distribution} {image['release']} can't run on this node: its CPU has x86-64-v{node_level}, and it needs {needs}; {advice}"
        return found

    def _vm_images(self) -> list[tuple[str, object, str | None]]:
        """(where, image id, node) of every VM in the host data, and of the sandbox's settings."""
        found = []
        for path, key in vm_size_classes.VM_FILES.items():
            data = load_yaml(self.tree / path).get(key) if (self.tree / path).exists() else None
            found += [(f"{path} {vm.get('name') or '?'}.template_image", vm["template_image"], vm.get("node"))
                      for vm in data or [] if isinstance(vm, dict) and vm.get("template_image")]
        outer, inner = self.sandbox.get("outer") or {}, self.sandbox.get("inner") or {}
        outer_target = (self.placement.get("targets") or {}).get(outer.get("target")) or {}
        if outer.get("image"):
            found.append(("agent-sandbox.yaml outer.image", outer["image"], outer_target.get("hypervisor")))
        if (inner.get("guest") or {}).get("default_image"):
            found.append(("agent-sandbox.yaml inner.guest.default_image", inner["guest"]["default_image"], outer.get("name")))
        return found

    def vms_from(self, image_id: str, node: str) -> list[str]:
        """The settings that name an image for a VM on a node."""
        return [where for where, named, at in self._vm_images()
                if tag_safe(str(named)) == tag_safe(image_id) and at == node]

    def _validate_vm_images(self) -> list[str]:
        """A VM names a real version, so that its host data say what it runs, also after it is built again."""
        errors, images = [], self.images()
        for where, image_id, _ in self._vm_images():
            if re.search(r"(?i)(^|[^a-z])lts([^a-z]|$)", str(image_id)):
                errors.append(f"{where}: {image_id} is no version; a VM names a real one, for example debian-13, "
                              f"and {lv.LTS} stands only in {lv.SETTING}")
            elif image_id not in images:
                errors.append(f"{where}: unknown image {image_id}; the catalog has {', '.join(images)}")
        return errors

    def warnings(self, today: dt.date | None = None) -> list[str]:
        """What needs somebody's attention, and is no error: nobody has to have changed anything for it."""
        today = today or dt.date.today()
        found, images = [], self.images()
        kept: dict[str, set[str]] = {}
        for name in self.target_names():
            target = self.target(name)
            kept[target.node] = kept.get(target.node, set()) | set(target.images)
        for image_id in sorted(set().union(*kept.values())):
            until = (images.get(image_id) or {}).get("supported_until")
            if isinstance(until, dt.date) and until < today:
                found.append(f"{image_id}: its vendor's support ended on {until}; keep a newer version in {lv.SETTING}")
        for where, image_id, node in self._vm_images():
            if image_id in images and node in kept and image_id not in kept[node]:
                found.append(f"{where}: {image_id} is no longer kept as a template on {node}; its template isn't refreshed any more")
        return found

    # Targets -----------------------------------------------------------------

    def target_names(self) -> list[str]:
        return list((self.placement.get("targets") or {}).keys())

    def file(self, value: object, where: str) -> Path:
        """The configuration's file that the setting `where` names; one outside it is refused."""
        try:
            return named_file(self.tree, value)
        except ValueError as exc:
            raise ConfigError(f"{where}: {exc}") from None

    def build_playbook(self, image: dict) -> Path:
        """The core's playbook that a derived image names; a path outside the core is refused."""
        try:
            return inside(self.root, image["build_playbook"], (".yml", ".yaml"))
        except ValueError as exc:
            raise ConfigError(f"cloud-images.yaml image {image.get('id')}: build_playbook {exc}") from None

    def _core_file(self, value: object) -> bool:
        """Whether a setting names a file that exists in the core: the access role copies snippets from there."""
        try:
            return inside(self.root, value).is_file()
        except ValueError:
            return False

    def hypervisor_names(self) -> list[str]:
        return [entry["name"] for entry in self.hypervisors.get("hypervisors") or []]

    def hypervisor(self, name: str) -> dict:
        for entry in self.hypervisors.get("hypervisors") or []:
            if entry.get("name") == name:
                return entry
        raise ConfigError(f"unknown hypervisor {name!r}")

    def sandbox_host_address(self) -> str | None:
        address = ((self.sandbox.get("outer") or {}).get("network") or {}).get("address")
        return str(ipaddress.ip_interface(address).ip) if address else None

    def target(self, name: str) -> Target:
        targets = self.placement.get("targets") or {}
        if name not in targets:
            raise ConfigError(f"unknown template target {name!r}; known: {', '.join(targets)}")
        raw = targets[name]
        defaults = self.placement.get("defaults") or {}
        pending: list[str] = []
        kind = raw.get("kind")
        network_raw = raw.get("build_network") or {}
        source = raw.get("source")
        if source is not None:
            if kind != "hypervisor":
                raise ConfigError(f"target {name}: only a hypervisor target can replicate (source)")
            extra = [key for key in BUILD_ONLY_KEYS if key in raw]
            if extra:
                raise ConfigError(f"target {name}: a replicated target carries source instead of build settings; "
                                  f"remove {', '.join(extra)}")
            if not raw.get("transfer_storage"):
                raise ConfigError(f"target {name}: a replicated target needs transfer_storage")
        if kind == "hypervisor":
            hypervisor = self.hypervisor(raw["hypervisor"])
            node = hypervisor["name"]
            api_url = hypervisor.get("api_url")
            ca_file = hypervisor.get("api_ca_file")
            network = BuildNetwork(
                bridge=network_raw.get("bridge"),
                addresses=list(network_raw.get("addresses") or []),
                gateway=network_raw.get("gateway"),
                dns_servers=list(network_raw.get("dns_servers") or []),
                search_domain=network_raw.get("search_domain"),
            )
        elif kind == "sandbox":
            outer = self.sandbox.get("outer") or {}
            inner = self.sandbox.get("inner") or {}
            nat = inner.get("nat") or {}
            node = outer.get("name")
            address = self.sandbox_host_address()
            api_url = f"https://{address}:{inner.get('api_port', 8006)}/api2/json" if address else None
            if not address:
                pending.append("agent-sandbox.yaml outer.network.address is not set")
            ca_file = inner.get("ca_file")
            static = nat.get("static_range") or {}
            network = BuildNetwork(
                bridge=nat.get("bridge"),
                addresses=expand_range(static["start"], static["end"], nat["cidr"]) if static else [],
                gateway=nat.get("gateway"),
                dns_servers=[nat["gateway"]] if nat.get("gateway") else [],
                search_domain=(outer.get("network") or {}).get("search_domain"),
            )
        else:
            raise ConfigError(f"target {name}: kind must be hypervisor or sandbox")
        if not network.addresses and source is None:
            pending.append(f"target {name}: no build network addresses configured")
        ca_path = self.file(ca_file, "the pinned CA file") if ca_file else None
        if ca_path and not ca_path.exists():
            pending.append(f"target {name}: pinned CA file {ca_file} does not exist yet")
        jumps = []
        for jump in raw.get("ssh_jumps") or []:
            if "{sandbox_host}" in jump:
                address = self.sandbox_host_address()
                if not address:
                    pending.append(f"target {name}: sandbox host address unknown for SSH")
                    continue
                jump = jump.replace("{sandbox_host}", address)
            jumps.append(jump)
        images, version_notes = self._versions(name)
        return Target(
            name=name,
            kind=kind,
            node=node,
            api_url=api_url,
            ca_file=str(ca_path) if ca_path else None,
            identity=self.identity(name, raw["identity"]),
            image_cache_storage=None if source is not None else raw["image_cache_storage"],
            snippets_storage=None if source is not None else raw.get("snippets_storage", raw["image_cache_storage"]),
            template_storage=raw["template_storage"],
            template_pool=raw.get("template_pool", defaults.get("template_pool", "templates")),
            vmid_block=_block(raw.get("vmid_block"), f"target {name} vmid_block"),
            test_vmid_block=_block(raw.get("test_vmid_block"), f"target {name} test_vmid_block"),
            build_network=network,
            ssh_user=raw.get("ssh_user", defaults.get("ssh_user", "agent-rw")),
            ssh_jumps=jumps,
            images=images,
            version_notes=version_notes,
            unrunnable=self._unrunnable(name, images),
            retention=int(raw.get("retention", defaults.get("retention", 2))),
            api_via=raw.get("api_via"),
            stale_vm_hours=float(raw.get("stale_vm_hours", defaults.get("stale_vm_hours", 6))),
            pending=pending,
            source=source,
            transfer_storage=raw.get("transfer_storage"),
            login_user=None if source is not None else raw.get("login_user"),
        )

    # Validation --------------------------------------------------------------

    def validate(self) -> tuple[list[str], list[str]]:
        """Return (errors, pending). Pending items are known gaps (DISCOVER/DECIDE)."""
        errors: list[str] = []
        pending: list[str] = []
        errors.extend(self._validate_catalog())
        targets: dict[str, Target] = {}
        for name in self.target_names():
            try:
                targets[name] = self.target(name)
            except (ConfigError, KeyError, ValueError) as exc:
                errors.append(f"proxmox-templates.yaml target {name}: {exc}")
        images = self.images()
        outer_blocks: list[tuple[str, Block]] = []
        for name, target in targets.items():
            pending.extend(target.pending)
            errors.extend(f"target {name} ({target.node}): {reason}" for reason in target.unrunnable.values())
            for image_id in target.images:
                if image_id not in images:
                    errors.append(f"target {name}: unknown image {image_id}")
                elif not images[image_id].get("enabled", False):
                    errors.append(f"target {name}: image {image_id} is disabled in the catalog")
                elif images[image_id].get("base") and images[image_id]["base"] not in target.images:
                    errors.append(f"target {name}: {image_id} needs its base {images[image_id]['base']} on the same target")
            block, test = target.vmid_block, target.test_vmid_block
            if not (9000 <= block.start <= 9900 and block.start % 100 == 0 and block.end == block.start + 99):
                errors.append(f"target {name}: vmid_block must be 9N00-9N99 (N = node digit)")
            if test.start != block.start - 1000 or test.end != block.end - 1000:
                errors.append(f"target {name}: test_vmid_block must mirror vmid_block in 8xxx "
                              f"({block.start - 1000}-{block.end - 1000})")
            if not ENV_NAME.match(target.identity.secret_env):
                errors.append(f"target {name}: invalid secret_env {target.identity.secret_env}")
            if target.replica:
                errors.extend(self._validate_replica(target, targets))
            else:
                errors.extend(self._validate_login(target, images))
            if target.kind == "hypervisor":
                outer_blocks.append((name, target.vmid_block))
                outer_blocks.append((f"{name} test", target.test_vmid_block))
        for i, (a_name, a) in enumerate(outer_blocks):
            for b_name, b in outer_blocks[i + 1:]:
                if a.start <= b.end and b.start <= a.end:
                    errors.append(f"VMID blocks overlap across outer targets (the node digit must differ): "
                                  f"{a_name} and {b_name}")
        errors.extend(self._validate_vm_images())
        level_errors, level_pending = self._validate_cpu_levels()
        errors.extend(level_errors)
        pending.extend(level_pending)
        errors.extend(self._validate_files())
        errors.extend(self._validate_access())
        sandbox_errors, sandbox_pending = self._validate_sandbox()
        errors.extend(sandbox_errors)
        pending.extend(sandbox_pending)
        return errors, sorted(set(pending))

    def _validate_cpu_levels(self) -> tuple[list[str], list[str]]:
        errors, pending = [], []
        used = {raw.get("hypervisor") for raw in (self.placement.get("targets") or {}).values()}
        for entry in self.hypervisors.get("hypervisors") or []:
            where, value = f"proxmox-standalone-nodes.yaml {entry.get('name')}.cpu_level", entry.get("cpu_level")
            if value is not None and lv.level(value) is None:
                errors.append(f"{where}: must be x86-64-v1 to x86-64-v4, or null until known")
            elif value is None and self.placement.get(lv.SETTING) and entry.get("name") in used:
                pending.append(f"{where} (DISCOVER: read it on the node; {lv.SETTING} is not checked against its CPU)")
        return errors, pending

    def _validate_files(self) -> list[str]:
        """Every file that these settings name is one of the configuration's own."""
        inner = self.sandbox.get("inner") or {}
        named = [(f"proxmox-standalone-nodes.yaml {entry.get('name')}.api_ca_file", entry.get("api_ca_file"))
                 for entry in self.hypervisors.get("hypervisors") or []]
        named += [(f"agent-sandbox.yaml inner.{key}", inner.get(key)) for key in ("ca_file", "known_hosts", "ssh_config")]
        errors = []
        for where, value in named:
            try:
                if value:
                    self.file(value, where)
            except ConfigError as exc:
                errors.append(str(exc))
        return errors

    def _validate_login(self, target: Target, images: dict[str, dict]) -> list[str]:
        where = f"target {target.name}"
        login = target.login_user
        if not login or not LOGIN_NAME.match(login):
            return [f"{where}: login_user must be a Linux login name (the templates' cloud-init default user)"]
        errors = []
        # The test of a template checks that the image's own user is gone, so
        # the login must differ from it.
        for image_id in target.images:
            if (images.get(image_id, {}).get("guest") or {}).get("default_user") == login:
                errors.append(f"{where}: login_user {login} is the default user of image {image_id}")
        if target.kind == "sandbox":
            guest_user = ((self.sandbox.get("inner") or {}).get("guest") or {}).get("user")
            if login != guest_user:
                errors.append(f"{where}: login_user {login} must be agent-sandbox.yaml inner.guest.user ({guest_user})")
        return errors

    @staticmethod
    def _validate_replica(target: Target, targets: dict[str, Target]) -> list[str]:
        where = f"target {target.name}"
        source = targets.get(target.source or "")
        if source is None:
            return [f"{where}: source {target.source} is not a valid template target"]
        errors = []
        if source.kind != "hypervisor" or source.replica:
            errors.append(f"{where}: source {source.name} must be a building hypervisor target")
        if source.node == target.node:
            errors.append(f"{where}: source {source.name} is on the same node")
        missing = [i for i in target.images if i not in source.images]
        if missing:
            errors.append(f"{where}: images not built on source {source.name}: {', '.join(missing)}")
        return errors

    def _validate_catalog(self) -> list[str]:
        errors: list[str] = []
        if self.catalog.get("schema_version") != 2:
            errors.append("cloud-images.yaml: schema_version must be 2")
        seen: set[str] = set()
        reserved = self.catalog.get("reserved_slots") or {}
        if not isinstance(reserved, dict) or any(isinstance(slot, bool) or slot not in range(10) or not user
                                                 for slot, user in reserved.items()):
            errors.append("cloud-images.yaml: reserved_slots needs slots 0-9, each with who uses it")
            reserved = {}
        slots: dict[int, str] = {slot: f"{user} (reserved_slots)" for slot, user in reserved.items()}
        for image in self.catalog.get("images") or []:
            image_id = image.get("id", "")
            where = f"cloud-images.yaml image {image_id or '?'}"
            if not IMAGE_ID.match(image_id or ""):
                errors.append(f"{where}: invalid id")
            if image_id in seen:
                errors.append(f"{where}: duplicate id")
            seen.add(image_id)
            slot = image.get("vmid_slot")
            if not isinstance(slot, int) or isinstance(slot, bool) or not 0 <= slot <= 9:
                errors.append(f"{where}: vmid_slot must be an integer 0-9 (the I in template VMID 9NIG)")
            elif slot in slots:
                errors.append(f"{where}: vmid_slot {slot} also used by {slots[slot]}")
            else:
                slots[slot] = image_id
            if "vmid" in image or "storage" in image or "bridge" in image:
                errors.append(f"{where}: placement (vmid, storage, bridge) belongs in proxmox-templates.yaml")
            if image.get("base"):
                if "source" in image:
                    errors.append(f"{where}: a derived image has a base, not a source")
                if not image.get("build_playbook"):
                    errors.append(f"{where}: a derived image needs build_playbook")
                else:
                    try:
                        if not self.build_playbook(image).is_file():
                            errors.append(f"{where}: build_playbook {image['build_playbook']} does not exist")
                    except ConfigError as exc:
                        errors.append(str(exc))
                continue
            source = image.get("source") or {}
            for key in ("index_url", "match", "version_fields", "image_path", "checksums_path", "checksum_algorithm", "image_format"):
                if not source.get(key):
                    errors.append(f"{where}: source.{key} is required")
            if source.get("index_url") and not str(source["index_url"]).startswith("https://"):
                errors.append(f"{where}: source.index_url must use https")
            if source.get("checksum_algorithm") not in CHECKSUM_ALGORITHMS:
                errors.append(f"{where}: unsupported checksum_algorithm")
            if source.get("image_format") not in IMAGE_FORMATS:
                errors.append(f"{where}: unsupported image_format")
            try:
                pattern = re.compile(source.get("match") or "")
                for name in source.get("version_fields") or []:
                    if name not in pattern.groupindex:
                        errors.append(f"{where}: version field {name} is not a named group in match")
            except re.error as exc:
                errors.append(f"{where}: invalid match regex: {exc}")
            signature = source.get("signature") or {}
            kind = signature.get("type")
            if kind not in SIGNATURE_TYPES:
                errors.append(f"{where}: signature.type must be one of {sorted(SIGNATURE_TYPES)}")
            elif kind == "none" and not signature.get("unsigned_reason"):
                errors.append(f"{where}: an unsigned source needs signature.unsigned_reason")
            elif kind != "none":
                if not signature.get("keyring"):
                    errors.append(f"{where}: signature.keyring is required")
                if kind == "gpg-detached" and not signature.get("path"):
                    errors.append(f"{where}: signature.path is required for gpg-detached")
            guest = image.get("guest") or {}
            if not guest.get("default_user"):
                errors.append(f"{where}: guest.default_user is required")
        for image in self.catalog.get("images") or []:
            provision = image.get("provision") or {}
            if provision.get("package_manager") not in PACKAGE_MANAGERS:
                errors.append(f"cloud-images.yaml image {image.get('id')}: provision.package_manager must be apt or dnf")
            if image.get("base") and image["base"] not in seen:
                errors.append(f"cloud-images.yaml image {image.get('id')}: unknown base {image['base']}")
        return errors + lv.catalog_errors(self.catalog)

    def _validate_access(self) -> list[str]:
        errors: list[str] = []
        roles = self.access.get("pve_custom_roles") or {}
        for role, privileges in roles.items():
            if not re.match(r"^Grumpylab[A-Za-z]+$", role):
                errors.append(f"proxmox-access.yaml: custom role {role} must be named Grumpylab*")
            if not privileges or not all(re.match(r"^[A-Z][A-Za-z]+(\.[A-Za-z]+)+$", p) for p in privileges):
                errors.append(f"proxmox-access.yaml: role {role} has invalid privileges")
        builtin = re.compile(r"^PVE[A-Za-z]+$")
        secret_envs: dict[str, str] = {}
        for target, data in (self.access.get("pve_access_targets") or {}).items():
            pools = {pool.get("id") for pool in data.get("pools") or []}
            if "ldap_realm" in data:
                errors += [f"proxmox-access.yaml {target}/ldap_realm: {error}" for error in realm_errors(data["ldap_realm"], roles)]
            errors += [f"proxmox-access.yaml {target}/snippets: src {src!r} is not a file of the core"
                       for src in (snippet.get("src") for snippet in data.get("snippets") or []) if not self._core_file(src)]
            for name, identity in (data.get("identities") or {}).items():
                where = f"proxmox-access.yaml {target}/{name}"
                user = identity.get("user", "")
                if name == TIER1_IDENTITY:
                    # The Tier 1 Proxmox identity reuses the agent-ro Linux
                    # account (@pam) or falls back to @pve, and is read-only.
                    if user not in {f"{TIER1_IDENTITY}@pam", f"{TIER1_IDENTITY}@pve"}:
                        errors.append(f"{where}: user must be {TIER1_IDENTITY}@pam or {TIER1_IDENTITY}@pve")
                    if any(acl.get("role") != "PVEAuditor" for acl in identity.get("acls") or []):
                        errors.append(f"{where}: the Tier 1 identity may hold only PVEAuditor")
                elif not re.match(r"^[a-z][a-z0-9-]*@pve$", user):
                    errors.append(f"{where}: user must be name@pve")
                if not re.match(r"^[a-z][a-z0-9-]*$", identity.get("token", "")):
                    errors.append(f"{where}: invalid token name")
                env = identity.get("secret_env", "")
                if not ENV_NAME.match(env):
                    errors.append(f"{where}: invalid secret_env")
                elif env in secret_envs:
                    errors.append(f"{where}: secret_env {env} also used by {secret_envs[env]}")
                secret_envs[env] = where
                for acl in identity.get("acls") or []:
                    role = acl.get("role", "")
                    if role not in roles and not builtin.match(role):
                        errors.append(f"{where}: unknown role {role}")
                    path = acl.get("path", "")
                    if not path.startswith("/"):
                        errors.append(f"{where}: ACL path must start with /")
                    if path.startswith("/pool/") and path.split("/")[2] not in pools:
                        errors.append(f"{where}: ACL references undefined pool {path}")
        return errors

    def _validate_sandbox(self) -> tuple[list[str], list[str]]:
        errors: list[str] = []
        pending: list[str] = []
        outer = self.sandbox.get("outer") or {}
        inner = self.sandbox.get("inner") or {}
        if outer.get("target") not in self.target_names():
            errors.append("agent-sandbox.yaml: outer.target must be a proxmox-templates.yaml target")
        if outer.get("image") not in self.images():
            errors.append("agent-sandbox.yaml: outer.image is not in the image catalog")
        vmid = outer.get("vmid")
        address = self.sandbox_host_address()
        if not isinstance(vmid, int) or isinstance(vmid, bool):
            errors.append("agent-sandbox.yaml: outer.vmid must be an integer")
        elif address and vmid != address_vmid(address):
            errors.append(f"agent-sandbox.yaml: outer.vmid must be {address_vmid(address)} "
                          f"(1 + last octet of {address}, the online-VM convention)")
        if not isinstance(outer.get("agent_rw_standing_sudo"), bool):
            errors.append("agent-sandbox.yaml: outer.agent_rw_standing_sudo must be true or false")
        lifetime, idle = outer.get("lifetime") or {}, outer.get("idle") or {}
        if not 0 < int(lifetime.get("warn_days", 0)) < int(lifetime.get("max_days", 0)):
            errors.append("agent-sandbox.yaml: outer.lifetime needs warn_days below max_days")
        if not 0 < int(idle.get("check_minutes", 0)) < int(idle.get("shutdown_minutes", 0)):
            errors.append("agent-sandbox.yaml: outer.idle needs check_minutes below shutdown_minutes")
        pool = outer.get("pool")
        outer_pools = {p.get("id") for p in ((self.access.get("pve_access_targets") or {}).get(outer.get("target")) or {}).get("pools") or []}
        if pool not in outer_pools:
            errors.append(f"agent-sandbox.yaml: outer.pool {pool} is not defined in proxmox-access.yaml")
        address = (outer.get("network") or {}).get("address")
        if address:
            try:
                ipaddress.ip_interface(address)
            except ValueError:
                errors.append("agent-sandbox.yaml: outer.network.address must be CIDR form")
        else:
            pending.append("agent-sandbox.yaml outer.network.address is not set")
        try:
            vmids = _block(inner.get("vmid_range"), "agent-sandbox.yaml inner.vmid_range")
            if vmids.start < 6000 or vmids.end > 6999:
                errors.append("agent-sandbox.yaml: inner.vmid_range must stay in 6000-6999")
        except ConfigError as exc:
            errors.append(str(exc))
        nat = inner.get("nat") or {}
        try:
            network = ipaddress.ip_network(nat.get("cidr"), strict=True)
            if not network.is_private:
                errors.append("agent-sandbox.yaml: inner.nat.cidr must be private address space")
            for segment in self.segments.values():
                if network.overlaps(ipaddress.ip_network(segment)):
                    errors.append(f"agent-sandbox.yaml: inner.nat.cidr overlaps {segment}")
            for key in ("dhcp_range", "static_range"):
                rng = nat.get(key) or {}
                expand_range(rng.get("start"), rng.get("end"), nat["cidr"])
            if ipaddress.ip_address(nat.get("gateway")) not in network:
                errors.append("agent-sandbox.yaml: inner.nat.gateway is outside inner.nat.cidr")
        except (TypeError, ValueError) as exc:
            errors.append(f"agent-sandbox.yaml inner.nat: {exc}")
        ttl = inner.get("ttl") or {}
        if not 0 < int(ttl.get("default_hours", 0)) <= int(ttl.get("max_hours", 0)):
            errors.append("agent-sandbox.yaml: ttl.default_hours must be positive and at most max_hours")
        if not self.jump_sources():
            errors.append("agent-access.yaml: agent_access_key_sources is empty")
        return errors, pending


def address_vmid(address: str, prefix: int = 1) -> int:
    """Online-VM VMID convention: prefix digit followed by the address's last octet (1011 for x.x.x.11)."""
    return prefix * 1000 + int(str(ipaddress.ip_interface(address).ip).split(".")[-1])


def token_secret(identity: Identity, environ: dict | None = None, *, fetch=None) -> str:
    """Return the identity's token secret (never logged).

    From the environment; otherwise from the agent host's fetched set, or, when
    BWS_ACCESS_TOKEN is set, fetched from Secrets Manager for this one call
    (secrets_runtime.py).
    """
    environ = environ if environ is not None else os.environ
    value = environ.get(identity.secret_env, "").strip()
    if value and value.lower() not in {"replace-me", "changeme"}:
        return value
    import secrets_runtime

    if not secrets_runtime.can_fetch(environ):
        raise ConfigError(f"{identity.secret_env} is not set (token {identity.token_id})")
    try:
        value = (fetch or secrets_runtime.fetch)([identity.secret_env], environ)[identity.secret_env].strip()
    except secrets_runtime.SecretsUnavailable as exc:
        raise ConfigError(f"{exc} (token {identity.token_id})") from None
    if not value:
        raise ConfigError(f"{identity.secret_env} is empty in Secrets Manager (token {identity.token_id})")
    return value


def node_api(config: Config, node: str, identity: str, environ: dict | None = None, **kwargs):
    """Build a PveApi client for an outer hypervisor and one of its access identities."""
    from pve_api import PveApi

    hypervisor = config.hypervisor(node)
    ident = config.identity(node, identity)
    api_url, ca_file = hypervisor.get("api_url"), hypervisor.get("api_ca_file")
    if not api_url:
        raise ConfigError(f"{node}: api_url is not set in {PATHS['hypervisors']}")
    ca_path = config.file(ca_file, f"{node}: api_ca_file") if ca_file else None
    if not ca_path or not ca_path.exists():
        raise ConfigError(f"{node}: pinned CA file missing: {ca_file}")
    require_live(config.tree)
    return PveApi(api_url, ident.token_id, token_secret(ident, environ),
                  ca_file=str(ca_path), **kwargs)


def api_for(target: Target, environ: dict | None = None, **kwargs):
    """Build a PveApi client for a target's identity."""
    from pve_api import PveApi

    if not target.api_url:
        raise ConfigError(f"target {target.name}: API URL unknown ({'; '.join(target.pending)})")
    if not target.ca_file or not Path(target.ca_file).exists():
        raise ConfigError(f"target {target.name}: pinned CA file missing: {target.ca_file}")
    require_live()
    url, tls_name = target.api_url, None
    if target.api_via:
        # The API port admits only the jump host: forward a local port through it. The
        # certificate must still hold the host of api_url, not the tunnel's 127.0.0.1.
        url = ApiTunnel.for_target(target).url(target.api_url)
        tls_name = parse.urlparse(target.api_url).hostname
    return PveApi(url, target.identity.token_id, token_secret(target.identity, environ),
                  ca_file=target.ca_file, tls_name=tls_name, **kwargs)


def _ignore_interrupt() -> None:
    for number in (signal.SIGINT, signal.SIGHUP):
        signal.signal(number, signal.SIG_IGN)


class ApiTunnel:
    """SSH local forward to a target's API through its jump host, closed at exit."""

    _open: dict[str, "ApiTunnel"] = {}

    def __init__(self, jump: str, user: str, host: str, port: int, ssh_config: Path,
                 runner=None, connect=None, clock=time.monotonic, sleep=time.sleep):
        self.local_port = _free_port()
        self.command = ["ssh", "-F", str(ssh_config), "-N", "-o", "ExitOnForwardFailure=yes", "-o", "BatchMode=yes",
                        "-L", f"127.0.0.1:{self.local_port}:{host}:{port}", f"{user}@{jump}"]
        env = ssh_env()
        # Ctrl-C and a closed terminal reach the whole process group, and the caller's cleanup still needs the
        # tunnel: ssh leaves a signal it finds ignored alone, and close() ends it.
        self._runner = runner or (lambda cmd: subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                                                               stderr=subprocess.PIPE, env=env,
                                                               preexec_fn=_ignore_interrupt))
        self._connect = connect or (lambda p: socket.create_connection(("127.0.0.1", p), timeout=1).close())
        self._clock, self._sleep = clock, sleep
        self.process = None

    @classmethod
    def for_target(cls, target: Target) -> "ApiTunnel":
        if target.name not in cls._open:
            parsed = parse.urlparse(target.api_url)
            tunnel = cls(target.api_via, target.ssh_user, parsed.hostname, parsed.port or 8006,
                         tree() / "metadata/config/private/ssh/agent_ssh_config")
            tunnel.start()
            cls._open[target.name] = tunnel
        return cls._open[target.name]

    def start(self, timeout: float = 30) -> None:
        self.process = self._runner(self.command)
        atexit.register(self.close)
        deadline = self._clock() + timeout
        while True:
            if self.process.poll() is not None:
                error_text = (self.process.stderr.read() or b"").decode(errors="replace").strip()
                raise ConfigError(f"API tunnel through {self.command[-1]} failed: {error_text or 'ssh exited'}")
            try:
                self._connect(self.local_port)
                return
            except OSError:
                if self._clock() >= deadline:
                    self.close()
                    raise ConfigError(f"API tunnel through {self.command[-1]} did not open in {timeout:.0f}s")
                self._sleep(0.2)

    def url(self, api_url: str) -> str:
        parsed = parse.urlparse(api_url)
        return parse.urlunparse(parsed._replace(netloc=f"127.0.0.1:{self.local_port}"))

    def close(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()


def ssh_env(environ: dict | None = None, root: Path | None = None) -> dict:
    """Environment for ssh with agent_ssh_config, as scripts/agent-ssh sets it.

    GRUMPYLAB_ROOT is the configuration tree, where agent_ssh_config's paths are;
    an example tree is refused. GRUMPYLAB_CORE is
    the core, for scripts/agent-jump in the ProxyCommand of every host behind a
    jump host. The agent keys are the configuration's, or on an agent host the fetched
    set's (checkout_paths.agent_keys_dir).
    """
    root = Path(root) if root else ROOT
    env = dict(os.environ if environ is None else environ)
    paths = tree(root)
    env["GRUMPYLAB_ROOT"] = str(require_live(paths))
    if not env.get("GRUMPYLAB_SECRETS_DIR"):
        try:
            env["GRUMPYLAB_SECRETS_DIR"] = str(agent_keys_dir(root, {**env, "GRUMPYLAB_CONFIG_DIR": str(paths.config)}))
        except ValueError as exc:
            raise ConfigError(str(exc)) from None
    env["GRUMPYLAB_CORE"] = str(paths.core)
    return env


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
