"""Agent sandbox guests inside the nested Proxmox host (Tier 2).

Every limit (VMID range, pool, storage, bridge, TTL, quotas, login user) comes
from metadata/config/private/agent-sandbox.yaml. The nested host's ACL is the
real boundary; these checks keep agents inside the intended envelope and make
reaping reliable.

The unit tests use a fake API, so a change here needs a guest in the agent sandbox too.
"""

from __future__ import annotations

from dataclasses import dataclass
import datetime as dt
import ipaddress
import math
import os
from pathlib import Path
import re
import time
from typing import Callable
from urllib import parse

import cloud_images as ci
from checkout_paths import main_checkout
from proxmox_config import Block, Config, Target, of_a_rehearsal
from pve_api import ApiError
from pve_guest import read_host_key
from pve_templates import disk_size_gib

NAME = re.compile(r"^[a-z][a-z0-9-]{0,40}[a-z0-9]$")
# How Proxmox refuses a VMID that another clone holds or has just created.
TAKEN = re.compile(r"can't lock file|already exists", re.IGNORECASE)
# Waits for cloud-init; on a failure, prints what failed. As root: on Red Hat's family an update of
# systemd during the first boot closes /run/cloud-init to everyone else, and a wait that can't see
# the state any more never ends.
CLOUD_INIT_WAIT = ("sudo -n cloud-init status --wait >/dev/null 2>&1; rc=$?; "
                   "[ $rc -eq 0 ] || sudo -n cloud-init status --long; exit $rc")
EXPIRY = "%Y%m%dt%H%Mz"
# The guests of a test firewall's run, by the start of their names (sandbox_firewall.py).
FIREWALL_GUESTS = ("fw-client", "fw-build", "fw-test")
# Nothing serves DHCP on the isolated test network. A guest's address there follows from its
# VMID, so no two have the same. The range is the one kept for tests (RFC 2544).
TEST_NETWORK = ipaddress.ip_network("198.18.0.0/16")
# `nat`, `test` for the isolated network alone, `both` for a second card on it.
NETWORKS = ("nat", "test", "both")
# For an image whose template and catalog entry name no size.
DEFAULT_DISK_GIB = 16


class SandboxError(RuntimeError):
    pass


def session_owner(root: Path) -> str:
    """Who a guest belongs to: the worktree's folder name (one session each), or `main`."""
    return ci.tag_safe(root.name) if main_checkout(root) else "main"


def expiry_tag(when: dt.datetime) -> str:
    return "expires-" + when.astimezone(dt.timezone.utc).strftime(EXPIRY)


def parse_expiry(tags: set[str]) -> dt.datetime | None:
    value = ci.tag_value(tags, "expires")
    if not value:
        return None
    try:
        return dt.datetime.strptime(value, EXPIRY).replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


@dataclass
class Guest:
    vmid: int
    name: str
    status: str
    tags: set[str]
    memory_mib: int
    disk_gib: float

    @property
    def expires(self) -> dt.datetime | None:
        return parse_expiry(self.tags)

    @property
    def image(self) -> str | None:
        return ci.tag_value(self.tags, "img")

    @property
    def owner(self) -> str | None:
        return ci.tag_value(self.tags, "owner")

    @property
    def network(self) -> str:
        return ci.tag_value(self.tags, "net") or "nat"


def test_bridge(inner: dict) -> str:
    """The bridge of the isolated test network."""
    bridge = inner.get("test_bridge")
    if not bridge or bridge == inner["nat"]["bridge"]:
        raise SandboxError("agent-sandbox.yaml: inner.test_bridge must name a bridge other than the NAT bridge")
    return bridge


def _node_vms(api, node: str) -> dict[int, dict]:
    return {int(vm["vmid"]): vm for vm in api.get(f"/nodes/{node}/qemu") or []}


def _of_a_firewall(name: str) -> bool:
    return name.startswith(tuple(f"sbx-{kind}" for kind in FIREWALL_GUESTS))


def refuse_while_a_firewall_runs(api, node: str, vmids: Block) -> None:
    """A test firewall may still have its factory login, so nothing else joins its network."""
    for vmid, vm in _node_vms(api, node).items():
        if vmid in vmids and _of_a_firewall(vm.get("name") or ""):
            raise SandboxError(f"a test firewall has the isolated test network: {vm['name']} ({vmid}); "
                               "try again when its run is over")


def refuse_while_guests_are_there(api, node: str, vmids: Block, bridge: str) -> None:
    """The other direction: no firewall starts while a guest has a card on the network, running or not."""
    for vmid, vm in _node_vms(api, node).items():
        if vmid not in vmids or vm.get("template") or _of_a_firewall(vm.get("name") or ""):
            continue
        try:
            config = api.get(f"/nodes/{node}/qemu/{vmid}/config") or {}
        except ApiError:
            if vmid in _node_vms(api, node):
                raise
            continue  # removed meanwhile
        if any(re.fullmatch(r"net\d+", key) and f"bridge={bridge}" in str(value).split(",")
               for key, value in config.items()):
            whose = ci.tag_value(ci.parse_tags(vm.get("tags")), "owner") or "an unknown session"
            raise SandboxError(f"{vm.get('name')} ({vmid}) of {whose} is on the isolated test network; "
                               "a test firewall needs it alone")


def guest_lines(guests: list[Guest]) -> list[str]:
    """`sandbox list`: one line per guest, or one line saying there is none."""
    if not guests:
        return ["no sandbox guests"]
    lines = []
    for guest in guests:
        expires = f"{guest.expires:%Y-%m-%d %H:%M}Z" if guest.expires else "never (reaped by gc)"
        lines.append(f"{guest.vmid:>6}  {guest.name:<24} {guest.status:<9} {guest.image or '?':<12} "
                     f"expires {expires}  owner {guest.owner or '?'}")
    return lines


class SandboxService:
    def __init__(self, api, target: Target, config: Config, *, now: Callable[[], dt.datetime] | None = None,
                 log: Callable[[str], None] = print, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic):
        self.api = api
        self.target = target
        self.config = config
        self.inner = config.sandbox["inner"]
        self.vmids = Block(self.inner["vmid_range"]["start"], self.inner["vmid_range"]["end"])
        self.now = now or (lambda: dt.datetime.now(dt.timezone.utc))
        self.log = log
        self.sleep = sleep
        self.clock = clock

    @property
    def node(self) -> str:
        return self.target.node

    # Inventory ---------------------------------------------------------------

    def guests(self) -> list[Guest]:
        found = []
        for vm in self.api.get(f"/nodes/{self.node}/qemu") or []:
            vmid = int(vm["vmid"])
            tags = ci.parse_tags(vm.get("tags"))
            if vmid not in self.vmids or "sandbox" not in tags or vm.get("template"):
                continue
            found.append(Guest(vmid, vm.get("name", ""), vm.get("status", ""), tags,
                               int(vm.get("maxmem", 0)) // (1024 * 1024), int(vm.get("maxdisk", 0)) / 1024 ** 3))
        return sorted(found, key=lambda g: g.vmid)

    def guest(self, vmid: int) -> Guest:
        if vmid not in self.vmids:
            raise SandboxError(f"VMID {vmid} is outside the sandbox range {self.vmids.start}-{self.vmids.end}")
        for guest in self.guests():
            if guest.vmid == vmid:
                return guest
        raise SandboxError(f"no sandbox guest with VMID {vmid}")

    def template_for(self, image_id: str) -> tuple[int, set[str]]:
        """The current template of an image: its VMID and tags."""
        current = []
        for vm in self.api.get(f"/nodes/{self.node}/qemu") or []:
            tags = ci.parse_tags(vm.get("tags"))
            if vm.get("template") and not of_a_rehearsal(int(vm["vmid"])) and {"template", "current", ci.tag_safe(f"img-{image_id}")} <= tags:
                current.append((int(vm["vmid"]), tags))
        if len(current) != 1:
            raise SandboxError(f"expected one current template for {image_id} in the sandbox, found {len(current)}")
        return current[0]

    def _disk_size(self, image_id: str, source: int, asked: int | None, catalog: int | None) -> int:
        """The guest's root disk in GiB: as asked, or the catalog's size. A clone never
        gets smaller than its template, which may be older than the catalog's size."""
        config = self.api.get(f"/nodes/{self.node}/qemu/{source}/config") or {}
        template = math.ceil(disk_size_gib(config.get("scsi0", "")) or 0)
        if asked and asked < template:
            raise SandboxError(f"--disk {asked} is less than the {image_id} template's {template} GiB; "
                               "a disk never shrinks")
        return asked or max(template, catalog or 0) or DEFAULT_DISK_GIB

    def _login(self, image_id: str, tags: set[str]) -> dict:
        """Cloud-init settings for the guest's login. A template with a login-
        tag creates it as cloud-init's default user, so the guest gets no ciuser
        (whose `user:` string cloud-init reports as deprecated); an older
        template still needs ciuser."""
        user = self.inner["guest"]["user"]
        login = ci.tag_value(tags, "login")
        if login is None:
            return {"ciuser": user}
        if login != user:
            raise SandboxError(f"the current {image_id} template logs in as {login}, not {user} "
                               "(agent-sandbox.yaml inner.guest.user); rebuild it")
        return {}

    def test_address(self, vmid: int) -> str:
        return str(TEST_NETWORK[vmid - self.vmids.start + 1])

    def _cards(self, network: str, vmid: int) -> dict:
        """The guest's network cards, with their addresses."""
        nat = f"virtio,bridge={self.inner['nat']['bridge']}"
        if network == "nat":
            return {"net0": nat, "ipconfig0": "ip=dhcp"}
        # No gateway: nothing on this network leads anywhere.
        test, address = f"virtio,bridge={test_bridge(self.inner)}", f"ip={self.test_address(vmid)}/{TEST_NETWORK.prefixlen}"
        if network == "test":
            return {"net0": test, "ipconfig0": address}
        return {"net0": nat, "ipconfig0": "ip=dhcp", "net1": test, "ipconfig1": address}

    def _check_network(self, network: str, guests: list[Guest], owner: str | None) -> None:
        if network not in NETWORKS:
            raise SandboxError(f"network must be one of {', '.join(NETWORKS)}")
        if network == "nat":
            return
        test_bridge(self.inner)
        refuse_while_a_firewall_runs(self.api, self.node, self.vmids)
        if network == "test" and not self._way_in(guests, owner):
            raise SandboxError("a guest on the test network alone is reached through a guest of yours that is on both "
                               "networks: create that one first, with --network both")

    @staticmethod
    def _way_in(guests: list[Guest], owner: str | None) -> Guest | None:
        """The running guest of that owner through which its guests on the test network alone are reached."""
        return next((g for g in guests if g.network == "both" and g.status == "running" and g.owner == owner), None)

    # Lifecycle ---------------------------------------------------------------

    def create(self, name: str, image_id: str | None = None, ttl_hours: int | None = None, cores: int | None = None,
               memory_mib: int | None = None, disk_gib: int | None = None, public_key: str = "",
               owner: str | None = None, extra: dict | None = None,
               claim: Callable[[int], None] | None = None, network: str = "nat") -> Guest:
        """`extra` is more VM settings, such as a second network card; `claim` as in `_clone`."""
        guest_cfg = self.inner["guest"]
        image_id = image_id or guest_cfg["default_image"]
        image = self.config.image(image_id)
        defaults = image.get("defaults") or {}
        cores = cores or defaults.get("cores", 2)
        memory_mib = memory_mib or defaults.get("memory_mib", 2048)
        ttl = self._ttl(ttl_hours)
        if not NAME.match(name):
            raise SandboxError("name must be lowercase letters, digits, and dashes (2-42 characters)")
        if not public_key.strip():
            raise SandboxError(f"{guest_cfg['public_key_env']} is not set; sandbox guests need the agent public key")
        guests = self.guests()
        source, source_tags = self.template_for(image_id)
        disk_gib = self._disk_size(image_id, source, disk_gib, defaults.get("disk_gib"))
        self._check_quota(guests, memory_mib, disk_gib)
        full_name = f"sbx-{name}"
        if any(g.name == full_name for g in guests):
            raise SandboxError(f"a sandbox guest named {full_name} already exists")
        login = self._login(image_id, source_tags)
        self._check_network(network, guests, owner)
        expires = self.now() + dt.timedelta(hours=ttl)
        tags = ["sandbox", ci.tag_safe(f"img-{image_id}"), expiry_tag(expires)]
        if owner:
            tags.append(f"owner-{owner}")
        if network != "nat":
            tags.append(f"net-{network}")
        vmid = self._clone(source, full_name, expires, claim)
        try:
            self.api.call("POST", self.node, f"/nodes/{self.node}/qemu/{vmid}/config", {
                "cores": cores,
                "memory": memory_mib,
                **self._cards(network, vmid),
                **login,
                "sshkeys": parse.quote(public_key.strip() + "\n", safe=""),
                "tags": ci.tags_value(tags),
                "description": f"Agent sandbox guest; expires {expires.isoformat()}",
                **(extra or {}),
            })
            self.api.call("PUT", self.node, f"/nodes/{self.node}/qemu/{vmid}/resize",
                          {"disk": "scsi0", "size": f"{disk_gib}G"})
            if network != "nat":
                # Again, now that a firewall's run can see this guest's card: one of the two stops.
                refuse_while_a_firewall_runs(self.api, self.node, self.vmids)
            self.api.call("POST", self.node, f"/nodes/{self.node}/qemu/{vmid}/status/start")
        except Exception:
            self.destroy(vmid, force=True)
            raise
        return Guest(vmid, full_name, "running", set(tags), memory_mib, disk_gib)

    def _names(self) -> dict[int, str]:
        """VMID to name of every VM on the node, including ones still being cloned."""
        return {int(vm["vmid"]): vm.get("name", "") for vm in self.api.get(f"/nodes/{self.node}/qemu") or []}

    def _clone(self, source: int, full_name: str, expires: dt.datetime,
               claim: Callable[[int], None] | None = None, timeout: float = 1800) -> int:
        """Clone to the lowest free VMID; take the next one if another session got there first.

        Taken means another VM is listed there, or Proxmox refused the VMID as
        locked or existing: a clone still running elsewhere may not be listed yet.
        `claim` is told each VMID before it is asked for.
        """
        tried: set[int] = set()
        for attempt in range(3):
            vmid = ci.allocate_vmid(self.vmids, set(self._names()) | tried)
            tried.add(vmid)
            if claim:
                claim(vmid)
            self.log(f"creating {full_name} ({vmid}) from template {source}, expires {expires:%Y-%m-%d %H:%M}Z")
            try:
                self.api.call("POST", self.node, f"/nodes/{self.node}/qemu/{source}/clone", {
                    "newid": vmid, "name": full_name, "pool": self.inner["pool"], "full": True,
                    "storage": self.inner["storage"],
                }, timeout=timeout)
                return vmid
            except ApiError as exc:
                taken = TAKEN.search(exc.message) or self._names().get(vmid, full_name) != full_name
                if attempt == 2 or not taken:
                    raise
                self.log(f"VMID {vmid} was taken by another session; trying the next one")
        raise AssertionError("unreachable")

    def _ttl(self, ttl_hours: int | None) -> int:
        ttl = self.inner["ttl"]
        hours = ttl_hours or ttl["default_hours"]
        if not 0 < hours <= ttl["max_hours"]:
            raise SandboxError(f"TTL must be between 1 and {ttl['max_hours']} hours")
        return hours

    def _check_quota(self, guests: list[Guest], memory_mib: int, disk_gib: float) -> None:
        quotas = self.inner["quotas"]
        if len(guests) + 1 > quotas["max_vms"]:
            raise SandboxError(f"quota: at most {quotas['max_vms']} sandbox guests")
        if sum(g.memory_mib for g in guests) + memory_mib > quotas["max_memory_mib"]:
            raise SandboxError(f"quota: total guest memory would exceed {quotas['max_memory_mib']} MiB")
        if sum(g.disk_gib for g in guests) + disk_gib > quotas["max_disk_gib"]:
            raise SandboxError(f"quota: total guest disk would exceed {quotas['max_disk_gib']} GiB")

    def active(self) -> list[Guest]:
        """Guests with time left."""
        return [g for g in self.guests() if g.expires and g.expires > self.now()]

    def extend(self, vmid: int, hours: int, latest: dt.datetime | None = None) -> dt.datetime:
        guest = self.guest(vmid)
        max_hours = self.inner["ttl"]["max_hours"]
        if not 0 < hours <= max_hours:
            raise SandboxError(f"extension must be between 1 and {max_hours} hours")
        expires = self.now() + dt.timedelta(hours=hours)
        if latest and expires > latest:
            raise SandboxError(f"no guest may live past {latest:%Y-%m-%d %H:%M}Z: the sandbox host is due for its rebuild")
        tags = {t for t in guest.tags if not t.startswith("expires-")} | {expiry_tag(expires)}
        self.api.call("POST", self.node, f"/nodes/{self.node}/qemu/{vmid}/config", {"tags": ci.tags_value(tags)})
        return expires

    def destroy(self, vmid: int, force: bool = False, expect: Guest | None = None) -> None:
        """Stop and delete a guest.

        With `expect`, the guest must still be that one, unchanged, before each
        step: VMIDs are reused, so another session may have removed it and
        created its own under the same number, or extended it.
        """
        if not force:
            self._same(vmid, expect)  # refuses anything that is not a sandbox guest
        elif vmid not in self.vmids:
            raise SandboxError(f"VMID {vmid} is outside the sandbox range")
        status = self.api.get(f"/nodes/{self.node}/qemu/{vmid}/status/current") or {}
        if status.get("status") == "running":
            self.api.call("POST", self.node, f"/nodes/{self.node}/qemu/{vmid}/status/stop")
            if expect:
                self._same(vmid, expect)
        self.api.call("DELETE", self.node, f"/nodes/{self.node}/qemu/{vmid}",
                      {"purge": True, "destroy-unreferenced-disks": True})
        self.log(f"destroyed sandbox guest {vmid}")

    def _same(self, vmid: int, expect: Guest | None) -> None:
        guest = self.guest(vmid)
        if expect and (guest.name, guest.tags) != (expect.name, expect.tags):
            raise SandboxError(f"VMID {vmid} is no longer {expect.name} as listed; leaving it alone")

    def gc(self, dry_run: bool = False) -> list[Guest]:
        now = self.now()
        expired = [g for g in self.guests() if g.expires is None or g.expires <= now]
        for guest in expired:
            reason = "no expiry tag" if guest.expires is None else f"expired {guest.expires:%Y-%m-%d %H:%M}Z"
            self.log(f"{'would destroy' if dry_run else 'destroying'} {guest.name} ({guest.vmid}): {reason}")
            if not dry_run:
                self.destroy(guest.vmid)
        return expired

    # One session's guest -----------------------------------------------------

    def up(self, name: str, owner: str, **options) -> Guest:
        """Reap expired guests, then create one that belongs to `owner`."""
        self.reap_expired()
        guest = self.create(name.removeprefix("sbx-"), owner=owner, **options)
        # Two sessions may create the same name at once, and guests are reached
        # by name: the one with the lower VMID keeps it.
        if any(other < guest.vmid and taken == guest.name for other, taken in self._names().items()):
            self.destroy(guest.vmid, expect=guest)
            raise SandboxError(f"another session created {guest.name} at the same time; use another name")
        return guest

    def reap_expired(self) -> None:
        """Destroy guests whose expiry has passed; leave every other guest alone.

        Unlike gc, a guest without an expiry tag is only reported. A guest that
        another session is removing or has extended is skipped.
        """
        now = self.now()
        for guest in self.guests():
            if guest.expires is None:
                self.log(f"left {guest.name} ({guest.vmid}) alone: no expiry tag; `sandbox gc` removes it")
            elif guest.expires <= now:
                self.log(f"removing {guest.name} ({guest.vmid}): expired {guest.expires:%Y-%m-%d %H:%M}Z")
                try:
                    self.destroy(guest.vmid, expect=guest)
                except (SandboxError, ApiError) as exc:
                    self.log(f"skipped {guest.name} ({guest.vmid}): {exc}")

    def wait_ready(self, guest: Guest, write_config: Callable[[], list[str]],
                   run: Callable[[str, float, bool], int], timeout: float) -> None:
        """Wait for the address, host key, SSH and cloud-init; write the SSH config on the way.

        `run` runs a command on the guest (command, timeout, quiet) and returns
        its exit code. cloud-init may replace the host key during first boot,
        so the key is read and pinned again until SSH accepts it.
        """
        deadline = self.clock() + timeout
        while True:
            if self.address_of(guest) and self.host_key(guest.vmid) and guest.name in write_config():
                if run("true", 60, True) == 0:
                    break
            if self.clock() >= deadline:
                raise SandboxError(f"{guest.name} did not accept SSH within {timeout:.0f}s; it is still there "
                                   f"({guest.vmid}): look at it, then `sandbox down {guest.name}`")
            self.sleep(5)
        self.log(f"{guest.name} accepts SSH; waiting for cloud-init")
        code = run(CLOUD_INIT_WAIT, max(30.0, deadline - self.clock()), False)
        if code == 2:  # recoverable errors: finished, with warnings
            self.log(f"{guest.name}: cloud-init finished with warnings (above)")
        elif code:
            raise SandboxError(f"{guest.name}: cloud-init did not finish cleanly (exit {code}); it is still there "
                               f"({guest.vmid}): look at it, then `sandbox down {guest.name}`")

    def down(self, name: str, owner: str) -> bool:
        """Destroy `owner`'s guest of that name; False if there is none."""
        full_name = name if name.startswith("sbx-") else f"sbx-{name}"
        named = [g for g in self.guests() if g.name == full_name]
        mine = [g for g in named if g.owner == owner]
        if named and not mine:
            whose = ", ".join(f"{g.vmid} belongs to {g.owner or 'an unknown session'}" for g in named)
            raise SandboxError(f"refusing to destroy {full_name}: {whose}, not to {owner}")
        for guest in mine:
            self.destroy(guest.vmid, expect=guest)
        return bool(mine)

    # SSH ---------------------------------------------------------------------

    def address_of(self, guest: Guest) -> str | None:
        """Where SSH reaches the guest: in the NAT network, or on the test network if it has no other."""
        if guest.network != "test":
            return self.guest_address(guest.vmid)
        address = self.test_address(guest.vmid)
        return self.guest_address(guest.vmid, f"{address}/32")

    def guest_address(self, vmid: int, network: str | None = None) -> str | None:
        nat = ipaddress.ip_network(network or self.inner["nat"]["cidr"])
        try:
            interfaces = self.api.get(f"/nodes/{self.node}/qemu/{vmid}/agent/network-get-interfaces") or {}
        except Exception:
            return None
        for interface in interfaces.get("result") or []:
            for address in interface.get("ip-addresses") or []:
                ip = address.get("ip-address")
                if ip and address.get("ip-address-type") == "ipv4" and ipaddress.ip_address(ip) in nat:
                    return ip
        return None

    def host_key(self, vmid: int) -> str | None:
        return read_host_key(self.api, self.node, vmid)

    def write_ssh_config(self, sandbox_host: str, jump_user: str) -> list[str]:
        """Write the gitignored SSH config and known_hosts for running guests.

        Guests are reached through the sandbox host (which itself is reached
        through the jump host by the main agent SSH config). Host keys are read out of
        band through the guest agent, never trusted on first use. A guest on the
        test network alone is reached through its owner's guest on both networks.
        """
        lines_config = ["# Generated by `scripts/sandbox ssh-config`; do not edit.",
                        "# Use it through scripts/agent-ssh, which sets GRUMPYLAB_ROOT, GRUMPYLAB_SECRETS_DIR",
                        "# and GRUMPYLAB_CORE; the hop to the sandbox host needs all three.", ""]
        lines_known = []
        written = []
        known_hosts = self.config.file(self.inner["known_hosts"], "agent-sandbox.yaml inner.known_hosts")
        # Paths relative to GRUMPYLAB_ROOT, the configuration tree (set by
        # scripts/agent-ssh and ssh_env), so the file works on the host and inside the toolbox alike.
        known_hosts_ref = "${GRUMPYLAB_ROOT}/" + self.inner["known_hosts"]
        agent_config_ref = "${GRUMPYLAB_ROOT}/metadata/config/private/ssh/agent_ssh_config"
        guests = self.guests()
        for guest in guests:
            if guest.status != "running":
                continue
            way = f"ProxyCommand ssh -F {agent_config_ref} -W %h:%p {jump_user}@{sandbox_host}"
            if guest.network == "test":
                through = self._way_in(guests, guest.owner)
                if not through:
                    self.log(f"skipping {guest.name}: its owner has no running guest on both networks")
                    continue
                way = f"ProxyJump {through.name}"
            address, key = self.address_of(guest), self.host_key(guest.vmid)
            if not address or not key:
                self.log(f"skipping {guest.name}: address or host key not available yet")
                continue
            lines_config += [
                f"Host {guest.name}",
                f"  HostName {address}",
                f"  User {self.inner['guest']['user']}",
                "  IdentityFile ${GRUMPYLAB_SECRETS_DIR}/agent-rw.key",
                f"  UserKnownHostsFile {known_hosts_ref}",
                f"  {way}",
                "",
            ]
            lines_known.append(f"{address} {key}")
            written.append(guest.name)
        config_path = self.config.file(self.inner["ssh_config"], "agent-sandbox.yaml inner.ssh_config")
        config_path.parent.mkdir(parents=True, exist_ok=True)
        _replace(known_hosts, "\n".join(lines_known) + ("\n" if lines_known else ""))
        _replace(config_path, "\n".join(lines_config) + "\n")
        return written


def _replace(path: Path, text: str) -> None:
    """Write in one step, so a command running at the same time never reads half a file."""
    partial = path.with_name(f".{path.name}.{os.getpid()}")
    partial.write_text(text)
    os.replace(partial, path)


def take_baseline(api, node: str, vmid: int, snapshot: str, replace: bool = False,
                  log: Callable[[str], None] = print) -> None:
    """Snapshot the outer sandbox host (disk only) as the reset point."""
    snapshots = {s.get("name") for s in api.get(f"/nodes/{node}/qemu/{vmid}/snapshot") or []}
    if snapshot in snapshots:
        if not replace:
            raise SandboxError(f"snapshot {snapshot!r} exists; pass --replace to retake it")
        api.call("DELETE", node, f"/nodes/{node}/qemu/{vmid}/snapshot/{snapshot}", timeout=1800)
    api.call("POST", node, f"/nodes/{node}/qemu/{vmid}/snapshot",
             {"snapname": snapshot, "vmstate": False, "description": "grumpyLab sandbox baseline"}, timeout=1800)
    log(f"sandbox host {vmid}: snapshot {snapshot} taken")


def reset_host(api, node: str, vmid: int, snapshot: str, log: Callable[[str], None] = print) -> None:
    """Roll the outer sandbox host VM back to its baseline snapshot and start it."""
    snapshots = {s.get("name") for s in api.get(f"/nodes/{node}/qemu/{vmid}/snapshot") or []}
    if snapshot not in snapshots:
        raise SandboxError(f"sandbox host {vmid} has no snapshot {snapshot!r}")
    status = api.get(f"/nodes/{node}/qemu/{vmid}/status/current") or {}
    if status.get("status") == "running":
        api.call("POST", node, f"/nodes/{node}/qemu/{vmid}/status/stop")
    api.call("POST", node, f"/nodes/{node}/qemu/{vmid}/snapshot/{snapshot}/rollback", timeout=1800)
    api.call("POST", node, f"/nodes/{node}/qemu/{vmid}/status/start")
    log(f"sandbox host {vmid} rolled back to {snapshot} and started")
