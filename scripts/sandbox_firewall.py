"""The sandbox's test firewall: an OPNsense template and guests from it (Tier 2).

docs/technical-specification.md#sandbox-firewall. `build` makes the template
from the pre-installed image, `test` starts a guest from it, asks its API and
removes it. The firewall's LAN is on an isolated bridge of the sandbox host
(agent-sandbox.yaml inner.lan_bridge), its WAN on the NAT bridge; only a client
guest on that LAN reaches it.

The unit tests use fakes, so a change here needs a run in the agent sandbox too.
"""

from __future__ import annotations

import base64
import contextlib
import datetime as dt
import json
import os
import signal
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol

import yaml

import cloud_images as ci
from sandbox_vms import Guest, SandboxError, SandboxService, expiry_tag

ROOT = Path(__file__).resolve().parents[1]
IMAGE_FILE = ROOT / "metadata/virtual-machines/images/opnsense-image.yaml"
SEED_SCRIPT = "scripts/opnsense_seed.py"
CREDENTIALS = Path(".sandbox/opnsense/credentials.json")
# The number of the build guest, written before it is created: a build that was killed
# before the guest got its tags leaves one that `sandbox list` and `gc` do not know.
BUILD_RECORD = Path(".sandbox/opnsense/build.json")
# How long the cleanup waits for Proxmox to finish a task that locks a guest.
LOCK_WAIT = 600
TEMPLATE_TAG = "firewall-template"
# Image digit 4 of the sandbox's template VMIDs (9NIG), which no cloud image uses.
TEMPLATE_SLOT = 4
TEMPLATE_NAME = "tmpl-opnsense"
CLIENT = "fw-client"
BUILD_GUEST = "fw-build"
TEST_GUEST = "fw-test"
# The firewall guests of a run expire soon: `gc` removes one that a killed run left behind.
RUN_HOURS = 2
REMOTE_CREDENTIALS = "opnsense.json"
IMAGE_CACHE = "/var/cache/grumpylab"

# Run as root on the sandbox host: URL, SHA-256, target volume file, cache file, the
# signature's URL and the project's public key in base64. The cached download is
# compared with the pinned digest at every use, unpacked again, and the unpacked
# image with the project's signature.
FETCH_IMAGE = r"""
set -euo pipefail
url=$1 sha=$2 target=$3 cache=$4 signature_url=$5 key=$6
mkdir -p "$(dirname "$target")" "$(dirname "$cache")"
work=$(mktemp -d "$(dirname "$target")/.opnsense.XXXXXX")
trap 'rm -rf "$work"' EXIT
fetch() { curl --fail --silent --show-error --location --proto '=https' --output "$2" "$1"; }
if ! { [ -s "$cache" ] && echo "$sha  $cache" | sha256sum --check --status; }; then
    fetch "$url" "$work/image.bz2"
    echo "$sha  $work/image.bz2" | sha256sum --check --quiet
    mv "$work/image.bz2" "$cache"
fi
bunzip2 --stdout "$cache" >"$work/image.raw"
fetch "$signature_url" "$work/image.sig"
openssl base64 -d -in "$work/image.sig" -out "$work/image.sig.bin"
printf '%s' "$key" | base64 -d >"$work/key.pub"
openssl dgst -sha256 -verify "$work/key.pub" -signature "$work/image.sig.bin" "$work/image.raw"
mv "$work/image.raw" "$target"
echo "image ready: $target"
"""


class Driver(Protocol):
    """What the firewall needs from the sandbox tools (scripts/sandbox)."""

    def up(self, name: str, extra: dict) -> Guest: ...

    def down(self, name: str) -> None: ...

    def script(self, guest: str, script: str, arguments: str, timeout: float) -> int: ...

    def push(self, guest: str, source: str, remote: str) -> int: ...

    def pull(self, guest: str, remote: str) -> Path: ...

    def host(self, script: str, arguments: list[str]) -> int: ...


def load_image(path: Path = IMAGE_FILE) -> dict:
    return yaml.safe_load(path.read_text())


@contextlib.contextmanager
def _signals(handler, *numbers):
    previous = {number: signal.signal(number, handler) for number in numbers}
    try:
        yield
    finally:
        for number, old in previous.items():
            signal.signal(number, old)


def interruptible():
    """A request to end the process runs the cleanup, as Ctrl-C does."""
    def stop(number, _frame):
        raise SystemExit(128 + number)

    return _signals(stop, signal.SIGTERM, signal.SIGHUP)


def uninterrupted():
    """A second Ctrl-C does not cut the cleanup short."""
    return _signals(signal.SIG_IGN, signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


@dataclass
class Firewall:
    service: SandboxService
    driver: Driver
    root: Path
    image: dict
    log: Callable[[str], None] = print
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic

    @property
    def inner(self) -> dict:
        return self.service.inner

    @property
    def node(self) -> str:
        return self.service.node

    @property
    def lan_bridge(self) -> str:
        bridge = self.inner.get("lan_bridge")
        if not bridge or bridge == self.inner["nat"]["bridge"]:
            raise SandboxError("agent-sandbox.yaml: inner.lan_bridge must name a bridge other than the NAT bridge")
        return bridge

    @property
    def url(self) -> str:
        return f"https://{self.image['factory']['address']}"

    def _api(self, method: str, path: str, data: dict | None = None, **options) -> None:
        self.service.api.call(method, self.node, f"/nodes/{self.node}/qemu{path}", data, **options)

    def _vms(self) -> dict[int, dict]:
        return {int(vm["vmid"]): vm for vm in self.service.api.get(f"/nodes/{self.node}/qemu") or []}

    def _slot(self) -> list[int]:
        return ci.image_vmids(self.service.target.vmid_block, TEMPLATE_SLOT)

    def templates(self) -> list[int]:
        """The firewall templates, the newest last."""
        found = []
        for vmid, vm in self._vms().items():
            tags = ci.parse_tags(vm.get("tags"))
            if vmid in self._slot() and vm.get("template") and TEMPLATE_TAG in tags:
                found.append((ci.tag_value(tags, "built") or "", vmid))
        return [vmid for _, vmid in sorted(found)]

    def check_bridge(self) -> None:
        bridge = self.lan_bridge
        interfaces = self.service.api.get(f"/nodes/{self.node}/network") or []
        if not any(i.get("iface") == bridge and i.get("type") == "bridge" for i in interfaces):
            raise SandboxError(f"the sandbox host has no bridge {bridge}: the operator converges the host "
                               "(make sandbox-host-converge)")

    def _client(self) -> Guest:
        """A guest with a second NIC on the firewall's LAN."""
        address = f"{self.image['client_address']}/{self.image['factory']['prefix']}"
        return self.driver.up(CLIENT, {"net1": f"virtio,bridge={self.lan_bridge}", "ipconfig1": f"ip={address}"})

    def _nics(self, wan_up: bool = True) -> dict:
        """The first NIC is the image's LAN, the second its WAN."""
        down = "" if wan_up else ",link_down=1"
        return {"net0": f"virtio,bridge={self.lan_bridge}",
                "net1": f"virtio,bridge={self.inner['nat']['bridge']}{down}"}

    def _tags(self, owner: str) -> str:
        expires = self.service.now() + dt.timedelta(hours=RUN_HOURS)
        return ci.tags_value(["sandbox", "img-opnsense", expiry_tag(expires), f"owner-{owner}"])

    def fetch_image(self) -> str:
        """Have the sandbox host download, verify and unpack the image; return its volume."""
        storage = self.inner["storage"]
        if storage != "local":
            raise SandboxError("the firewall image needs the sandbox's storage `local`")
        sha = self.image["sha256"]
        name = f"opnsense-{sha[:16]}.raw"
        key = (ROOT / self.image["public_key"]).read_bytes()
        arguments = [self.image["url"], sha, f"/var/lib/vz/import/{name}", f"{IMAGE_CACHE}/opnsense-{sha[:16]}.bz2",
                     self.image["signature_url"], base64.b64encode(key).decode()]
        if self.driver.host(FETCH_IMAGE, arguments):
            raise SandboxError("the sandbox host could not fetch and verify the image")
        return f"{storage}:import/{name}"

    def _destroy_template(self, vmid: int) -> None:
        self._api("DELETE", f"/{vmid}", {"purge": True, "destroy-unreferenced-disks": True})

    def _left(self, name: str, before: set[int], owner: str | None = None) -> list[int]:
        """Sandbox guests of that name; with `owner`, those this run made, also half-made ones."""
        found = []
        for vmid, vm in self._vms().items():
            if vmid not in self.service.vmids or vmid in before or vm.get("name") != f"sbx-{name}":
                continue
            if owner and ci.tag_value(ci.parse_tags(vm.get("tags")), "owner") not in (None, owner):
                continue  # another session's
            found.append(vmid)
        return found

    def _recorded(self) -> int | None:
        path = self.root / BUILD_RECORD
        return json.loads(path.read_text())["vmid"] if path.is_file() else None

    def _record(self, vmid: int) -> None:
        path = self.root / BUILD_RECORD
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"vmid": vmid}))

    def _settle(self, vmid: int) -> None:
        """Wait while a task still running on the host locks the guest (an import goes on after Ctrl-C)."""
        deadline = self.clock() + LOCK_WAIT
        while self._vms().get(vmid, {}).get("lock") and self.clock() < deadline:
            self.sleep(10)

    def _remove_guest(self, vmid: int) -> None:
        vm = self._vms()[vmid]
        if "sandbox" in ci.parse_tags(vm.get("tags")):
            self.service.destroy(vmid, force=True)
            return
        # Not tagged yet, so never started, and unknown to the sandbox's own destroy.
        if vm.get("status") == "running":
            raise SandboxError(f"VM {vmid} runs without the sandbox's tags; leaving it alone")
        self._api("DELETE", f"/{vmid}", {"purge": True, "destroy-unreferenced-disks": True})
        self.log(f"removed the untagged VM {vmid}")

    def _remove_unfinished(self) -> None:
        """Remove what a killed build of this checkout left: its number, its name, stopped, no tags."""
        vmid = self._recorded()
        if vmid is None or vmid not in self.service.vmids:
            return
        self._settle(vmid)
        vm = self._vms().get(vmid)
        if vm and vm.get("name") == f"sbx-{BUILD_GUEST}" and vm.get("status") == "stopped" and not vm.get("tags"):
            self._remove_guest(vmid)

    def _clean_up(self, name: str, before: set[int], owner: str, half_template: int | None = None) -> None:
        """Remove what a run made: each step is tried, whatever happened before."""
        def guests() -> None:
            made = self._recorded() if name == BUILD_GUEST else None
            if made is not None and made not in before:
                self._settle(made)  # it has no name until its disk is there
            for vmid in self._left(name, before, owner):
                self._settle(vmid)
                self._remove_guest(vmid)

        def template() -> None:
            if half_template is not None and half_template in self._vms():
                self._destroy_template(half_template)

        for step in (guests, template, lambda: self.driver.down(CLIENT)):
            try:
                step()
            except RuntimeError as exc:  # SandboxError and ApiError are both RuntimeErrors
                self.log(f"warning: cleanup: {exc}")

    def _refuse_leftover(self, name: str) -> None:
        for vmid in self._left(name, set()):
            tagged = "sandbox" in ci.parse_tags(self._vms()[vmid].get("tags"))
            how = (f"`sandbox destroy {vmid}` if it is yours" if tagged else
                   f"it has no tags: if no build is running, `qm destroy {vmid} --purge` on the sandbox host")
            raise SandboxError(f"sbx-{name} ({vmid}) exists: an earlier run left it, or one is running; {how}")

    def build(self, owner: str, replace: bool = False) -> int:
        """Seed a guest, then copy it into a template slot; an old template stays until that worked."""
        self.check_bridge()
        old = self.templates()
        if old and not replace:
            raise SandboxError(f"there is a firewall template ({old[-1]}); pass --replace to build a new one")
        self._remove_unfinished()
        self._refuse_leftover(BUILD_GUEST)
        free = [vmid for vmid in self._slot() if vmid not in self._vms()]
        if not free:
            raise SandboxError("no free VMID for the firewall template")
        template = free[0]
        volume = self.fetch_image()
        before = set(self._vms())
        with interruptible():
            done, copies = False, []  # copies: the template VMID once the copy into it was made
            try:
                client = self._client()
                self._seed_and_copy(client.name, volume, template, owner, copies)
                done = True
            finally:
                with uninterrupted():
                    self._clean_up(BUILD_GUEST, before, owner, None if done or not copies else template)
        # The new template is there: the old ones, and what an interrupted copy left, can go.
        for vmid, vm in self._vms().items():
            if vmid != template and vmid in self._slot() and (
                    vm.get("name") == TEMPLATE_NAME or TEMPLATE_TAG in ci.parse_tags(vm.get("tags"))):
                self._destroy_template(vmid)
        self.log(f"built the firewall template ({template})")
        return template

    def _seed_and_copy(self, client: str, volume: str, template: int, owner: str, copies: list[int]) -> None:
        image, storage = self.image, self.inner["storage"]
        self.service._check_quota(self.service.guests(), image["memory_mib"], image["disk_gib"])
        vmid = ci.allocate_vmid(self.service.vmids, set(self._vms()))
        self._record(vmid)
        self._api("POST", "", {
            "vmid": vmid, "name": f"sbx-{BUILD_GUEST}", "pool": self.inner["pool"], "ostype": "other",
            "cores": image["cores"], "memory": image["memory_mib"], "balloon": 0,
            "cpu": "x86-64-v2-AES", "scsihw": "virtio-scsi-single",
            "scsi0": f"{storage}:0,import-from={volume}", "boot": "order=scsi0",
            # The WAN stays unplugged while the factory login works.
            "serial0": "socket", **self._nics(wan_up=False),
        }, timeout=1800)
        # Tags only after the VM is in its pool; it is not started without them.
        self._api("POST", f"/{vmid}/config", {"tags": self._tags(owner)})
        self._api("PUT", f"/{vmid}/resize", {"disk": "scsi0", "size": f"{image['disk_gib']}G"})
        self._api("POST", f"/{vmid}/status/start")
        factory = image["factory"]
        arguments = f"seed {self.url} {factory['user']} {factory['password']} {REMOTE_CREDENTIALS}"
        if self.driver.script(client, SEED_SCRIPT, arguments, 2400):
            raise SandboxError("seeding the firewall failed (above)")
        pulled = self.driver.pull(client, REMOTE_CREDENTIALS)
        os.chmod(pulled, 0o600)
        self._api("POST", f"/{vmid}/status/shutdown", {"timeout": 300}, timeout=600)
        self._api("POST", f"/{vmid}/config", self._nics())
        self._api("POST", f"/{vmid}/clone", {"newid": template, "name": TEMPLATE_NAME, "full": True,
                                             "pool": self.service.target.template_pool, "storage": storage},
                  timeout=1800)
        copies.append(template)
        built = f"built-{self.service.now():%Y%m%d%H%M}"
        self._api("POST", f"/{template}/config", {
            "tags": ci.tags_value([TEMPLATE_TAG, ci.tag_safe(f"ver-{image['version']}"), built])})
        self._api("POST", f"/{template}/template")
        target = self.root / CREDENTIALS
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(pulled, target)

    def _check_credentials(self) -> None:
        path = self.root / CREDENTIALS
        if not path.is_file():
            raise SandboxError(f"{CREDENTIALS} is missing in this checkout: build the template again with --replace")
        expires = json.loads(path.read_text()).get("expires")
        if expires and expires <= self.service.now().timestamp():
            raise SandboxError("the template's test certificates have expired: build it again with --replace")

    def test(self, owner: str) -> None:
        """A guest from the template starts, answers on its API, and is removed."""
        self.check_bridge()
        templates = self.templates()
        if not templates:
            raise SandboxError("there is no firewall template: run `sandbox firewall build`")
        self._check_credentials()
        self._refuse_leftover(TEST_GUEST)
        source, before = templates[-1], set(self._vms())
        with interruptible():
            try:
                client = self._client()
                self.service._check_quota(self.service.guests(), self.image["memory_mib"], self.image["disk_gib"])
                vmid = self.service._clone(source, f"sbx-{TEST_GUEST}",
                                           self.service.now() + dt.timedelta(hours=RUN_HOURS))
                self._api("POST", f"/{vmid}/config", {"tags": self._tags(owner), **self._nics()})
                self._api("POST", f"/{vmid}/status/start")
                if self.driver.push(client.name, str(CREDENTIALS), REMOTE_CREDENTIALS):
                    raise SandboxError("could not copy the credentials to the client guest")
                if self.driver.script(client.name, SEED_SCRIPT, f"check {self.url} {REMOTE_CREDENTIALS}", 1200):
                    raise SandboxError("the firewall's API did not answer (above)")
                self.log(f"the guest from template {source} answers on its API")
            finally:
                with uninterrupted():
                    self._clean_up(TEST_GUEST, before, owner)
