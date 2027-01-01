"""Cloud template lifecycle on one Proxmox target: plan, build, test, promote, prune.

All decisions come from configuration (proxmox_config.Target and the image
catalog); this module never hardcodes VMIDs, storage, networks, or images.
Templates are found by tags (cloud_images.template_tags), never by VMID.

The unit tests use a fake API, so a change here needs a build in the agent sandbox too.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import datetime as dt
import json
import os
import re
from pathlib import Path
import shlex
import subprocess
import tempfile
import time
from typing import Any, Callable, Protocol
from urllib import parse

import cloud_images as ci
from checkout_paths import tree
from proxmox_config import REHEARSAL_BLOCK, ROOT, Config, Target, of_a_rehearsal, ssh_env
from pve_api import Cut, held, run_to_end
from pve_guest import read_host_key

# On a VM that --keep or --keep-failed left, so that it doesn't look like a run at work.
KEPT = "kept"
# The names that build() and test() give (cloud_images.template_name): only a VM with such a name is this tool's.
BUILD_NAME = re.compile(r"tmpl-[a-z0-9.-]+-\d{8}-[0-9a-f]{8}")
TEST_NAME = re.compile(r"test-tmpl-[a-z0-9.-]+")
# A copy has this name from the request that restores it until it has tags of its own; before that it has its source's,
# `current` too. The time is when the restore began, in UTC: such a VM's own creation time is its source's.
UNFINISHED = re.compile(r"unfinished-(\d{8}-\d{6})-[a-z0-9.-]+")


# Behind every `make template-prune` that a message names.
SHOWS_FIRST = " (it removes at once; with TEMPLATE_ARGS=--dry-run it only shows what goes)"


def unfinished_name(name: str, now: float) -> str:
    return f"unfinished-{dt.datetime.fromtimestamp(now, dt.timezone.utc):%Y%m%d-%H%M%S}-{name}"[:63].rstrip(".-")


def unfinished_since(name: str) -> float | None:
    found = UNFINISHED.fullmatch(name)
    try:
        return dt.datetime.strptime(found[1], "%Y%m%d-%H%M%S").replace(tzinfo=dt.timezone.utc).timestamp() if found else None
    except ValueError:
        return None
BUILDER_VERSION = "1"
VENDOR_SNIPPET = "grumpylab-template-vendor.yaml"
PROVISION_PLAYBOOK = ROOT / "orchestration/ansible/playbooks/build-cloud-template.yml"
OWN_CONNECTIONS = ROOT / "orchestration/ansible/playbooks/vars/own-connections.yml"
TEST_PLAYBOOK = ROOT / "orchestration/ansible/playbooks/test-cloud-template.yml"
# Read through the guest agent when a build or test fails, before the VM is
# destroyed: (path, trailing lines to show, regex a line must match or None).
DIAGNOSTIC_FILES = [
    ("/run/cloud-init/status.json", 40, None),
    # Whether the interface got its name: the first interface's udev record, what the kernel
    # and cloud-init said, and which names and routes there are now.
    ("/run/udev/data/n2", 40, None),
    ("/var/log/kern.log", 12, r"renamed from|virtio_net|: (eth|en)\w+: "),
    ("/var/log/dmesg", 12, r"renamed from|virtio_net|: (eth|en)\w+: "),
    ("/var/log/cloud-init.log", 8, r"(?i)renam"),
    ("/proc/net/dev", 10, None),
    ("/proc/net/route", 10, None),
    ("/var/log/cloud-init.log", 25, r"(?i)renderer|network|WARNING|ERROR|Traceback"),
    ("/var/log/cloud-init.log", 15, None),
    ("/etc/network/interfaces", 40, None),
    ("/etc/network/interfaces.d/50-cloud-init", 40, None),
    ("/etc/netplan/50-cloud-init.yaml", 40, None),
]
AGENT_SSH_CONFIG = tree() / "metadata/config/private/ssh/agent_ssh_config"


@dataclass
class TemplateVm:
    vmid: int
    name: str
    tags: set[str]
    node: str

    @property
    def image(self) -> str | None:
        return ci.tag_value(self.tags, "img")

    @property
    def lifecycle(self) -> str | None:
        return ci.lifecycle_of(self.tags)

    @property
    def sha(self) -> str | None:
        return ci.tag_value(self.tags, "sha")

    @property
    def built(self) -> str:
        return ci.tag_value(self.tags, "built") or ""

    @property
    def base_vmid(self) -> int | None:
        value = ci.tag_value(self.tags, "base")
        return int(value) if value and value.isdigit() else None

    @property
    def order(self) -> tuple[str, int]:
        """Newer templates sort later: build date, then VMID."""
        return (self.built, self.vmid)


@dataclass
class Outcome:
    image_id: str
    result: str
    detail: str
    vmid: int | None = None


@dataclass
class Promotion:
    image_id: str
    template: TemplateVm
    previous: TemplateVm | None
    blocked_reason: str

    @property
    def blocked(self) -> bool:
        return bool(self.blocked_reason)

    def describe(self, dry_run: bool) -> str:
        if self.blocked:
            return f"{self.image_id}: {self.template.name} ({self.template.vmid}) {self.blocked_reason}"
        verb = "would promote" if dry_run else "promoting"
        previous = f", retiring {self.previous.name} ({self.previous.vmid})" if self.previous else ""
        return f"{self.image_id}: {verb} {self.template.name} ({self.template.vmid}){previous}"


@dataclass
class PlanItem:
    image_id: str
    action: str  # build | skip | blocked
    reason: str
    resolved: ci.Resolved | None = None
    base: TemplateVm | None = None
    digest: str | None = None
    version: str | None = None
    details: dict = field(default_factory=dict)


class Provisioner(Protocol):
    def provision(self, address: str, user: str, host_key: str, private_key: Path, extra_vars: dict,
                  playbooks: list[Path]) -> None: ...

    def keypair(self, directory: Path) -> tuple[Path, str]: ...


class AnsibleProvisioner:
    """Runs playbooks against a build VM over the agent SSH path.

    The build VM's host key comes from the guest agent (read through the API),
    so the SSH connection is verified strictly even though the VM is new.
    """

    def __init__(self, target: Target, runner: Callable[..., Any] = subprocess.run, environ: dict | None = None,
                 log: Callable[[str], None] = print, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic, ssh_timeout: float = 300):
        self.target = target
        self.runner = runner
        self.environ = dict(os.environ if environ is None else environ)
        self.log = log
        self.sleep = sleep
        self.clock = clock
        self.ssh_timeout = ssh_timeout

    def keypair(self, directory: Path) -> tuple[Path, str]:
        key = directory / "build_key"
        self.runner(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "pve-template-build", "-f", str(key)],
                    check=True)
        return key, (directory / "build_key.pub").read_text().strip()

    def ssh_files(self, directory: Path, address: str, user: str, host_key: str, private_key: Path) -> Path:
        # Build addresses carry their prefix length (192.0.2.100/24); SSH needs the bare IP.
        address = address.split("/", 1)[0]
        known_hosts = directory / "known_hosts"
        known_hosts.write_text(f"{address} {host_key}\n")
        if not self.target.ssh_jumps:
            raise RuntimeError(f"target {self.target.name}: no SSH jump hosts configured")
        last_jump = self.target.ssh_jumps[-1]
        proxy = (f"ssh -F {shlex.quote(str(AGENT_SSH_CONFIG))} -W %h:%p "
                 f"{shlex.quote(self.target.ssh_user + '@' + last_jump)}")
        config = directory / "ssh_config"
        config.write_text("\n".join([
            "Host build",
            f"  HostName {address}",
            f"  User {user}",
            f"  IdentityFile {private_key}",
            "  IdentitiesOnly yes",
            f"  UserKnownHostsFile {known_hosts}",
            "  GlobalKnownHostsFile /dev/null",
            "  StrictHostKeyChecking yes",
            "  UpdateHostKeys no",
            "  BatchMode yes",
            "  ForwardAgent no",
            f"  ProxyCommand {proxy}",
            "",
        ]))
        return config

    def inventory(self, directory: Path, ssh_config: Path, user: str) -> Path:
        inventory = directory / "inventory.json"
        inventory.write_text(json.dumps({
            "all": {"hosts": {"build": {
                "ansible_host": "build",
                "ansible_user": user,
                "ansible_ssh_common_args": f"-F {ssh_config}",
                # Whatever the settings say: with the check off, Ansible would add
                # StrictHostKeyChecking=no ahead of the config and drop the pinned key.
                "ansible_host_key_checking": True,
                "ansible_python_interpreter": "auto_silent",
            }}}
        }))
        return inventory

    def wait_ssh(self, ssh_config: Path, env: dict) -> None:
        """Wait until the build VM accepts the build key over the jump path.

        The guest agent can answer before sshd and cloud-init's key install
        are done; Ansible would fail at once and hide the SSH error.
        """
        deadline = self.clock() + self.ssh_timeout
        while True:
            result = self.runner(["ssh", "-F", str(ssh_config), "-o", "ConnectTimeout=15", "build", "true"],
                                 check=False, env=env, capture_output=True, text=True)
            if result.returncode == 0:
                return
            error = (result.stderr or "").strip().splitlines()
            if self.clock() >= deadline:
                raise RuntimeError(f"SSH to the build VM failed for {self.ssh_timeout:.0f}s: "
                                   + (" | ".join(error[-3:]) or f"exit {result.returncode}"))
            self.sleep(10)

    def provision(self, address: str, user: str, host_key: str, private_key: Path, extra_vars: dict,
                  playbooks: list[Path]) -> None:
        directory = private_key.parent
        ssh_config = self.ssh_files(directory, address, user, host_key, private_key)
        inventory = self.inventory(directory, ssh_config, user)
        vars_file = directory / "vars.json"
        vars_file.write_text(json.dumps(extra_vars))
        env = ssh_env(self.environ, ROOT)
        self.wait_ssh(ssh_config, env)
        env.setdefault("ANSIBLE_CONFIG", str(ROOT / "orchestration/ansible/ansible.cfg"))
        env["ANSIBLE_HOST_KEY_CHECKING"] = "True"
        for playbook in playbooks:
            self.runner(["ansible-playbook", "-i", str(inventory), "-e", f"@{vars_file}", "-e", f"@{OWN_CONNECTIONS}",
                         str(playbook)],
                        check=True, env=env)


class TemplateService:
    def __init__(self, api, target: Target, config: Config, *, provisioner: Provisioner | None = None,
                 resolver: Callable[[dict], ci.Resolved] = ci.resolve, today: Callable[[], dt.date] = dt.date.today,
                 log: Callable[[str], None] = print, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic, now: Callable[[], float] = time.time):
        self.api = api
        self.target = target
        self.config = config
        self.provisioner = provisioner
        self.resolver = resolver
        self.today = today
        self.log = log
        self.sleep = sleep
        self.clock = clock
        self.now = now

    # Inventory ---------------------------------------------------------------

    @property
    def node(self) -> str:
        return self.target.node

    def _vms(self) -> list[dict]:
        """The node's VMs. In the sandbox a rehearsal sees only its own, and everything else none of them."""
        found = self.api.get(f"/nodes/{self.node}/qemu") or []
        if self.target.kind != "sandbox":
            return found
        rehearsal = self.target.vmid_block == REHEARSAL_BLOCK
        return [vm for vm in found if of_a_rehearsal(int(vm["vmid"])) == rehearsal]

    def run_to_end(self, method: str, path: str, params: dict | None = None, timeout: float = 900) -> Any:
        return run_to_end(self.api, method, self.node, path, params, timeout, self.log)

    def templates(self, image_id: str | None = None) -> list[TemplateVm]:
        found = []
        for vm in self._vms():
            tags = ci.parse_tags(vm.get("tags"))
            if "template" not in tags or not vm.get("template") or unfinished_since(str(vm.get("name") or "")) is not None:
                continue
            item = TemplateVm(int(vm["vmid"]), vm.get("name", ""), tags, self.node)
            if image_id is None or item.image == ci.tag_safe(image_id):
                found.append(item)
        return sorted(found, key=lambda t: (t.image or "", t.built, t.vmid))

    def find(self, image_id: str, lifecycle: str) -> list[TemplateVm]:
        return [t for t in self.templates(image_id) if t.lifecycle == lifecycle]

    def current(self, image_id: str) -> TemplateVm | None:
        """The one current template. A promotion or a rollback that was killed halfway stops here, and the message says how to end it.

        The two can be told apart: a promotion makes the new one `current` first, a rollback the old one `failed` first.
        """
        templates = self.templates(image_id)
        current = sorted((t for t in templates if t.lifecycle == "current"), key=lambda t: t.order)
        where = f"TEMPLATE_TARGET={self.target.name} TEMPLATE_IMAGE={image_id}"
        if len(current) > 1:
            newest = current[-1]
            raise RuntimeError(
                f"{image_id}: more than one template is tagged current: {', '.join(f'{t.name} ({t.vmid})' for t in current)}. "
                f"A promotion was broken off; make template-promote {where} TEMPLATE_ARGS='--vmid {newest.vmid}' ends it: "
                f"{newest.vmid}, the newest, stays current. To keep another one, give its number")
        if not current and self._half_rolled_back(templates):
            raise RuntimeError(f"{image_id}: no template is current, because a rollback was broken off; make template-rollback {where} ends it")
        return current[0] if current else None

    @staticmethod
    def _half_rolled_back(templates: list[TemplateVm]) -> bool:
        """None is current, and the newest one that ever was is newer than a retired one and `failed`: only a rollback does that."""
        states = {t.lifecycle for t in templates}
        return "current" not in states and {"failed", "retired"} <= states and (
            max(t.order for t in templates if t.lifecycle == "failed") > max(t.order for t in templates if t.lifecycle == "retired"))

    def used_vmids(self) -> set[int]:
        return {int(vm["vmid"]) for vm in self._vms()}

    def used_addresses(self) -> set[str]:
        used = set()
        for vm in self._vms():
            vmid = int(vm["vmid"])
            if vmid not in self.target.vmid_block and vmid not in self.target.test_vmid_block:
                continue
            config = self.api.get(f"/nodes/{self.node}/qemu/{vmid}/config") or {}
            ip = ci.ipconfig_ip(config.get("ipconfig0"))
            if ip:
                used.add(ip)
        return used

    # One run per image -------------------------------------------------------

    def other_run(self, image_id: str) -> str:
        """Why no build or copy of this image may start here now, or "": a build VM or a test clone of it is there.

        Found by VMID, because a VM gets its tags only after it was created. Two runs that look in the
        same moment choose the same VMID, and Proxmox refuses the second one's VM.
        """
        builds = ci.image_vmids(self.target.vmid_block, self.config.image(image_id)["vmid_slot"])
        tests = [ci.test_vmid(vmid, self.target.vmid_block, self.target.test_vmid_block) for vmid in builds]
        for vm in self._vms():
            if int(vm["vmid"]) in {*builds, *tests} and self.vm_kind(vm) not in ("template", "kept", "foreign"):
                return self._other_run(vm)
        return ""

    def taken_vmids(self, image_id: str) -> set[int]:
        """Numbers that a new template of this image can't have: used ones, and those whose test clone's number is somebody else's."""
        taken = self.used_vmids()
        foreign = {int(vm["vmid"]): vm for vm in self._vms() if int(vm["vmid"]) in {*self.target.vmid_block, *self.target.test_vmid_block}
                   and self.vm_kind(vm) == "foreign"}
        for vmid in ci.image_vmids(self.target.vmid_block, self.config.image(image_id)["vmid_slot"]):
            for number in (vmid, ci.test_vmid(vmid, self.target.vmid_block, self.target.test_vmid_block)):
                if number in foreign:
                    taken.add(vmid)
                    self.log(f"{image_id}: {vmid} is passed over: {number} is somebody else's VM, {foreign[number].get('name') or 'without a name'}")
        return taken

    def vm_kind(self, vm: dict) -> str:
        """What a VM in this target's template or test numbers is. Whatever isn't clearly this tool's is "foreign".

        "copy": it has a template's lifecycle tag and is none. A restored template is that until it is a template
        again, and so is a clone that somebody made of one. Its creation time can be its source's, so its age says nothing.
        "unfinished": a restored copy that doesn't have its own tags yet. Its name says so, and since when.
        """
        tags, name = ci.parse_tags(vm.get("tags")), str(vm.get("name") or "")
        if unfinished_since(name) is not None:  # never a template; while Proxmox is at work on it, nothing removes it
            return "locked" if vm.get("lock") else "unfinished"
        if vm.get("template"):
            return "template"
        if KEPT in tags:
            return "kept"
        if vm.get("lock"):  # Proxmox is creating, cloning or restoring it
            return "locked"
        if int(vm["vmid"]) in self.target.test_vmid_block:
            return "test" if "template-test" in tags else "copy" if TEST_NAME.fullmatch(name) else "foreign"
        if not BUILD_NAME.fullmatch(name):
            return "foreign"
        # A build VM has no tag at first, then `building`.
        return "copy" if tags & set(ci.LIFECYCLE) else "build" if not tags or "building" in tags else "foreign"

    def _age(self, vm: dict) -> float | None:
        since = unfinished_since(str(vm.get("name") or ""))
        if since is not None:
            return max(0, self.now() - since)
        try:
            created = _created((self.api.get(f"/nodes/{self.node}/qemu/{vm['vmid']}/config") or {}).get("meta"))
        except Exception:  # it may be gone by now, or not be complete yet
            created = None
        return None if created is None else max(0, self.now() - created)

    def _other_run(self, vm: dict) -> str:
        """Whose VM that probably is, and what to do."""
        kind, hours = self.vm_kind(vm), self.target.stale_vm_hours
        prune = f"make template-prune TEMPLATE_TARGET={self.target.name}{SHOWS_FIRST}"
        what = f"{vm.get('name') or 'without a name'} ({vm['vmid']}, {vm.get('status', 'unknown')}"
        if kind == "foreign":
            return (f"VM {what}) has the number of this template's test clone, and no test made it. "
                    "Nothing was changed. Find out whose it is; it has to get another number")
        if kind == "copy":
            return (f"VM {what}) has a template's name and tags and is none: another run is restoring or cloning it, or was broken off, "
                    "or somebody cloned a template. Wait until no other run is at work. If it is still there then, a person has to look at it: "
                    "its age can't be told, so template-prune never removes it")
        if kind == "locked":
            return f"another run is probably at work: VM {what}, Proxmox is at work on it: {vm['lock']}) is there. Wait until it has ended, then run this again"
        what = f"{ {'test': 'test clone', 'unfinished': 'unfinished copy'}.get(kind, 'build VM')} {what}"
        age = self._age(vm)
        if age is not None and age > hours * 3600:
            return f"{what}, {age / 3600:.0f} h old) is left from a broken-off run; remove it with {prune}, then run this again"
        since = "" if age is None else f", {age / 60:.0f} min old"
        return (f"another run is probably at work: {what}{since}) is there. Wait until it has ended, then run this again. "
                f"If it was broken off, {prune} removes this VM once it is {hours:g} h old")

    def require_no_other_run(self, image_id: str) -> None:
        reason = self.other_run(image_id)
        if reason:
            raise RuntimeError(f"{image_id}: {reason}")

    def require_free_clone(self, clone_id: int) -> None:
        for vm in self._vms():
            if int(vm["vmid"]) == clone_id:
                if KEPT in ci.parse_tags(vm.get("tags")):
                    raise RuntimeError(f"test clone {clone_id} was kept by an earlier --keep; destroy it first")
                raise RuntimeError(self._other_run(vm))

    def keep(self, vmid: int, *tags: str) -> None:
        """Mark a VM that --keep or --keep-failed leaves: nobody is at work on it."""
        self.api.call("POST", self.node, f"/nodes/{self.node}/qemu/{vmid}/config", {"tags": ci.tags_value([*tags, KEPT])})

    # Plan --------------------------------------------------------------------

    def plan(self, image_ids: list[str] | None = None, force: bool = False) -> list[PlanItem]:
        items = []
        for image_id in image_ids or self.target.images:
            if image_id not in self.target.images:
                items.append(PlanItem(image_id, "blocked", f"not enabled on target {self.target.name}"))
                continue
            if image_id in self.target.unrunnable:
                items.append(PlanItem(image_id, "blocked", self.target.unrunnable[image_id]))
                continue
            image = self.config.image(image_id)
            existing = self.templates(image_id)
            if image.get("base"):
                items.append(self._plan_derived(image, existing, force))
                continue
            try:
                resolved = self.resolver(image)
            except ci.ResolveError as exc:
                items.append(PlanItem(image_id, "blocked", f"resolution failed: {exc}"))
                continue
            same = [t for t in existing if t.sha == resolved.digest[:12] and t.lifecycle != "retired"]
            match = [t for t in same if self._has_catalog_disk(t, image)]
            if match and not force:
                items.append(PlanItem(image_id, "skip", f"{_already_built(match)} from this image", resolved,
                                      digest=resolved.digest, version=resolved.version))
            else:
                items.append(PlanItem(image_id, "build", f"{resolved.version} from {resolved.image_url}"
                                      + self._disk_reason(image, same, match), resolved,
                                      digest=resolved.digest, version=resolved.version))
        return items

    def _plan_derived(self, image: dict, existing: list[TemplateVm], force: bool) -> PlanItem:
        # Build from the newest tested or current base, so a refreshed base and
        # its derived images can be tested together and promoted as one batch.
        bases = [t for t in self.templates(image["base"]) if t.lifecycle in ("tested", "current")]
        base = max(bases, key=lambda t: t.order) if bases else None
        if not base:
            return PlanItem(image["id"], "blocked", f"base image {image['base']} has no tested or current template")
        playbook = self.config.build_playbook(image)
        inputs = [playbook] + sorted(p for p in (ROOT / "orchestration/ansible/roles/pve_host").rglob("*") if p.is_file())
        digest = ci.derived_digest(base.sha or "", inputs)
        version = f"{base.built}-{(base.sha or '')[:6]}"
        same = [t for t in existing if t.sha == digest[:12] and t.lifecycle != "retired"]
        match = [t for t in same if self._has_catalog_disk(t, image)]
        if match and not force:
            return PlanItem(image["id"], "skip", f"{_already_built(match)} from base {base.name}",
                            base=base, digest=digest, version=version)
        size, base_size = _catalog_disk_gib(image), self.disk_gib(base.vmid)
        if size and base_size and base_size > size:
            return PlanItem(image["id"], "blocked", f"base {base.name} ({base.vmid}) has a {base_size:g} GiB disk, and "
                            f"the catalog says {size} GiB; a disk never shrinks, so rebuild {image['base']} first")
        return PlanItem(image["id"], "build", f"from base {base.name} ({base.vmid})"
                        + self._disk_reason(image, same, match), base=base, digest=digest, version=version)

    def disk_gib(self, vmid: int) -> float | None:
        """The size of a VM's root disk, or None when its configuration doesn't say."""
        config = self.api.get(f"/nodes/{self.node}/qemu/{vmid}/config") or {}
        return disk_size_gib(config.get("scsi0", ""))

    def _has_catalog_disk(self, template: TemplateVm, image: dict) -> bool:
        """The digest doesn't cover the disk size, so a changed size is found here. An unknown size counts as right."""
        size, current = _catalog_disk_gib(image), self.disk_gib(template.vmid)
        return not size or current is None or current == size

    @staticmethod
    def _disk_reason(image: dict, same: list[TemplateVm], match: list[TemplateVm]) -> str:
        return f"; the disk changes to {_catalog_disk_gib(image)} GiB" if same and not match else ""

    # Build -------------------------------------------------------------------

    def build(self, item: PlanItem, keep_failed: bool = False) -> TemplateVm:
        if item.action != "build":
            raise RuntimeError(f"{item.image_id}: nothing to build ({item.reason})")
        if self.provisioner is None:
            raise RuntimeError("no provisioner configured")
        self.require_no_other_run(item.image_id)
        image = self.config.image(item.image_id)
        built = self.today()
        name = ci.template_name(item.image_id, built, item.digest)
        existing = self.templates(item.image_id)
        latest = max(existing, key=lambda t: (t.built, t.vmid)).vmid if existing else None
        vmid = ci.allocate_generation(ci.image_vmids(self.target.vmid_block, image["vmid_slot"]),
                                      self.taken_vmids(item.image_id), latest)
        address = ci.allocate_address(self.target.build_network.addresses, self.used_addresses())
        self.log(f"building {name} as VMID {vmid} at {address}")
        created = False
        with tempfile.TemporaryDirectory(prefix="pve-template-") as tmp:
            private_key, public_key = self.provisioner.keypair(Path(tmp))
            try:
                if item.base:
                    self._clone(item.base.vmid, vmid, name, self.target.template_pool)
                    created = True
                    self._configure(vmid, image, address, public_key, name, item)
                else:
                    volid = self.ensure_cached(item.resolved)
                    self._create(vmid, image, volid, address, public_key, name, item)
                    created = True
                self._resize(vmid, image)
                self._start(vmid)
                self.log(f"started VMID {vmid}; waiting for the guest agent and SSH host key")
                host_key = self.read_host_key(vmid)
                self.log(f"host key read: {host_key.split()[0]}; provisioning with Ansible")
                playbooks = []
                if image.get("build_playbook"):
                    playbooks.append(self.config.build_playbook(image))
                playbooks.append(PROVISION_PLAYBOOK)
                user = image["guest"]["default_user"]
                self.provisioner.provision(address, user, host_key, private_key, self._provision_vars(image, user),
                                           playbooks)
                self.log(f"provisioned; shutting down VMID {vmid} and converting it to a template")
                self._shutdown(vmid)
                self._finalize(vmid, image, item, built)
            except Exception:
                if created:
                    self.diagnose(vmid)
                if created and keep_failed:
                    self.keep(vmid, "building", ci.tag_safe(f"img-{item.image_id}"))
                elif created:
                    self.log(f"build failed; destroying VMID {vmid}")
                    self.destroy(vmid)
                raise
        self.log(f"built candidate {name} ({vmid})")
        return TemplateVm(vmid, name, set(self._tags(image, item, built, "candidate")), self.node)

    def _tags(self, image: dict, item: PlanItem, built: dt.date, lifecycle: str) -> list[str]:
        return ci.template_tags(image, item.version, item.digest, built, lifecycle,
                                base_vmid=item.base.vmid if item.base else None, login=self.target.login_user)

    def ensure_cached(self, resolved: ci.Resolved) -> str:
        storage = self.target.image_cache_storage
        volid = f"{storage}:import/{resolved.cache_filename}"
        content = self.api.get(f"/nodes/{self.node}/storage/{storage}/content", {"content": "import"}) or []
        if any(entry.get("volid") == volid for entry in content):
            self.log(f"image cached: {volid}")
            return volid
        self.log(f"downloading {resolved.image_url} into {volid}")
        self.api.call("POST", self.node, f"/nodes/{self.node}/storage/{storage}/download-url", {
            "content": "import",
            "filename": resolved.cache_filename,
            "url": resolved.image_url,
            "checksum": resolved.digest,
            "checksum-algorithm": resolved.checksum_algorithm,
            "verify-certificates": True,
        }, timeout=3600)
        return volid

    def _cloudinit_params(self, image: dict, address: str, public_key: str, item: PlanItem) -> dict:
        network = self.target.build_network
        ipconfig = f"ip={address}" + (f",gw={network.gateway}" if network.gateway else "")
        return {
            "ipconfig0": ipconfig,
            "nameserver": " ".join(network.dns_servers) or None,
            "searchdomain": network.search_domain,
            # The API expects the key list URL-encoded inside the form value.
            "sshkeys": parse.quote(public_key + "\n", safe=""),
            "cicustom": f"vendor={self.target.vendor_snippet}",
            "citype": image["guest"].get("citype", "nocloud"),
            "tags": ci.tags_value(["building", ci.tag_safe(f"img-{image['id']}")]),
        }

    def _hardware_params(self, image: dict) -> dict:
        guest = image["guest"]
        defaults = image.get("defaults") or {}
        return {
            "ostype": guest.get("ostype", "l26"),
            "machine": guest.get("machine"),
            "bios": guest.get("bios"),
            "cpu": guest.get("cpu"),
            "scsihw": guest.get("scsihw", "virtio-scsi-single"),
            "cores": defaults.get("cores", 2),
            "memory": defaults.get("memory_mib", 2048),
            "balloon": 0,
            "agent": "enabled=1",
            "net0": f"virtio,bridge={self.target.build_network.bridge}",
            "serial0": "socket" if guest.get("serial_console", True) else None,
            "vga": "serial0" if guest.get("serial_console", True) else None,
        }

    def _create(self, vmid: int, image: dict, volid: str, address: str, public_key: str, name: str,
                item: PlanItem) -> None:
        storage = self.target.template_storage
        params = {
            "vmid": vmid,
            "name": name,
            "pool": self.target.template_pool,
            "scsi0": f"{storage}:0,import-from={volid},discard=on",
            "ide2": f"{storage}:cloudinit",
            "boot": "order=scsi0",
            **self._hardware_params(image),
            **self._cloudinit_params(image, address, public_key, item),
            **self._build_login(image),
        }
        # PVE checks tags on create against /vms/<vmid> before the VM joins its
        # pool, so a pool-scoped token cannot set them there; set them after.
        tags = params.pop("tags", None)
        self.api.call("POST", self.node, f"/nodes/{self.node}/qemu", params, timeout=1800)
        if tags:
            self.api.call("POST", self.node, f"/nodes/{self.node}/qemu/{vmid}/config", {"tags": tags})

    def _clone(self, source: int, vmid: int, name: str, pool: str, storage: str | None = None) -> None:
        try:
            self.run_to_end("POST", f"/nodes/{self.node}/qemu/{source}/clone", {
                "newid": vmid,
                "name": name,
                "pool": pool,
                "full": True,
                "storage": storage or self.target.template_storage,
            }, timeout=1800)
        except Cut as cut:
            if cut.done:
                self.log(f"removing the clone {vmid}")
                self.destroy(vmid)
            raise

    def _configure(self, vmid: int, image: dict, address: str, public_key: str, name: str, item: PlanItem) -> None:
        params = {**self._hardware_params(image), **self._cloudinit_params(image, address, public_key, item),
                  **self._build_login(image)}
        self.api.call("POST", self.node, f"/nodes/{self.node}/qemu/{vmid}/config", params)

    @staticmethod
    def _build_login(image: dict) -> dict:
        """A build VM logs in as the image's own user, also when its base template
        already carries the target's login as cloud-init's default user. The
        build removes that user again; templates keep no ciuser."""
        return {"ciuser": image["guest"]["default_user"]}

    def _resize(self, vmid: int, image: dict) -> None:
        size = _catalog_disk_gib(image)
        if not size:
            return
        current = self.disk_gib(vmid)
        if current is not None and current > size:
            # Accepted, it would differ from the catalog and be built again on every refresh.
            raise RuntimeError(f"{image['id']}: the image needs {current:g} GiB, more than the catalog's disk_gib "
                               f"({size}); a disk never shrinks, so raise disk_gib")
        if current == size:
            return
        self.api.call("PUT", self.node, f"/nodes/{self.node}/qemu/{vmid}/resize", {"disk": "scsi0", "size": f"{size}G"})

    def _start(self, vmid: int) -> None:
        self.api.call("POST", self.node, f"/nodes/{self.node}/qemu/{vmid}/status/start")

    def wait_agent(self, vmid: int, timeout: float = 900) -> None:
        deadline = self.clock() + timeout
        while True:
            try:
                self.api.post(f"/nodes/{self.node}/qemu/{vmid}/agent/ping")
                return
            except Exception:  # agent not up yet
                if self.clock() >= deadline:
                    raise RuntimeError(f"guest agent on VMID {vmid} did not answer within {timeout}s")
                self.sleep(5)

    def diagnose(self, vmid: int) -> None:
        """Best effort: log the tail of guest files that explain a failed build."""
        for path, lines, pattern in DIAGNOSTIC_FILES:
            try:
                data = self.api.get(f"/nodes/{self.node}/qemu/{vmid}/agent/file-read", {"file": path}) or {}
            except Exception as exc:  # agent down, file missing, or reads blocked
                self.log(f"diagnostics: {path}: unreadable ({exc})")
                continue
            content = (data.get("content") or "").splitlines()
            if pattern:
                content = [line for line in content if re.search(pattern, line)]
            tail = content[-lines:]
            matching = f" matching {pattern}" if pattern else ""
            self.log(f"diagnostics: last {len(tail)} lines of {path}{matching}:")
            for line in tail:
                self.log(f"  {line}")

    def read_host_key(self, vmid: int, timeout: float = 900) -> str:
        """Read the VM's SSH host key out of band through the guest agent."""
        self.wait_agent(vmid, timeout)
        deadline = self.clock() + timeout
        errors: list[str] = []
        while True:
            key = read_host_key(self.api, self.node, vmid, errors=errors)  # None until host keys exist
            if key:
                return key
            if self.clock() >= deadline:
                reason = f": {errors[-1]}" if errors else " (file empty or not a host key)"
                raise RuntimeError(f"no SSH host key readable on VMID {vmid}{reason}")
            self.sleep(5)

    def _provision_vars(self, image: dict, user: str) -> dict:
        provision = image.get("provision") or {}
        return {
            "template_provision_package_manager": provision.get("package_manager"),
            "template_provision_packages": provision.get("packages") or [],
            "template_provision_services": provision.get("services") or [],
            "template_provision_upgrade": bool(provision.get("upgrade", True)),
            "template_provision_build_user": user,
            "template_provision_login_user": self.target.login_user,
        }

    def _shutdown(self, vmid: int, timeout: float = 600) -> None:
        self.api.call("POST", self.node, f"/nodes/{self.node}/qemu/{vmid}/status/shutdown",
                      {"timeout": int(timeout), "forceStop": True}, timeout=timeout + 60)

    def _finalize(self, vmid: int, image: dict, item: PlanItem, built: dt.date) -> None:
        details = {
            "image": item.image_id,
            "version": item.version,
            "digest": item.digest,
            "built": built.isoformat(),
            "builder": BUILDER_VERSION,
        }
        if item.resolved:
            details.update({"source": item.resolved.image_url, "checksums": item.resolved.checksums_url,
                            "algorithm": item.resolved.checksum_algorithm, "signature": item.resolved.signature})
        if item.base:
            details.update({"base": f"{item.base.name} ({item.base.vmid})", "base_sha": item.base.sha})
        self.api.call("POST", self.node, f"/nodes/{self.node}/qemu/{vmid}/config", {
            "delete": "ipconfig0,sshkeys,cicustom,nameserver,searchdomain,ciuser",
            "tags": ci.tags_value(self._tags(image, item, built, "candidate")),
            "description": ci.provenance(details),
        })
        self.api.call("POST", self.node, f"/nodes/{self.node}/qemu/{vmid}/template")

    # Test --------------------------------------------------------------------

    def dns_check_name(self, image: dict) -> str:
        """Host of the image's (or its base's) vendor index: a name every clone must resolve."""
        while not (image.get("source") or {}).get("index_url") and image.get("base"):
            image = self.config.image(image["base"])
        return parse.urlparse((image.get("source") or {}).get("index_url") or "").hostname or ""

    def test(self, image_id: str, vmid: int | None = None, keep: bool = False) -> TemplateVm:
        # The newest candidate or tested template; --vmid may also retest a
        # failed one.
        candidates = [t for t in self.templates(image_id) if t.lifecycle in ("candidate", "tested")]
        if vmid is not None:
            candidates = [t for t in self.templates(image_id) if t.vmid == vmid
                          and t.lifecycle in ("candidate", "tested", "failed")]
        if not candidates:
            raise RuntimeError(f"{image_id}: no candidate template to test")
        template = candidates[-1]
        image = self.config.image(image_id)
        # The test logs in as the login baked into the template; a template
        # built before logins were baked in has none to log in as.
        login = ci.tag_value(template.tags, "login")
        if not login:
            raise RuntimeError(f"{image_id}: {template.name} ({template.vmid}) has no login- tag; it was built "
                               "before the login was baked in, so build a new one")
        clone_id = ci.test_vmid(template.vmid, self.target.vmid_block, self.target.test_vmid_block)
        self.require_free_clone(clone_id)
        address = ci.allocate_address(self.target.build_network.addresses, self.used_addresses())
        name = f"test-{template.name}"[:63]
        self.log(f"testing {template.name} as clone {clone_id} at {address}")
        with tempfile.TemporaryDirectory(prefix="pve-template-test-") as tmp:
            private_key, public_key = self.provisioner.keypair(Path(tmp))
            created = False
            try:
                self._clone(template.vmid, clone_id, name, self.target.template_pool)
                created = True
                params = self._cloudinit_params(image, address, public_key, PlanItem(image_id, "test", ""))
                params["tags"] = ci.tags_value(["template-test", ci.tag_safe(f"img-{image_id}")])
                # No ciuser: cloud-init's default user is the template's login,
                # which differs from the image's own user (Config.validate), so
                # the test can tell that the build user did not survive.
                self.api.call("POST", self.node, f"/nodes/{self.node}/qemu/{clone_id}/config", params)
                self._start(clone_id)
                host_key = self.read_host_key(clone_id)
                user = login
                self.provisioner.provision(address, user, host_key, private_key, {
                    "template_test_login_user": user,
                    "template_test_absent_users": [image["guest"]["default_user"]],
                    "template_test_services": (image.get("provision") or {}).get("services") or [],
                    "template_test_os_family": image.get("os_family"),
                    "template_test_dns_name": self.dns_check_name(image),
                }, [TEST_PLAYBOOK])
            except Exception as exc:
                if created:
                    self.diagnose(clone_id)
                # A failed template is never tested, promoted, or built on
                # again unless chosen by VMID; prune removes it.
                self._record_test(template, "failed", str(exc).splitlines()[0][:200] if str(exc) else "error")
                self.log(f"{image_id}: test failed; {template.name} ({template.vmid}) is now failed")
                raise
            finally:
                if created and keep:
                    self.keep(clone_id, "template-test", ci.tag_safe(f"img-{image_id}"))
                elif created:
                    self.destroy(clone_id)
        return self._record_test(template, "tested", "ok")

    def _record_test(self, template: TemplateVm, state: str, result: str) -> TemplateVm:
        tags = (template.tags - set(ci.LIFECYCLE)) | {state}
        config = self.api.get(f"/nodes/{self.node}/qemu/{template.vmid}/config") or {}
        stamp = dt.datetime.fromtimestamp(self.now(), dt.timezone.utc)
        description = (config.get("description") or "").rstrip() + f"\n- tested: {stamp:%Y-%m-%dT%H:%MZ} {result}"
        self.api.call("POST", self.node, f"/nodes/{self.node}/qemu/{template.vmid}/config",
                      {"tags": ci.tags_value(tags), "description": description})
        return TemplateVm(template.vmid, template.name, tags, self.node)

    # Refresh (Tier 2) --------------------------------------------------------

    def ordered_images(self, image_ids: list[str] | None = None) -> list[str]:
        """Target images with base images before the images derived from them."""
        ids = list(image_ids or self.target.images)
        return sorted(ids, key=lambda i: 1 if self.config.image(i).get("base") else 0)

    def refresh(self, image_ids: list[str] | None = None, force: bool = False,
                promote: bool = True) -> list[Outcome]:
        """Build what changed, test it, and promote what passes; one failure does not stop the rest.

        Bases go first, so a derived image is built from a base promoted in
        the same run. The replaced template stays as the rollback option.
        With promote=False a passing template stays `tested`. An image that
        another run is at work on is left alone.
        """
        outcomes = []
        for image_id in self.ordered_images(image_ids):
            other = self.other_run(image_id) if image_id in self.target.images else ""
            if other:
                outcomes.append(Outcome(image_id, "blocked", other))
                continue
            [item] = self.plan([image_id], force=force)
            if item.action == "blocked":
                outcomes.append(Outcome(image_id, "blocked", item.reason))
                continue
            untested = None
            if item.action == "build":
                try:
                    untested = [self.build(item)]  # its own, not another run's newer one
                except Exception as exc:  # recorded; the next image still runs
                    outcomes.append(Outcome(image_id, "build failed", str(exc).splitlines()[0] if str(exc) else "error"))
                    continue
            untested = untested or self.find(image_id, "candidate")
            if not untested:
                outcomes.append(Outcome(image_id, "up to date", item.reason))
                continue
            template = max(untested, key=lambda t: t.order)
            try:
                self.test(image_id, vmid=template.vmid)
            except Exception as exc:
                outcomes.append(Outcome(image_id, "test failed", f"{template.name} ({template.vmid}): "
                                        + (str(exc).splitlines()[0] if str(exc) else "error"), template.vmid))
                continue
            if not promote:
                outcomes.append(Outcome(image_id, "tested", f"{template.name} ({template.vmid}) is ready to promote",
                                        template.vmid))
                continue
            try:
                self.promote(image_id, vmid=template.vmid)
            except Exception as exc:  # for example a derived template whose base did not move
                outcomes.append(Outcome(image_id, "tested", f"{template.name} ({template.vmid}) not promoted: "
                                        + (str(exc).splitlines()[0] if str(exc) else "error"), template.vmid))
                continue
            outcomes.append(Outcome(image_id, "promoted", f"{template.name} ({template.vmid}) is current",
                                    template.vmid))
        return outcomes

    # Promote / rollback (Tier 3 outside the sandbox) ---------------------------

    def _set_lifecycle(self, template: TemplateVm, state: str) -> None:
        tags = (template.tags - set(ci.LIFECYCLE)) | {state}
        self.api.call("POST", self.node, f"/nodes/{self.node}/qemu/{template.vmid}/config",
                      {"tags": ci.tags_value(tags)})

    def base_of(self, template: TemplateVm) -> int | None:
        """VMID of the base a derived template was built from.

        The base-<VMID> tag; templates built before that tag existed record it
        in their provenance description ("- base: <name> (<VMID>)").
        """
        if template.base_vmid is not None:
            return template.base_vmid
        config = self.api.get(f"/nodes/{self.node}/qemu/{template.vmid}/config") or {}
        match = re.search(r"^- base: \S+ \((\d+)\)\s*$", config.get("description") or "", re.M)
        return int(match.group(1)) if match else None

    def promotion_plan(self, image_ids: list[str] | None = None) -> list[Promotion]:
        """For each image, the newest tested template if it is newer than current.

        A derived template moves only when the base it was built from is
        current or moves in the same batch.
        """
        plan: list[Promotion] = []
        moving: set[int] = set()
        for image_id in self.ordered_images(image_ids):
            current = self.current(image_id)
            tested = self.find(image_id, "tested")
            newest = max(tested, key=lambda t: t.order) if tested else None
            if not newest or (current and newest.order <= current.order):
                continue
            image = self.config.image(image_id)
            if image.get("base"):
                base_current = self.current(image["base"])
                base_vmid = self.base_of(newest)
                ok = base_vmid is not None and (
                    base_vmid in moving or (base_current and base_current.vmid == base_vmid))
                if not ok:
                    plan.append(Promotion(image_id, newest, current,
                                          f"blocked: built from base {base_vmid}, which is neither current "
                                          f"nor promoted in this batch"))
                    continue
            plan.append(Promotion(image_id, newest, current, ""))
            moving.add(newest.vmid)
        return plan

    def promote_all(self, image_ids: list[str] | None = None, dry_run: bool = False) -> list[Promotion]:
        plan = self.promotion_plan(image_ids)
        if not plan:
            self.log("nothing to promote")
        for promotion in plan:
            self.log(promotion.describe(dry_run))
            if not dry_run and not promotion.blocked:
                self._move_current(promotion.image_id, promotion.template, promotion.previous)
        return plan

    def _keep_one(self, image_id: str, current: list[TemplateVm], vmid: int) -> TemplateVm:
        """End a promotion that was killed halfway: one stays current, an older one becomes retired, a newer one failed."""
        [kept] = [t for t in current if t.vmid == vmid]
        others = [(t, "retired" if t.order < kept.order else "failed") for t in current if t is not kept]
        with held():
            for template, state in others:
                self._set_lifecycle(template, state)
        self.log(f"{image_id}: current is only {kept.name} ({kept.vmid}) now; "
                 + ", ".join(f"{t.name} ({t.vmid}) is {state}" for t, state in others))
        return kept

    def promote(self, image_id: str, vmid: int | None = None) -> TemplateVm:
        current = self.find(image_id, "current")
        if len(current) > 1 and vmid in {t.vmid for t in current}:
            return self._keep_one(image_id, current, vmid)
        tested = self.find(image_id, "tested")
        if vmid is not None:
            tested = [t for t in tested if t.vmid == vmid]
        if not tested:
            raise RuntimeError(f"{image_id}: no tested template to promote")
        chosen = max(tested, key=lambda t: t.order)
        image = self.config.image(image_id)
        if image.get("base"):
            base_current = self.current(image["base"])
            base_vmid = self.base_of(chosen)
            if base_vmid is not None and (not base_current or base_current.vmid != base_vmid):
                raise RuntimeError(f"{image_id}: {chosen.name} was built from base {base_vmid}, which is not "
                                   f"current; promote both together with a batch promote")
        return self._move_current(image_id, chosen, self.current(image_id))

    def _move_current(self, image_id: str, chosen: TemplateVm, previous: TemplateVm | None) -> TemplateVm:
        with held():  # an interruption between the two would leave two templates that are `current`
            self._set_lifecycle(chosen, "current")
            if previous and previous.vmid != chosen.vmid:
                self._set_lifecycle(previous, "retired")
        self.log(f"{image_id}: current is now {chosen.name} ({chosen.vmid})"
                 + (f"; retired {previous.name} ({previous.vmid})" if previous else ""))
        return chosen

    def rollback(self, image_id: str) -> TemplateVm:
        """Make the newest retired template current again; the current one becomes failed."""
        templates = self.templates(image_id)
        current = None if self._half_rolled_back(templates) else self.current(image_id)
        retired = [t for t in templates if t.lifecycle == "retired"]
        if not retired:
            raise RuntimeError(f"{image_id}: no retired template to roll back to")
        chosen = max(retired, key=lambda t: t.order)
        with held():
            # The bad one first. A run that is killed in between then leaves no current template, which isn't what a
            # killed promotion leaves, and this command ends it. No VM is made from the bad one meanwhile.
            if current:
                self._set_lifecycle(current, "failed")
            self._set_lifecycle(chosen, "current")
        self.log(f"{image_id}: rolled back to {chosen.name} ({chosen.vmid})"
                 + (f"; {current.name} ({current.vmid}) is now failed" if current else ""))
        return chosen

    # Prune (Tier 2) ------------------------------------------------------------

    def prune(self, image_id: str, dry_run: bool = False) -> list[TemplateVm]:
        """Remove what no consumer will select again.

        Retired templates beyond the target's retention, failed templates, and
        candidates or tested templates older than current. Templates are full
        clones, so no VM depends on them.
        """
        templates = self.templates(image_id)
        current = self.current(image_id)
        retired = sorted((t for t in templates if t.lifecycle == "retired"), key=lambda t: t.order, reverse=True)
        doomed = {t.vmid: (t, f"retired beyond retention {self.target.retention}")
                  for t in retired[self.target.retention:]}
        for template in templates:
            if template.lifecycle == "failed":
                doomed[template.vmid] = (template, "failed")
            elif (template.lifecycle in ("candidate", "tested") and current
                  and template.order < current.order):
                doomed[template.vmid] = (template, f"{template.lifecycle}, older than current {current.vmid}")
        if not doomed:
            self.log(f"{image_id}: nothing to prune (no failed or superseded templates; {len(retired)} retired, "
                     f"keeping {self.target.retention})")
        for template, reason in sorted(doomed.values(), key=lambda d: d[0].vmid):
            self.log(f"{'would remove' if dry_run else 'removing'} {template.name} ({template.vmid}): {reason}")
            if not dry_run:
                self.destroy(template.vmid)
        return [t for t, _ in doomed.values()]

    def not_kept(self) -> dict[str, list[TemplateVm]]:
        """Templates of images that this target doesn't keep any more: they stay, and are never refreshed."""
        kept = {ci.tag_safe(image_id) for image_id in self.target.images}
        found: dict[str, list[TemplateVm]] = {}
        for template in self.templates():
            if template.image and template.image not in kept:
                found.setdefault(template.image, []).append(template)
        return found

    def stale_vms(self) -> list[tuple[int, str]]:
        """Build and test VMs, and unfinished copies, left behind by interrupted runs, older than the target's stale age. Never anybody else's."""
        stale = []
        for vm in self._vms():
            vmid = int(vm["vmid"])
            if (vmid in self.target.vmid_block or vmid in self.target.test_vmid_block) and self.vm_kind(vm) in ("build", "test", "unfinished"):
                age = self._age(vm)
                if age is not None and age > self.target.stale_vm_hours * 3600:
                    stale.append((vmid, vm.get("name", "")))
        return stale

    def prune_stale(self, dry_run: bool = False) -> list[int]:
        stale = self.stale_vms()
        for vm in self._vms():
            vmid = int(vm["vmid"])
            if (vmid in self.target.vmid_block or vmid in self.target.test_vmid_block) and self.vm_kind(vm) == "kept":
                self.log(f"left alone: {vm.get('name', '')} ({vmid}), kept on purpose with --keep or --keep-failed")
        if not stale:
            self.log(f"no leftover build or test VMs older than {self.target.stale_vm_hours:g}h")
        for vmid, name in stale:
            self.log(f"{'would remove' if dry_run else 'removing'} leftover VM {name} ({vmid}): "
                     f"older than {self.target.stale_vm_hours}h")
            if not dry_run:
                self.destroy(vmid)
        return [vmid for vmid, _ in stale]

    def destroy(self, vmid: int) -> None:
        if vmid not in self.target.vmid_block and vmid not in self.target.test_vmid_block:
            raise RuntimeError(f"refusing to destroy VMID {vmid}: outside this target's template blocks")
        status = self.api.get(f"/nodes/{self.node}/qemu/{vmid}/status/current") or {}
        if status.get("status") == "running":
            self.api.call("POST", self.node, f"/nodes/{self.node}/qemu/{vmid}/status/stop")
        self.run_to_end("DELETE", f"/nodes/{self.node}/qemu/{vmid}",
                        {"purge": True, "destroy-unreferenced-disks": True})


def _created(meta: str | None) -> float | None:
    """When the VM itself was created, from its `meta` config, in seconds.

    Proxmox VE gives a clone a new `rtime` (milliseconds), but copies `ctime`
    (seconds) from the template, so `ctime` is only the fallback: a new clone of
    an old template would look old. As built_at() in sandbox_host.py.
    """
    values = dict(part.split("=", 1) for part in (meta or "").split(",") if "=" in part)
    for key, scale in (("rtime", 1000), ("ctime", 1)):
        if values.get(key, "").isdigit():
            return int(values[key]) / scale
    return None


def _already_built(templates: list[TemplateVm]) -> str:
    """Names the one in use, else the newest that didn't fail; a failed one only when there is no other."""
    shown = max(templates, key=lambda t: (t.lifecycle == "current", t.lifecycle != "failed", t.order))
    return f"template {shown.name} ({shown.vmid}, {shown.lifecycle}) already built"


def _catalog_disk_gib(image: dict) -> int | None:
    return (image.get("defaults") or {}).get("disk_gib")


def disk_size_gib(spec: str) -> float | None:
    """The size in a Proxmox disk entry, for example `local:vm-1-disk-0,size=16G`, in GiB."""
    for part in spec.split(","):
        if part.startswith("size="):
            value = part[5:]
            units = {"K": 1 / 1024 / 1024, "M": 1 / 1024, "G": 1, "T": 1024}
            if value and value[-1] in units:
                return float(value[:-1]) * units[value[-1]]
            return float(value) / 1024 ** 3
    return None
