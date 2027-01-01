"""The sandbox's test firewall: an OPNsense template and guests from it (Tier 2).

docs/specifications/technical-specification.md#sandbox-firewall. `build` makes the template
from the pre-installed image, `test` starts a guest from it, asks its API and
removes it. The firewall's LAN is on an isolated bridge of the sandbox host
(agent-sandbox.yaml inner.test_bridge), its WAN on the NAT bridge; only a client
guest on that LAN reaches it.

The unit tests use fakes, so a change here needs a run in the agent sandbox too.
"""

from __future__ import annotations

import base64
import contextlib
import datetime as dt
import json
import os
import secrets
import signal
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

import yaml

import cloud_images as ci
from sandbox_vms import (FIREWALL_GUESTS, Guest, SandboxError, SandboxService, expiry_tag, parse_expiry,
                         refuse_while_guests_are_there, test_bridge)

ROOT = Path(__file__).resolve().parents[1]
IMAGE_FILE = ROOT / "metadata/virtual-machines/images/opnsense-image.yaml"
SEED_SCRIPT = "scripts/opnsense_seed.py"
CREDENTIALS = Path(".sandbox/opnsense/credentials.json")
# The number and name of a run's firewall guest, written before it is created. The name
# ends in a mark of that run: only the guest with both is this run's. A record that a
# killed run left says which guest the next one may remove.
RECORDS = Path(".sandbox/opnsense")
# How long the cleanup waits for Proxmox to finish a task that locks a guest.
LOCK_WAIT = 600
TEMPLATE_TAG = "firewall-template"
# Image digit 4 of the sandbox's template VMIDs (9NIG). reserved_slots in cloud-images.yaml keeps it free of images.
TEMPLATE_SLOT = 4
TEMPLATE_NAME = "tmpl-opnsense"
CLIENT, BUILD_GUEST, TEST_GUEST = FIREWALL_GUESTS
# The firewall guests of a run expire soon: `gc` removes one that a killed run left behind.
RUN_HOURS = 3
# The records of a run's firewall guests; `second` is the other one of a pair.
RECORDED = ("build", "test", "second")
# A run ends this long before its client, the lock, expires: time for its cleanup, which
# may wait LOCK_WAIT for a task and then removes the guests, and some to spare.
CLEANUP_MARGIN = dt.timedelta(minutes=30)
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


@dataclass
class Run:
    """The run that holds the lock."""
    client: Guest
    end: dt.datetime
    guests: list[tuple[int, str]] = field(default_factory=list)  # the number and name of its firewall guests


class Driver(Protocol):
    """What the firewall needs from the sandbox tools (scripts/sandbox)."""

    def create(self, name: str, extra: dict, claim: Callable[[int], None], ttl_hours: int) -> Guest: ...

    def wait(self, guest: Guest, timeout: float) -> None: ...

    def removed(self) -> None: ...

    def script(self, guest: str, script: str, arguments: str, timeout: float) -> int: ...

    def push(self, guest: str, source: str, remote: str, timeout: float) -> int: ...

    def pull(self, guest: str, remote: str, timeout: float) -> Path: ...

    def host(self, script: str, arguments: list[str], timeout: float) -> int: ...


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
    def test_bridge(self) -> str:
        return test_bridge(self.inner)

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
        bridge = self.test_bridge
        interfaces = self.service.api.get(f"/nodes/{self.node}/network") or []
        if not any(i.get("iface") == bridge and i.get("type") == "bridge" for i in interfaces):
            raise SandboxError(f"the sandbox host has no bridge {bridge}: the operator converges the host "
                               "(make sandbox-host-converge)")

    def _client(self, claim: Callable[[int], None]) -> Guest:
        """A guest with a second NIC on the firewall's LAN."""
        address = f"{self.image['client_address']}/{self.image['factory']['prefix']}"
        nic = {"net1": f"virtio,bridge={self.test_bridge}", "ipconfig1": f"ip={address}"}
        return self.driver.create(CLIENT, nic, claim, RUN_HOURS)

    def _refuse_client(self, own: int | None = None) -> None:
        """One firewall run at a time: the client's fixed name is the lock on the one LAN."""
        for vmid, vm in self._vms().items():
            if vmid == own or vmid not in self.service.vmids or vm.get("name") != f"sbx-{CLIENT}":
                continue
            tags = ci.parse_tags(vm.get("tags"))
            how = (f"it belongs to {ci.tag_value(tags, 'owner') or 'an unknown session'}; if that run is over, "
                   f"`sandbox down {CLIENT}` there removes it, and once it has expired `sandbox gc` "
                   f"or the next run does" if "sandbox" in tags else
                   f"it has no tags: if no run is going, `qm destroy {vmid} --purge` on the sandbox host")
            raise SandboxError(f"a firewall run is going, or one was killed: sbx-{CLIENT} ({vmid}); {how}")

    def _refuse_guests(self) -> None:
        refuse_while_guests_are_there(self.service.api, self.node, self.service.vmids, self.test_bridge)

    def _step(self, run: Run, cap: float = 300) -> int:
        """Before each step that changes something: the run is still the one on the LAN.

        Its time is not over, and its client and its firewall guest are still its
        own. Returns the step's timeout, no longer than the time that is left.
        """
        left = int((run.end - self.service.now()).total_seconds())
        if left <= 0:
            raise SandboxError("the run's time is over (it took too long, or the computer slept): run it again")
        vms = self._vms()
        client = vms.get(run.client.vmid) or {}
        # Every run's client has the same name, so the tags tell them apart.
        if client.get("name") != run.client.name or ci.parse_tags(client.get("tags")) != run.client.tags:
            raise SandboxError(f"VM {run.client.vmid} is no longer this run's client, so the lock is lost")
        for vmid, name in run.guests:
            if vms.get(vmid, {}).get("name") != name:
                raise SandboxError(f"VM {vmid} is no longer {name}; leaving it alone")
        return min(int(cap), left)

    @contextlib.contextmanager
    def _alone(self, owner: str):
        """Hold the lock, clear what an earlier run of this checkout left, and yield the run."""
        self.service.reap_expired()  # an expired client is no lock
        self._refuse_client()
        self._refuse_guests()
        claimed: list[int] = []
        client = None
        try:
            try:
                client = self._client(claimed.append)
            except Exception:
                claimed.clear()  # a create that fails removes its own guest; the number may be another's
                raise
            self._refuse_client(own=client.vmid)  # again, now that ours can be seen
            self._refuse_guests()
            unclear = [kind for kind in RECORDED if not self._remove_recorded(kind, owner)]
            for kind in ("build", "test"):
                self._refuse_leftover(kind)
            if unclear:
                vmid, name = self._recorded(unclear[0])
                raise SandboxError(f"VM {vmid} may still be {name} of an earlier run: try again later, "
                                   f"or remove it on the sandbox host (`qm destroy {vmid} --purge`)")
            expires = parse_expiry(client.tags)
            if not expires:
                raise SandboxError(f"{client.name} has no expiry, so the run would have no end")
            run = Run(client, expires - CLEANUP_MARGIN)
            self.driver.wait(client, self._step(run, 600))
            yield run
        finally:
            if claimed:
                with uninterrupted():
                    try:
                        self._remove(claimed[-1], f"sbx-{CLIENT}", owner, own_run=True,
                                     expect=client)
                        self.driver.removed()
                    except Exception as exc:
                        self.log(f"warning: cleanup: {type(exc).__name__}: {exc}; sbx-{CLIENT} ({claimed[-1]}) "
                                 f"may be left: `sandbox down {CLIENT}`")

    def _nics(self, wan_up: bool = True) -> dict:
        """The first NIC is the image's LAN, the second its WAN."""
        down = "" if wan_up else ",link_down=1"
        return {"net0": f"virtio,bridge={self.test_bridge}",
                "net1": f"virtio,bridge={self.inner['nat']['bridge']}{down}"}

    def _tags(self, owner: str) -> str:
        expires = self.service.now() + dt.timedelta(hours=RUN_HOURS)
        return ci.tags_value(["sandbox", "img-opnsense", expiry_tag(expires), f"owner-{owner}"])

    def fetch_image(self, timeout: float = 1800) -> str:
        """Have the sandbox host download, verify and unpack the image; return its volume."""
        storage = self.inner["storage"]
        if storage != "local":
            raise SandboxError("the firewall image needs the sandbox's storage `local`")
        sha = self.image["sha256"]
        name = f"opnsense-{sha[:16]}.raw"
        key = (ROOT / self.image["public_key"]).read_bytes()
        arguments = [self.image["url"], sha, f"/var/lib/vz/import/{name}", f"{IMAGE_CACHE}/opnsense-{sha[:16]}.bz2",
                     self.image["signature_url"], base64.b64encode(key).decode()]
        if self.driver.host(FETCH_IMAGE, arguments, timeout):
            raise SandboxError("the sandbox host could not fetch and verify the image")
        return f"{storage}:import/{name}"

    def _destroy_template(self, vmid: int, **options) -> None:
        self._api("DELETE", f"/{vmid}", {"purge": True, "destroy-unreferenced-disks": True}, **options)

    def _record(self, kind: str, vmid: int, name: str) -> None:
        path = self.root / RECORDS / f"{kind}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"vmid": vmid, "name": name}))
        os.replace(temporary, path)

    def _recorded(self, kind: str) -> tuple[int, str] | None:
        """The guest on record; a missing or unreadable record names none."""
        try:
            record = json.loads((self.root / RECORDS / f"{kind}.json").read_text())
            return int(record["vmid"]), str(record["name"])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _settle(self, vmid: int) -> None:
        """Wait while a task still running on the host locks the guest (an import goes on after Ctrl-C)."""
        deadline = self.clock() + LOCK_WAIT
        if self._vms().get(vmid, {}).get("lock"):
            self.log(f"waiting up to {LOCK_WAIT}s for the task that locks VM {vmid}")
        while self._vms().get(vmid, {}).get("lock") and self.clock() < deadline:
            self.sleep(10)

    def _remove(self, vmid: int, name: str, owner: str, own_run: bool, expect: Guest | None = None) -> bool:
        """Remove that guest, only if number and name match and nobody else owns it.

        A tagged guest only as `own_run`: an earlier record's may be a parallel run's,
        and `sandbox destroy` and `gc` know it. False: it may still be there.
        """
        self._settle(vmid)
        vm = self._vms().get(vmid)  # listed again, just before removing
        if vm is None:
            return True
        if vm.get("name") in (None, "", f"VM {vmid}"):  # how Proxmox lists a VM without a name
            self.log(f"left VM {vmid} alone: it has no name yet, so it may not be {name}")
            return False
        if vm["name"] != name:
            return True
        tags = ci.parse_tags(vm.get("tags"))
        whose = ci.tag_value(tags, "owner")
        if expect and "sandbox" in tags and tags != expect.tags:
            self.log(f"left VM {vmid} ({name}) alone: its tags are not this run's")
            return True
        if whose not in (None, owner):
            self.log(f"left VM {vmid} ({name}) alone: it belongs to {whose}")
            return True
        if own_run and "sandbox" in tags and whose == owner:
            self.service.destroy(vmid, expect=self.service.guest(vmid))
            return True
        if "sandbox" not in tags and whose is None and vm.get("status") == "stopped" and not vm.get("template"):
            # Not tagged yet, so never started, and unknown to the sandbox's own destroy.
            self._api("DELETE", f"/{vmid}", {"purge": True, "destroy-unreferenced-disks": True})
            self.log(f"removed the untagged VM {vmid} ({name})")
            return True
        self.log(f"left VM {vmid} ({name}) alone: it is {vm.get('status')}, owned by {whose or 'nobody'}")
        return False

    def _remove_recorded(self, kind: str, owner: str, own_run: bool = False) -> bool:
        """Remove the guest on record; the record stays while its number may still be that guest."""
        record = self._recorded(kind)
        if record is None or record[0] not in self.service.vmids:
            return True
        if not self._remove(*record, owner, own_run):
            return False
        (self.root / RECORDS / f"{kind}.json").unlink(missing_ok=True)
        return True

    def _clean_up(self, kind: str, owner: str, copy: tuple[int, list[set[str]]] | None = None) -> None:
        """Remove what this run made: each step is tried, whatever happens to another."""
        def template() -> None:
            vm = self._vms().get(copy[0]) if copy else None
            if not vm:
                return
            # After a sleep the number may hold another build's template.
            if vm.get("name") == TEMPLATE_NAME and ci.parse_tags(vm.get("tags")) in copy[1]:
                self._destroy_template(copy[0])
            else:
                self.log(f"left VM {copy[0]} ({vm.get('name')}) alone: it is not the copy this run made")

        for step in (lambda: self._remove_recorded(kind, owner, own_run=True), template):
            try:
                step()
            except Exception as exc:  # the network fails in more ways than the API's errors
                self.log(f"warning: cleanup: {type(exc).__name__}: {exc}")

    def _refuse_leftover(self, kind: str) -> None:
        """Another firewall guest of this kind means a run is going, or one was not cleaned up."""
        prefix = f"sbx-fw-{kind}"
        for vmid, vm in self._vms().items():
            if vmid not in self.service.vmids or not str(vm.get("name", "")).startswith(prefix):
                continue
            tagged = "sandbox" in ci.parse_tags(vm.get("tags"))
            how = (f"`sandbox destroy {vmid}` if it is yours" if tagged else
                   f"it has no tags: if no run is going, `qm destroy {vmid} --purge` on the sandbox host")
            raise SandboxError(f"{vm['name']} ({vmid}) exists: an earlier run left it, or one is running; {how}")

    def build(self, owner: str, replace: bool = False) -> int:
        """Seed a guest, then copy it into a template slot; an old template stays until that worked."""
        self.check_bridge()
        old = self.templates()
        if old and not replace:
            raise SandboxError(f"there is a firewall template ({old[-1]}); pass --replace to build a new one")
        mark = secrets.token_hex(3)
        with interruptible(), self._alone(owner) as run:
            old = self.templates()  # what this build replaces, and nothing else
            if old and not replace:
                raise SandboxError(f"there is a firewall template ({old[-1]}); pass --replace to build a new one")
            free = [vmid for vmid in self._slot() if vmid not in self._vms()]
            if not free:
                held = ", ".join(f"{vmid} ({vm.get('name') or 'no name'}, "
                                 f"{'template' if vm.get('template') else 'not a template'})"
                                 for vmid, vm in sorted(self._vms().items()) if vmid in self._slot())
                raise SandboxError(f"no free VMID for the firewall template; the slot holds {held}. A build that "
                                   "was killed while copying leaves one that `gc` does not see: if no run is going, "
                                   "`qm destroy VMID --purge` on the sandbox host")
            template = free[0]
            seen = {vmid: self._vms()[vmid].get("tags") for vmid in old}
            volume = self.fetch_image(self._step(run, 1800))
            done, copies = False, []  # copies: the template once copied into, with the tags it may have
            try:
                self._seed_and_copy(run, mark, volume, template, owner, copies)
                done = True
            finally:
                with uninterrupted():
                    self._clean_up("build", owner, None if done or not copies else copies[0])
            run.guests.clear()  # removed by the cleanup
            for vmid in old:
                timeout = self._step(run)
                vm = self._vms().get(vmid) or {}
                if vm.get("template") and vm.get("tags") == seen[vmid]:  # still the one this build replaces
                    self._destroy_template(vmid, timeout=timeout)
        self.log(f"built the firewall template ({template})")
        return template

    def _plug_wan(self, run: Run, vmid: int, name: str) -> None:
        """Connect the WAN only to the guest that was seeded.

        Proxmox refuses the change when the configuration is no longer the one
        read here, even if the computer slept in between.
        """
        timeout = self._step(run)
        config = self.service.api.get(f"/nodes/{self.node}/qemu/{vmid}/config") or {}
        if config.get("name") != name or not config.get("digest"):
            raise SandboxError(f"VM {vmid} is no longer {name}; its WAN stays unplugged")
        self._api("POST", f"/{vmid}/config", {**self._nics(), "digest": config["digest"]}, timeout=timeout)

    def _seed_and_copy(self, run: Run, mark: str, volume: str, template: int, owner: str,
                       copies: list[tuple[int, list[set[str]]]]) -> None:
        image, storage = self.image, self.inner["storage"]
        client = run.client.name
        self.service._check_quota(self.service.guests(), image["memory_mib"], image["disk_gib"])
        vmid = ci.allocate_vmid(self.service.vmids, set(self._vms()))
        name = f"sbx-{BUILD_GUEST}-{mark}"
        timeout = self._step(run, 1800)
        self._record("build", vmid, name)
        self._api("POST", "", {
            "vmid": vmid, "name": name, "pool": self.inner["pool"], "ostype": "other",
            "cores": image["cores"], "memory": image["memory_mib"], "balloon": 0,
            "cpu": "x86-64-v2-AES", "scsihw": "virtio-scsi-single",
            "scsi0": f"{storage}:0,import-from={volume}", "boot": "order=scsi0",
            # The WAN stays unplugged while the factory login works.
            "serial0": "socket", **self._nics(wan_up=False),
        }, timeout=timeout)
        run.guests.append((vmid, name))
        # Tags only after the VM is in its pool; it is not started without them.
        timeout = self._step(run)
        tags = self._tags(owner)
        self._api("POST", f"/{vmid}/config", {"tags": tags}, timeout=timeout)
        timeout = self._step(run)
        self._api("PUT", f"/{vmid}/resize", {"disk": "scsi0", "size": f"{image['disk_gib']}G"}, timeout=timeout)
        timeout = self._step(run)
        self._api("POST", f"/{vmid}/status/start", timeout=timeout)
        factory = image["factory"]
        arguments = f"seed {self.url} {factory['user']} {factory['password']} {REMOTE_CREDENTIALS}"
        if self.driver.script(client, SEED_SCRIPT, arguments, self._step(run, 2400)):
            raise SandboxError("seeding the firewall failed (above)")
        pulled = self.driver.pull(client, REMOTE_CREDENTIALS, self._step(run))
        os.chmod(pulled, 0o600)
        timeout = self._step(run, 600)
        self._api("POST", f"/{vmid}/status/shutdown", {"timeout": min(300, timeout)}, timeout=timeout)
        self._plug_wan(run, vmid, name)
        timeout = self._step(run, 1800)
        self._api("POST", f"/{vmid}/clone", {"newid": template, "name": TEMPLATE_NAME, "full": True,
                                             "pool": self.service.target.template_pool, "storage": storage},
                  timeout=timeout)
        copies.append((template, [ci.parse_tags(tags)]))  # the clone carries the guest's tags
        built = f"built-{self.service.now():%Y%m%d%H%M}"
        timeout = self._step(run)
        tags = ci.tags_value([TEMPLATE_TAG, ci.tag_safe(f"ver-{image['version']}"), built])
        copies[0][1].append(ci.parse_tags(tags))
        self._api("POST", f"/{template}/config", {"tags": tags}, timeout=timeout)
        timeout = self._step(run)
        self._api("POST", f"/{template}/template", timeout=timeout)
        self._step(run)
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

    def _start(self, run: Run, kind: str, name: str, source: int, owner: str) -> None:
        """A guest from the template, started, whose API answers at the factory address."""
        client = run.client.name
        self.service._check_quota(self.service.guests(), self.image["memory_mib"], self.image["disk_gib"])

        def claim(number: int) -> None:
            self._step(run)
            self._record(kind, number, name)

        vmid = self.service._clone(source, name, self.service.now() + dt.timedelta(hours=RUN_HOURS),
                                   claim=claim, timeout=self._step(run, 1800))
        run.guests.append((vmid, name))
        timeout = self._step(run)
        self._api("POST", f"/{vmid}/config", {"tags": self._tags(owner), **self._nics()}, timeout=timeout)
        timeout = self._step(run)
        self._api("POST", f"/{vmid}/status/start", timeout=timeout)
        if self.driver.push(client, str(CREDENTIALS), REMOTE_CREDENTIALS, self._step(run)):
            raise SandboxError("could not copy the credentials to the client guest")
        check = f"check {self.url} {REMOTE_CREDENTIALS}"
        if self.driver.script(client, SEED_SCRIPT, check, self._step(run, 1200)):
            raise SandboxError("the firewall's API did not answer (above)")
        self.log(f"the guest from template {source} answers on its API")

    def test(self, owner: str, script: str | None = None, pair: bool = False) -> None:
        """A guest from the template starts, answers on its API, and is removed.

        `script`, a file of this checkout, runs in between on the client guest, with the firewall's
        URL and the credentials' file: a trial of something that needs a real firewall.
        `pair`: the script runs twice, with `first` or `second` as its last argument. A second firewall
        starts in between, at the same address, so the first run must move its firewall to another one.
        """
        if pair and not script:
            raise SandboxError("a pair needs a script: it moves the first firewall off the address both start with")
        self.check_bridge()
        templates = self.templates()
        if not templates:
            raise SandboxError("there is no firewall template: run `sandbox firewall build`")
        self._check_credentials()
        mark = secrets.token_hex(3)
        kinds = ("test", "second") if pair else ("test",)
        with interruptible(), self._alone(owner) as run:
            source = self.templates()[-1]
            try:
                # Room for all of them before the first one starts.
                self.service._check_quota(self.service.guests(), self.image["memory_mib"] * len(kinds),
                                          self.image["disk_gib"] * len(kinds))
                for kind, turn in zip(kinds, ("first", "second")):
                    self._start(run, kind, f"sbx-{TEST_GUEST}-{mark}" + ("-2" if kind == "second" else ""), source, owner)
                    arguments = f"{self.url} {REMOTE_CREDENTIALS}" + (f" {turn}" if pair else "")
                    if script and (code := self.driver.script(run.client.name, script, arguments, self._step(run, 5400))):
                        raise SandboxError(f"{script} failed (exit {code})")
            finally:
                with uninterrupted():
                    for kind in kinds:
                        self._clean_up(kind, owner)
