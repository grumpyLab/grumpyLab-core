"""Template replication: copy a source target's `current` templates to a replicated target.

The template pipeline's rules: a replicated target gets its source's tested
template by dump and restore, never by a native build; only the source's
`current` template is copied, as Tier 2; the copy is tagged
`from-<node>-<vmid>`; and on the target it gets a quick boot check, not the
full test suite, which runs only on the source:

1. dump the source's `current` template onto the transfer storage that both
   nodes mount (vzdump, with the source's identity);
2. restore it into the target's block, under a name that says that it is
   unfinished, because it has the source's tags at first; verify that its
   `sha-` tag and digest match the source, and make it a `candidate`;
3. boot check: full-clone it, start the clone with cloud-init `ip=dhcp`, and
   pass when the guest agent answers; the clone is always destroyed;
4. promote it, retiring the target's previous `current`.

The dump is deleted from the transfer storage whether or not the restore
worked, and also after Ctrl-C, a closed terminal or a plain kill: the task that
runs on the node then is waited for first (pve_api.run_to_end). It carries a note with the target's name, by which the next run finds
what a run that broke off left there (remove_leftovers). The unit tests use a fake API, so a change here
needs a run on a real target too: `Rehearsal` does steps 1 to 3 inside the sandbox host, with a second target
that is on the same host. It shows the code's own path, not the rights between two nodes.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import datetime as dt
import ipaddress
import re
from typing import Callable

import cloud_images as ci
from proxmox_config import REHEARSAL_BLOCK, REHEARSAL_TEST_BLOCK, Target
from pve_api import Abandoned, Cut
from pve_templates import SHOWS_FIRST, Outcome, TemplateService, TemplateVm, unfinished_name

# A dump and its restore take an hour or two at most; stale_vm_hours may be set lower, for VMs.
LEAST_DUMP_HOURS = 3


@dataclass
class ReplicaItem:
    image_id: str
    action: str  # replicate | resume | skip | blocked
    reason: str
    source: TemplateVm | None = None
    existing: TemplateVm | None = None  # the target's copy, for resume and skip
    base: TemplateVm | None = None  # the target's base for a derived image


def origin_tag(node: str, vmid: int) -> str:
    """Provenance tag of a replicated template: the node and VMID it was copied from."""
    return ci.tag_safe(f"from-{node}-{vmid}")


def _first_line(exc: Exception) -> str:
    return str(exc).splitlines()[0] if str(exc) else type(exc).__name__


class Replicator:
    """Replicates templates from `source` (a building target) to `target` (a replicated one)."""

    def __init__(self, source: TemplateService, target: TemplateService, *,
                 log: Callable[[str], None] = print, now: Callable[[], float] | None = None):
        if not target.target.replica:
            raise ValueError(f"target {target.target.name} is not a replicated target (no source)")
        if target.target.source != source.target.name:
            raise ValueError(f"target {target.target.name} replicates from {target.target.source}, "
                             f"not {source.target.name}")
        self.source = source
        self.target = target
        self.log = log
        self.now = now or target.now

    @property
    def storage(self) -> str:
        return self.target.target.transfer_storage or ""

    # Plan --------------------------------------------------------------------

    def plan(self, image_ids: list[str] | None = None, force: bool = False) -> list[ReplicaItem]:
        """What each image needs: copy the source's `current`, finish an earlier copy, or nothing."""
        items: list[ReplicaItem] = []
        planned: dict[str, ReplicaItem] = {}
        for image_id in self.target.ordered_images(image_ids):
            item = self._plan_one(image_id, force, planned)
            planned[image_id] = item
            items.append(item)
        return items

    def _plan_one(self, image_id: str, force: bool, planned: dict[str, ReplicaItem]) -> ReplicaItem:
        if image_id not in self.target.target.images:
            return ReplicaItem(image_id, "blocked", f"not enabled on target {self.target.target.name}")
        if image_id in self.target.target.unrunnable:
            return ReplicaItem(image_id, "blocked", self.target.target.unrunnable[image_id])
        source = self.source.current(image_id)
        if not source:
            return ReplicaItem(image_id, "blocked", f"no current template on {self.source.target.name}")
        if not source.sha:
            return ReplicaItem(image_id, "blocked", f"{source.name} ({source.vmid}) has no sha- tag", source)
        base = None
        image = self.target.config.image(image_id)
        if image.get("base"):
            base_item = planned.get(image["base"])
            if base_item and base_item.action in ("replicate", "resume"):
                # Only a preview: replicate() plans each image after the
                # images before it are done, so it sees the new base.
                return ReplicaItem(image_id, "replicate", f"{source.name} ({source.vmid}) from "
                                   f"{self.source.node}, after its base {image['base']}", source)
            base = self.target.current(image["base"])
            wanted = self.source.base_of(source)
            if not base or wanted is None or origin_tag(self.source.node, wanted) not in base.tags:
                return ReplicaItem(image_id, "blocked", f"{source.name} was built from {self.source.node} base "
                                   f"{wanted}, which is not current here", source)
        same = [t for t in self.target.templates(image_id) if t.sha == source.sha and t.lifecycle != "retired"]
        built = [t for t in same if self._same_build(source, t)]
        copies = [t for t in built if self._same_disk(source, t)]
        copy = max(copies, key=lambda t: t.order) if copies else None
        if copy and not force:
            if copy.lifecycle == "current":
                return ReplicaItem(image_id, "skip", f"{copy.name} ({copy.vmid}) is current", source, copy, base)
            if copy.lifecycle in ("candidate", "tested"):
                return ReplicaItem(image_id, "resume", f"{copy.lifecycle} copy {copy.vmid} of {source.vmid}",
                                   source, copy, base)
            return ReplicaItem(image_id, "blocked", f"copy {copy.name} ({copy.vmid}) is {copy.lifecycle}; prune it "
                               f"or use --force", source, copy, base)
        why = ""
        if same and not built:
            why = "; built again from the same image"
        elif built and not copies:
            why = f"; the disk changes to {self.source.disk_gib(source.vmid):g} GiB"
        return ReplicaItem(image_id, "replicate", f"{source.name} ({source.vmid}) from {self.source.node}{why}",
                           source, base=base)

    def _same_build(self, source: TemplateVm, copy: TemplateVm) -> bool:
        """The digest doesn't cover the build, so a source built again from the same image is found here: by the number that the
        copy was made from, and by the date, as a number is used again after a prune. A copy that names none counts as right."""
        named = any(tag.startswith("from-") for tag in copy.tags)
        return not named or (origin_tag(self.source.node, source.vmid) in copy.tags and copy.built == source.built)

    def _same_disk(self, source: TemplateVm, copy: TemplateVm) -> bool:
        """The digest doesn't cover the disk size, so a source built again with another size is found here.
        An unknown size counts as right."""
        wanted, current = self.source.disk_gib(source.vmid), self.target.disk_gib(copy.vmid)
        return wanted is None or current is None or current == wanted

    # Replicate (Tier 2) --------------------------------------------------------

    def replicate(self, image_ids: list[str] | None = None, force: bool = False,
                  promote: bool = True) -> list[Outcome]:
        """Copy, boot-check, and promote each image; one failure does not stop the rest."""
        outcomes = []
        for image_id in self.target.ordered_images(image_ids):
            other = self.target.other_run(image_id) if image_id in self.target.target.images else ""
            if other:
                outcomes.append(Outcome(image_id, "blocked", other))
                continue
            # Planned one at a time, so a derived image sees the base copy
            # promoted earlier in this run.
            item = self._plan_one(image_id, force, {})
            if item.action in ("blocked", "skip"):
                outcomes.append(Outcome(item.image_id, "blocked" if item.action == "blocked" else "up to date",
                                        item.reason, item.existing.vmid if item.existing else None))
                continue
            try:
                copy = item.existing if item.action == "resume" else self.copy(item)
            except Exception as exc:  # recorded; the next image still runs
                outcomes.append(Outcome(item.image_id, "copy failed", _first_line(exc)))
                continue
            if copy.lifecycle != "tested":
                try:
                    copy = self.boot_check(item.image_id, copy.vmid)
                except Exception as exc:
                    outcomes.append(Outcome(item.image_id, "test failed", f"{copy.name} ({copy.vmid}): "
                                            + _first_line(exc), copy.vmid))
                    continue
            if not promote:
                outcomes.append(Outcome(item.image_id, "tested", f"{copy.name} ({copy.vmid}) is ready to promote",
                                        copy.vmid))
                continue
            try:
                self.target.promote(item.image_id, vmid=copy.vmid)
            except Exception as exc:
                outcomes.append(Outcome(item.image_id, "tested", f"{copy.name} ({copy.vmid}) not promoted: "
                                        + _first_line(exc), copy.vmid))
                continue
            outcomes.append(Outcome(item.image_id, "promoted", f"{copy.name} ({copy.vmid}) is current", copy.vmid))
        return outcomes

    def copy(self, item: ReplicaItem) -> TemplateVm:
        """Dump the source template, restore it as a candidate, and always delete the dump."""
        source = item.source
        if item.action != "replicate" or source is None:
            raise RuntimeError(f"{item.image_id}: nothing to replicate ({item.reason})")
        self.target.require_no_other_run(item.image_id)
        image = self.target.config.image(item.image_id)
        existing = self.target.templates(item.image_id)
        latest = max(existing, key=lambda t: t.order).vmid if existing else None
        vmid = ci.allocate_generation(ci.image_vmids(self.target.target.vmid_block, image["vmid_slot"]),
                                      self.target.taken_vmids(item.image_id), latest)
        self.remove_leftovers(item.image_id)
        volid = self.dump(source)
        try:
            copy = self.restore(item, volid, vmid)
        except Abandoned:
            self.log(f"left on {self.storage}: dump {volid}, and on {self.target.node} VM {vmid}, which may still be restored. "
                     f"{self.left_copy}")
            raise
        except BaseException:
            self.delete_dump(volid)
            raise
        self.delete_dump(volid)
        return copy

    @property
    def left_copy(self) -> str:
        """What becomes of a copy that this run can't remove any more."""
        if self.target.target.vmid_block == REHEARSAL_BLOCK:
            return f"It is a rehearsal's, and no other command sees it. When none is at work: {REMOVE_LEFT}"
        return (f"No command counts it as a template. Once it is {self.target.target.stale_vm_hours:g} h old, this removes it: "
                f"make template-prune TEMPLATE_TARGET={self.target.target.name}{SHOWS_FIRST}")

    def _remove(self, vmid: int) -> None:
        """Destroy a copy that isn't finished, or say that it is left."""
        try:
            self.target.destroy(vmid)
        except BaseException:
            self.log(f"VM {vmid} may be left on {self.target.node}. {self.left_copy}")
            raise

    @property
    def note(self) -> str:
        """What this target's dumps say of themselves. Another target copies from the same source at its own time."""
        return f"template replication from {self.source.node} to {self.target.node}; may be deleted"

    def remove_leftovers(self, image_id: str) -> None:
        """Delete this image's dumps that an earlier run for this target made and didn't get to delete.

        The storage holds other people's backups too. So a dump has to have our own note and nothing else in it, a
        template number of this image, no protection, and an age that no run at work has: before its restore, a run
        shows nowhere else. What can't be read is left.
        """
        base = f"/nodes/{self.source.node}/storage/{self.storage}/content"
        numbers = ci.image_vmids(self.source.target.vmid_block, self.source.config.image(image_id)["vmid_slot"])
        found = [entry for entry in self.source.api.get(base, {"content": "backup"}) or []
                 if entry.get("volid") and (entry.get("notes") or "").strip() == self.note and int(entry.get("vmid") or 0) in numbers]
        if not found:
            return
        try:  # the node's clock, by which the dumps have their times, not this machine's
            now = int((self.source.api.get(f"/nodes/{self.source.node}/time") or {})["time"])
        except Exception as exc:
            self.log(f"leaving {len(found)} dump(s) of a broken-off run: the time on {self.source.node} is unknown ({_first_line(exc)})")
            return
        hours = max(self.target.target.stale_vm_hours, LEAST_DUMP_HOURS)
        for entry in found:
            volid, made = entry["volid"], entry.get("ctime")
            if not made or now - int(made) <= hours * 3600:
                self.log(f"leaving dump {volid}: not older than {hours:g}h, so another run may be at work")
                continue
            try:  # the list has the first line of a note only
                whole = self.source.api.get(f"{base}/{volid}") or {}
            except Exception as exc:
                self.log(f"leaving dump {volid}: its note can't be read ({_first_line(exc)})")
                continue
            if whole.get("notes") not in (self.note, self.note + "\n"):
                self.log(f"leaving dump {volid}: somebody wrote more into its note")
            elif whole.get("protected") or entry.get("protected"):
                self.log(f"leaving dump {volid}: it is protected")
            else:
                self.log(f"dump {volid} is left from a run that broke off")
                self.delete_dump(volid)

    def _own_dumps(self, vmid: int | None = None) -> set[str]:
        """The dumps with this target's note, of one template or of all. The list has a note's first line only."""
        content = self.source.api.get(f"/nodes/{self.source.node}/storage/{self.storage}/content",
                                      {"content": "backup", **({} if vmid is None else {"vmid": vmid})}) or []
        return {entry["volid"] for entry in content if entry.get("volid") and (entry.get("notes") or "").strip() == self.note}

    def _backups(self, vmid: int) -> set[str]:
        content = self.source.api.get(f"/nodes/{self.source.node}/storage/{self.storage}/content",
                                      {"content": "backup", "vmid": vmid}) or []
        return {entry["volid"] for entry in content if entry.get("volid")}

    def dump(self, source: TemplateVm) -> str:
        before = self._backups(source.vmid)
        self.log(f"dumping {source.name} ({source.vmid}) on {self.source.node} to {self.storage}")
        # remove=0: never prune other backups of this VMID by the storage's
        # retention settings.
        try:
            self.source.run_to_end("POST", f"/nodes/{self.source.node}/vzdump", {
                "vmid": source.vmid,
                "storage": self.storage,
                "mode": "stop",
                "compress": "zstd",
                "remove": 0,
                "notes-template": self.note,
            }, timeout=3600)
            new = sorted(self._backups(source.vmid) - before)
        except Abandoned:
            self.log(f"the dump of {source.vmid} stays on {self.storage} once it is written; the next copy of this image removes it when it is old enough")
            raise
        except KeyboardInterrupt:
            left = sorted(self._own_dumps(source.vmid) - before)
            if len(left) == 1:  # with more, one is another run's
                self.delete_dump(left[0])
            elif left:
                self.log(f"left on {self.storage}, because one of them is another run's: {', '.join(left)}")
            raise
        if len(new) != 1:
            raise RuntimeError(f"expected one new dump of {source.vmid} on {self.storage}, found {len(new)}")
        return new[0]

    def delete_dump(self, volid: str) -> None:
        try:
            self.source.run_to_end("DELETE", f"/nodes/{self.source.node}/storage/{self.storage}/content/{volid}")
            self.log(f"deleted dump {volid}")
        except Exception as exc:  # the replication result stands; the operator removes it
            self.log(f"WARNING: could not delete dump {volid} on {self.source.node}: {_first_line(exc)}")

    def restore(self, item: ReplicaItem, volid: str, vmid: int) -> TemplateVm:
        source = item.source
        assert source is not None
        node = self.target.node
        self.log(f"restoring {volid} on {node} as VMID {vmid}")
        try:
            self.target.run_to_end("POST", f"/nodes/{node}/qemu", {
                "vmid": vmid,
                "archive": volid,
                "storage": self.target.target.template_storage,
                "pool": self.target.target.template_pool,
                "unique": 1,
                "name": unfinished_name(source.name, self.now()),
            }, timeout=3600)
        except Cut as cut:
            if cut.done:
                self.log(f"removing the copy {vmid}")
                self._remove(vmid)
            raise
        try:
            config = self.target.api.get(f"/nodes/{node}/qemu/{vmid}/config") or {}
            self.verify_digest(source, config, vmid)
            tags = (ci.parse_tags(config.get("tags")) - set(ci.LIFECYCLE)
                    - {t for t in ci.parse_tags(config.get("tags")) if t.startswith(("base-", "from-"))})
            tags |= {"candidate", origin_tag(self.source.node, source.vmid)}
            if item.base:
                tags.add(f"base-{item.base.vmid}")
            stamp = dt.datetime.fromtimestamp(self.now(), dt.timezone.utc)
            description = (config.get("description") or "").rstrip() + (
                f"\n- replicated: {stamp:%Y-%m-%dT%H:%MZ} from {self.source.node} {source.vmid} ({source.name})"
                + (f", base {item.base.vmid}" if item.base else ""))
            self.target.api.call("POST", node, f"/nodes/{node}/qemu/{vmid}/config",
                                 {"name": source.name, "tags": ci.tags_value(tags), "description": description})
            if not (self.target.api.get(f"/nodes/{node}/qemu/{vmid}/config") or {}).get("template"):
                self.target.run_to_end("POST", f"/nodes/{node}/qemu/{vmid}/template")
        except Abandoned:
            raise
        except BaseException:
            self.log(f"restore of {vmid} failed; destroying it")
            self._remove(vmid)
            raise
        self.log(f"restored candidate {source.name} ({vmid}) from {self.source.node} {source.vmid}")
        return TemplateVm(vmid, source.name, tags, node)

    @staticmethod
    def verify_digest(source: TemplateVm, config: dict, vmid: int) -> None:
        """The restored copy must carry the source's sha- tag (and its full digest, when recorded)."""
        sha = ci.tag_value(ci.parse_tags(config.get("tags")), "sha")
        if sha != source.sha:
            raise RuntimeError(f"restored {vmid} has sha-{sha}, source {source.vmid} has sha-{source.sha}")
        digest = re.search(r"^- digest: ([0-9a-f]+)\s*$", config.get("description") or "", re.M)
        if digest and not digest.group(1).startswith(source.sha):
            raise RuntimeError(f"restored {vmid}: recorded digest {digest.group(1)[:12]} does not match "
                               f"sha-{source.sha}")

    # Boot check ----------------------------------------------------------------

    def boot_check(self, image_id: str, vmid: int, keep: bool = False, timeout: float = 600) -> TemplateVm:
        """Quick boot check on the target: clone, start with DHCP, pass when the guest agent answers.

        The full test suite ran on the source before it promoted the template.
        """
        service = self.target
        node = service.node
        found = [t for t in service.templates(image_id) if t.vmid == vmid
                 and t.lifecycle in ("candidate", "tested", "failed")]
        if not found:
            raise RuntimeError(f"{image_id}: no candidate, tested or failed template {vmid} on {node}")
        template = found[0]
        clone_id = ci.test_vmid(template.vmid, service.target.vmid_block, service.target.test_vmid_block)
        service.require_free_clone(clone_id)
        self.log(f"boot check of {template.name} ({template.vmid}) as clone {clone_id}")
        created = False
        try:
            service._clone(template.vmid, clone_id, f"test-{template.name}"[:63], service.target.template_pool)
            created = True
            service.api.call("POST", node, f"/nodes/{node}/qemu/{clone_id}/config", {
                "ipconfig0": "ip=dhcp",
                "tags": ci.tags_value(["template-test", ci.tag_safe(f"img-{image_id}")]),
            })
            service._start(clone_id)
            service.wait_agent(clone_id, timeout)
            address = self.dhcp_address(clone_id)
            self.log(f"guest agent answered on clone {clone_id}; address {address or 'not reported'}")
        except Exception as exc:
            if created:
                service.diagnose(clone_id)
            service._record_test(template, "failed", "boot check: " + _first_line(exc)[:200])
            self.log(f"{image_id}: boot check failed; {template.name} ({template.vmid}) is now failed")
            raise
        finally:
            if created and keep:
                service.keep(clone_id, "template-test", ci.tag_safe(f"img-{image_id}"))
            elif created:
                service.destroy(clone_id)
        return service._record_test(template, "tested", f"boot check ok on {node} (guest agent; "
                                    f"dhcp {address or 'not reported'})")

    def dhcp_address(self, vmid: int) -> str | None:
        """Best effort: the first global IPv4 address the guest reports (reported, not required)."""
        try:
            data = self.target.api.get(f"/nodes/{self.target.node}/qemu/{vmid}/agent/network-get-interfaces") or {}
        except Exception:  # the agent answered ping; addresses are only informational
            return None
        for interface in data.get("result") or []:
            for entry in interface.get("ip-addresses") or []:
                if entry.get("ip-address-type") != "ipv4":
                    continue
                try:
                    address = ipaddress.ip_address(entry.get("ip-address", ""))
                except ValueError:
                    continue
                if not (address.is_loopback or address.is_link_local):
                    return str(address)
        return None


# Rehearsal in the sandbox --------------------------------------------------------

REMOVE_LEFT = "make template-replicate TEMPLATE_TARGET=sandbox TEMPLATE_ARGS='--rehearse --remove-left'"
# The tasks that a rehearsal starts, as Proxmox names them.
TASKS = {"vzdump", "qmrestore", "qmclone", "qmtemplate", "qmdestroy", "qmstart", "qmstop", "imgdel"}
# A test clone that runs longer than its boot check may take belongs to nobody who is still at work.
BOOT_CHECK_SECONDS = 900


class Rehearsal:
    """Copies one of the sandbox host's `current` templates to a second target on the same host, and removes the copy.

    The copy is never promoted. For a moment after the restore it has its source's tags, `current` too, so all other
    commands in the sandbox pass over these numbers (proxmox_config.of_a_rehearsal).
    """

    def __init__(self, source: TemplateService, *, log: Callable[[str], None] = print, **service):
        if source.target.kind != "sandbox":
            raise ValueError(f"a rehearsal runs in the sandbox only, not on target {source.target.name}")
        self.source = source
        self.log = log
        self.target = TemplateService(source.api, self.second(source.target), source.config, log=log, **service)
        self.replicator = Replicator(source, self.target, log=log)

    @staticmethod
    def second(target: Target) -> Target:
        return replace(target, name=f"{target.name}-rehearsal", source=target.name, transfer_storage=target.template_storage,
                       login_user=None, vmid_block=REHEARSAL_BLOCK, test_vmid_block=REHEARSAL_TEST_BLOCK)

    def problems(self, image_id: str) -> list[str]:
        """Why it can't start now. It reads only."""
        left = self.leftovers()
        found = [f"{', '.join(left)}: another rehearsal is at work, or one was killed. When none is at work: {REMOVE_LEFT}"] if left else []
        # A build, test or refresh of any image leaves such a VM while it runs. A lone promote leaves nothing to see.
        found += sorted({other for other in map(self.source.other_run, self.source.target.images) if other})
        item = self.replicator.plan([image_id])[0]
        if item.action != "replicate" or item.source is None:
            return [*found, f"{image_id}: {item.reason}"] if not found else found
        storage = self.replicator.storage
        status = self.source.api.get(f"/nodes/{self.source.node}/storage/{storage}/status") or {}
        if "backup" not in str(status.get("content") or "").split(","):
            found.append(f"storage {storage} takes no backups")
        # The copy and its test clone, each as large as the template's disk, and the dump, which is smaller.
        needed, free = 2.5 * (self.source.disk_gib(item.source.vmid) or 0), int(status.get("avail") or 0) / 1024 ** 3
        self.log(f"{free:.0f} GiB free on {storage}, {needed:.0f} needed at most")
        if free < needed:
            found.append(f"storage {storage} has {free:.0f} GiB free, and this may need {needed:.0f}")
        return found

    def run(self, image_id: str) -> Outcome:
        """Dump, restore and boot check, and then everything goes, whatever happened."""
        try:
            outcome = self.replicator.replicate([image_id], promote=False)[0]
        except Abandoned:
            raise
        except BaseException:
            self.clean()
            raise
        self.clean()
        return outcome

    def at_work(self) -> str:
        """Why what is left may not be removed now, or ""."""
        for task in self.source.api.get(f"/nodes/{self.source.node}/tasks", {"source": "active"}) or []:
            if task.get("type") in TASKS and not task.get("endtime"):
                return f"a task is at work on {self.source.node}: {task['type']} {task.get('id') or ''}".strip()
        for vm in self.target._vms():
            if vm.get("status") == "running" and int(vm.get("uptime") or 0) < BOOT_CHECK_SECONDS:
                return f"{vm.get('name') or 'a VM'} ({vm['vmid']}) was started less than {BOOT_CHECK_SECONDS // 60} minutes ago"
        return ""

    def clean(self) -> None:
        """Removes the rehearsal's VMs and dumps. Nothing but a rehearsal has these numbers and this note."""
        for vm in self.target._vms():
            if self.target.vm_kind(vm) in ("template", "test", "copy", "unfinished"):
                self.log(f"removing {vm.get('name')} ({vm['vmid']})")
                self.target.destroy(int(vm["vmid"]))
        for volid in sorted(self.replicator._own_dumps()):
            self.replicator.delete_dump(volid)

    def leftovers(self) -> list[str]:
        return [f"VM {vm['vmid']} {vm.get('name') or ''}".strip() for vm in self.target._vms()] + (
            [f"dump {volid}" for volid in sorted(self.replicator._own_dumps())])
