"""The sandbox's test firewall: an OPNsense template and guests from it (Tier 2).

docs/technical-specification.md#sandbox-firewall. `build` makes the template
from the pre-installed image, `test` starts a guest from it, asks its API and
removes it. The firewall's LAN is on an isolated bridge of the sandbox host
(agent-sandbox.yaml inner.lan_bridge), its WAN on the NAT bridge; only a client
guest on that LAN reaches it.

The unit tests use fakes, so a change here needs a run in the agent sandbox too.
"""

from __future__ import annotations

import datetime as dt
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol
from urllib import parse

import yaml

import cloud_images as ci
from sandbox_vms import Guest, SandboxError, SandboxService, expiry_tag

ROOT = Path(__file__).resolve().parents[1]
IMAGE_FILE = ROOT / "metadata/virtual-machines/images/opnsense-image.yaml"
SEED_SCRIPT = "scripts/opnsense_seed.py"
CREDENTIALS = Path(".sandbox/opnsense/credentials.json")
TEMPLATE_TAG = "firewall-template"
# Image digit 4 of the sandbox's template VMIDs (9NIG), which no cloud image uses.
TEMPLATE_SLOT = 4
CLIENT = "fw-client"
TEST_GUEST = "fw-test"
BUILD_NAME = "tmpl-opnsense-build"
REMOTE_CREDENTIALS = "opnsense.json"

# Run as root on the sandbox host: URL, SHA-256 and target file as arguments.
FETCH_IMAGE = r"""
set -euo pipefail
url=$1 sha=$2 target=$3
[ -s "$target" ] && { echo "image cached: $target"; exit 0; }
mkdir -p "$(dirname "$target")"
work=$(mktemp -d "$(dirname "$target")/.opnsense.XXXXXX")
trap 'rm -rf "$work"' EXIT
curl --fail --silent --show-error --location --proto '=https' --output "$work/image.bz2" "$url"
echo "$sha  $work/image.bz2" | sha256sum --check --quiet
bunzip2 "$work/image.bz2"
mv "$work/image" "$target"
echo "image unpacked: $target"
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


@dataclass
class Firewall:
    service: SandboxService
    driver: Driver
    root: Path
    image: dict
    log: Callable[[str], None] = print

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
    def template_vmid(self) -> int:
        return ci.image_vmids(self.service.target.vmid_block, TEMPLATE_SLOT)[0]

    @property
    def url(self) -> str:
        return f"https://{self.image['factory']['address']}"

    def _vm(self, vmid: int) -> dict | None:
        for vm in self.service.api.get(f"/nodes/{self.node}/qemu") or []:
            if int(vm["vmid"]) == vmid:
                return vm
        return None

    def template(self) -> int | None:
        vm = self._vm(self.template_vmid)
        if vm and vm.get("template") and TEMPLATE_TAG in ci.parse_tags(vm.get("tags")):
            return self.template_vmid
        return None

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

    def _nics(self) -> dict:
        """The first NIC is the image's LAN, the second its WAN."""
        return {"net0": f"virtio,bridge={self.lan_bridge}",
                "net1": f"virtio,bridge={self.inner['nat']['bridge']}"}

    def fetch_image(self) -> str:
        """Have the sandbox host download, verify and unpack the image; return its volume."""
        storage = self.inner["storage"]
        if storage != "local":
            raise SandboxError("the firewall image needs the sandbox's storage `local`")
        name = f"opnsense-{self.image['sha256'][:16]}.raw"
        if self.driver.host(FETCH_IMAGE, [self.image["url"], self.image["sha256"], f"/var/lib/vz/import/{name}"]):
            raise SandboxError("the sandbox host could not fetch and verify the image")
        return f"{storage}:import/{name}"

    def _destroy_vm(self, vmid: int) -> None:
        status = self.service.api.get(f"/nodes/{self.node}/qemu/{vmid}/status/current") or {}
        if status.get("status") == "running":
            self.service.api.call("POST", self.node, f"/nodes/{self.node}/qemu/{vmid}/status/stop")
        self.service.api.call("DELETE", self.node, f"/nodes/{self.node}/qemu/{vmid}",
                              {"purge": True, "destroy-unreferenced-disks": True})

    def _create_build_vm(self, vmid: int, volume: str) -> None:
        storage, api = self.inner["storage"], self.service.api
        api.call("POST", self.node, f"/nodes/{self.node}/qemu", {
            "vmid": vmid, "name": BUILD_NAME, "pool": self.service.target.template_pool, "ostype": "other",
            "cores": self.image["cores"], "memory": self.image["memory_mib"], "balloon": 0,
            "cpu": "x86-64-v2-AES", "scsihw": "virtio-scsi-single",
            "scsi0": f"{storage}:0,import-from={volume}", "boot": "order=scsi0",
            "serial0": "socket", **self._nics(),
        }, timeout=1800)
        api.call("PUT", self.node, f"/nodes/{self.node}/qemu/{vmid}/resize",
                 {"disk": "scsi0", "size": f"{self.image['disk_gib']}G"})

    def build(self, replace: bool = False) -> int:
        self.check_bridge()
        vmid = self.template_vmid
        existing = self._vm(vmid)
        if existing:
            tags = ci.parse_tags(existing.get("tags"))
            if existing.get("name") != BUILD_NAME and TEMPLATE_TAG not in tags:
                raise SandboxError(f"VMID {vmid} holds something else ({existing.get('name')}); leaving it alone")
            if not replace:
                raise SandboxError(f"VMID {vmid} exists ({existing.get('name')}); pass --replace to build it again")
        volume = self.fetch_image()
        if existing:
            self._destroy_vm(vmid)
        client = self._client()
        created = False
        try:
            self._create_build_vm(vmid, volume)
            created = True
            api = self.service.api
            api.call("POST", self.node, f"/nodes/{self.node}/qemu/{vmid}/status/start")
            factory = self.image["factory"]
            arguments = f"seed {self.url} {factory['user']} {factory['password']} {REMOTE_CREDENTIALS}"
            if self.driver.script(client.name, SEED_SCRIPT, arguments, 2400):
                raise SandboxError("seeding the firewall failed (above)")
            self._keep_credentials(self.driver.pull(client.name, REMOTE_CREDENTIALS))
            api.call("POST", self.node, f"/nodes/{self.node}/qemu/{vmid}/status/shutdown", {"timeout": 300},
                     timeout=600)
            api.call("POST", self.node, f"/nodes/{self.node}/qemu/{vmid}/config", {
                "tags": ci.tags_value([TEMPLATE_TAG, ci.tag_safe(f"ver-{self.image['version']}")])})
            api.call("POST", self.node, f"/nodes/{self.node}/qemu/{vmid}/template")
        except Exception:
            if created:
                self._destroy_vm(vmid)
            raise
        finally:
            self.driver.down(CLIENT)
        self.log(f"built the firewall template ({vmid})")
        return vmid

    def _keep_credentials(self, pulled: Path) -> None:
        """Keep the throwaway credentials, readable by this user only."""
        target = self.root / CREDENTIALS
        target.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(pulled, 0o600)
        os.replace(pulled, target)

    def test(self, owner: str) -> None:
        """A guest from the template starts, answers on its API, and is removed."""
        self.check_bridge()
        source = self.template()
        if source is None:
            raise SandboxError("there is no firewall template: run `sandbox firewall build`")
        if not (self.root / CREDENTIALS).is_file():
            raise SandboxError(f"{CREDENTIALS} is missing in this checkout: build the template again with --replace")
        client = self._client()
        vmid = None
        try:
            self.service._check_quota(self.service.guests(), self.image["memory_mib"], self.image["disk_gib"])
            expires = self.service.now() + dt.timedelta(hours=self.inner["ttl"]["default_hours"])
            vmid = self.service._clone(source, f"sbx-{TEST_GUEST}", expires)
            api = self.service.api
            api.call("POST", self.node, f"/nodes/{self.node}/qemu/{vmid}/config", {
                "tags": ci.tags_value(["sandbox", "img-opnsense", expiry_tag(expires), f"owner-{owner}"]),
                **self._nics(),
            })
            api.call("POST", self.node, f"/nodes/{self.node}/qemu/{vmid}/status/start")
            if self.driver.push(client.name, str(CREDENTIALS), REMOTE_CREDENTIALS):
                raise SandboxError("could not copy the credentials to the client guest")
            if self.driver.script(client.name, SEED_SCRIPT,
                                  f"check {parse.quote(self.url, safe=':/')} {REMOTE_CREDENTIALS}", 1200):
                raise SandboxError("the firewall's API did not answer (above)")
            self.log(f"the guest from template {source} answers on its API")
        finally:
            if vmid is not None:
                self.service.destroy(vmid, force=True)
            self.driver.down(CLIENT)
