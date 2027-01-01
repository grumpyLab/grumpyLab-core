"""pve-template replicate: dump on the source, restore, boot-check, and promote on the target."""

import datetime as dt
import importlib.machinery
import importlib.util
import io
import os
from pathlib import Path
import re
import shutil
import signal
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import cloud_images as ci  # noqa: E402
from proxmox_config import PATHS, Config, ConfigError  # noqa: E402
from pve_api import Abandoned, Cut, TaskError, endings_as_interrupts, run_to_end  # noqa: E402
from pve_fake import FakePve  # noqa: E402
from pve_replicate import Rehearsal, Replicator, origin_tag  # noqa: E402
from pve_templates import TemplateService  # noqa: E402
from sandbox_vms import SandboxService  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
import configuration  # noqa: E402  (the configuration the tests are given)
# The tests' own invented configuration (tests/config), never this installation's.
CONFIG = ROOT / "tests/config"
DIGEST = "cd" * 64
STORE = "nfs-nas01-vms"


def template_config(image_id, vmid, lifecycle, digest=DIGEST, base=None, built=dt.date(2026, 12, 9)):
    image = {"id": image_id, "release": "13"}
    tags = ci.template_tags(image, "20261201-1", digest, built, lifecycle, base_vmid=base)
    description = ci.provenance({"image": image_id, "digest": digest, "built": built.isoformat()})
    return tags, description


class GoesOn:
    """A node on which one task is still running when Ctrl-C comes: its work is done only later. `cuts` times Ctrl-C."""

    def __init__(self, api, step, cuts=1):
        self._api, self.step, self.cuts = api, step, cuts
        self.pending, self.finished = None, False

    def __getattr__(self, name):
        return getattr(self._api, name)

    def request(self, method, path, params=None):
        if not self.finished and self.pending is None and re.search(self.step, f"{method} {path}"):
            self.pending = (method, path, params)
            return "UPID:goes-on"
        return self._api.request(method, path, params)

    def wait_task(self, node, upid, timeout=0, poll=0):
        if upid != "UPID:goes-on":
            return
        if self.cuts:
            self.cuts -= 1
            raise KeyboardInterrupt
        self.finish()

    def finish(self):
        self._api.request(*self.pending)
        self.finished = True


class ReplicateTests(unittest.TestCase):
    def setUp(self):
        # A copy of the test configuration with its pinned CA files, which it doesn't carry.
        self.config = self.config_with(lambda targets: None)
        self.source_target = self.config.target("node01")
        self.target = self.config.target("node02")
        self.shared: dict = {}
        self.source_api = FakePve(self.source_target.node, backups=self.shared)
        self.api = FakePve(self.target.node, backups=self.shared)
        self.logs: list[str] = []
        self.source = TemplateService(self.source_api, self.source_target, self.config, log=self.logs.append)
        self.service = TemplateService(self.api, self.target, self.config, log=self.logs.append,
                                       sleep=lambda s: None, now=lambda: 1765400000)
        self.replicator = Replicator(self.source, self.service, log=self.logs.append)

    def add_template(self, api, vmid, lifecycle, image_id="debian-13", digest=DIGEST, base=None, **extra):
        tags, description = template_config(image_id, vmid, lifecycle, digest, base)
        name = ci.template_name(image_id, dt.date(2026, 12, 9), digest)
        api.add_vm(vmid, name, tags, template=True, description=description, net0="virtio,bridge=vmbr0", **extra)

    def boot(self):
        """Start clones so the fake guest agent answers."""
        original = self.api._power

        def power(params, vmid, action):
            result = original(params, vmid, action)
            self.api.interfaces[vmid] = [{"name": "eth0", "ip-addresses": [
                {"ip-address-type": "ipv4", "ip-address": "127.0.0.1"},
                {"ip-address-type": "ipv4", "ip-address": "192.0.2.150"}]}]
            return result
        self.api._power = power

    def test_a_copy_passes_over_somebody_elses_number(self):
        self.add_template(self.source_api, self.source_target.vmid_block.start, "current")
        self.api.add_vm(self.target.vmid_block.start, "my-own-test", status="running")
        [item] = self.replicator.plan(["debian-13"])
        self.assertEqual(self.replicator.copy(item).vmid, self.target.vmid_block.start + 1)
        self.assertIn("is somebody else's VM, my-own-test", "\n".join(self.logs))
        self.assertIn(self.target.vmid_block.start, self.api.vms)

    def test_a_second_copy_is_refused_at_its_start(self):
        self.add_template(self.source_api, self.source_target.vmid_block.start, "current")
        for vmid, minutes, said in ((self.target.vmid_block.start, 4, "another run is probably at work: build VM"),
                                    (self.target.test_vmid_block.start, 4, "another run is probably at work: test clone"),
                                    (self.target.test_vmid_block.start, 420, "is left from a broken-off run")):
            with self.subTest(said):
                name = "tmpl-debian-13-20261209-5edd7292"
                test = vmid in self.target.test_vmid_block
                self.api.add_vm(vmid, f"test-{name}" if test else name, tags=("template-test",) if test else ("building",), meta=f"ctime={1765400000 - minutes * 60}")
                self.api.calls.clear()
                self.source_api.calls.clear()
                [item] = self.replicator.plan(["debian-13"])
                self.assertEqual(item.action, "replicate")
                [outcome] = self.replicator.replicate(["debian-13"])
                self.assertEqual(outcome.result, "blocked")
                self.assertIn(said, outcome.detail)
                with self.assertRaisesRegex(RuntimeError, said):
                    self.replicator.copy(item)
                self.assertEqual([c for c in self.api.calls + self.source_api.calls if c[0] != "GET"], [])
                del self.api.vms[vmid]

    def test_a_copy_that_is_cut_off_leaves_no_second_current_template(self):
        """Between two real nodes. The restored copy has its source's tags at first, `current` too."""
        self.add_template(self.source_api, self.source_target.vmid_block.start, "current")
        self.boot()
        for step in (r"POST .*/vzdump", r"POST .*/qemu$", r"POST .*/clone", r"DELETE .*/content/"):
            with self.subTest(step=step):
                self.source.api, self.service.api = slow = GoesOn(self.source_api, step), GoesOn(self.api, step)
                with self.assertRaises(Cut):
                    self.replicator.replicate(["debian-13"])
                self.assertTrue(any(api.finished for api in slow))
                self.assertEqual(self.shared, {})
                self.assertFalse([vmid for vmid in self.api.vms if "current" in self.api.tags(vmid) or vmid in self.target.test_vmid_block])
                self.api.vms.clear()

    def test_a_second_ctrl_c_during_the_restore_says_what_has_to_go(self):
        self.add_template(self.source_api, self.source_target.vmid_block.start, "current")
        self.service.api = GoesOn(self.api, r"POST .*/qemu$", cuts=2)
        with self.assertRaises(Abandoned):
            self.replicator.replicate(["debian-13"])
        self.assertIn("make template-prune TEMPLATE_TARGET=node02", "\n".join(self.logs))
        self.assertEqual(len(self.shared), 1)  # the restore may still read it

    def test_a_copy_that_is_killed_after_its_restore_is_no_second_current_template(self):
        """Nothing cleans up then. The copy has its source's tags, and its name says what it is, and since when."""
        self.add_template(self.source_api, self.source_target.vmid_block.start, "current")
        old = self.target.vmid_block.start
        self.add_template(self.api, old, "current", digest="ab" * 64)

        class Killed(BaseException):
            pass
        with mock.patch.object(self.api, "get", side_effect=lambda path, *more, get=self.api.get: get(path, *more)) as get, mock.patch.object(self.service, "destroy", side_effect=Killed):
            get.side_effect = lambda path, *more, real=FakePve.get: (_ for _ in ()).throw(Killed()) if path.endswith(f"/qemu/{old + 1}/config") else real(self.api, path, *more)
            with self.assertRaises(Killed):
                self.replicator.replicate(["debian-13"])
        self.assertIn(f"VM {old + 1} may be left on node02", "\n".join(self.logs))
        self.assertEqual({vmid for vmid in self.api.vms if "current" in self.api.tags(vmid)}, {old, old + 1})
        self.assertRegex(self.api.vms[old + 1]["name"], r"^unfinished-20251210-\d{6}-tmpl-debian-13-")
        # The target's own current template stands, no list has the copy, and no other run starts beside it.
        self.assertEqual(self.service.current("debian-13").vmid, old)
        self.assertEqual([t.vmid for t in self.service.templates("debian-13")], [old])
        self.assertIn("another run is probably at work: unfinished copy", self.service.other_run("debian-13"))
        self.assertEqual(self.service.prune_stale(), [])
        later = self.service.now() + self.target.stale_vm_hours * 3600 + 60
        self.service.now = lambda: later
        self.assertIn("make template-prune TEMPLATE_TARGET=node02", self.service.other_run("debian-13"))
        self.assertEqual(self.service.prune_stale(), [old + 1])
        self.assertEqual(set(self.api.vms), {old})

    def test_a_locked_leftover_is_no_template_either_and_stays(self):
        """As the first copy on a target, it would else count as the current one, without a boot check."""
        self.add_template(self.source_api, self.source_target.vmid_block.start, "current")
        first = self.target.vmid_block.start
        for lock in ("backup", "create"):
            for beside in (False, True):
                with self.subTest(lock=lock, beside_a_current_one=beside):
                    self.api.vms.clear()
                    if beside:
                        self.add_template(self.api, first + 1, "current", digest="ab" * 64)
                    self.add_template(self.api, first, "current")
                    self.api.vms[first].update(name="unfinished-20251201-120000-tmpl-debian-13-20261209-cdcdcdcd")
                    self.api.vms[first]["config"]["lock"] = lock
                    self.assertEqual([t.vmid for t in self.service.templates("debian-13")], [first + 1] if beside else [])
                    self.assertEqual(getattr(self.service.current("debian-13"), "vmid", None), first + 1 if beside else None)
                    [item] = self.replicator.plan(["debian-13"])
                    self.assertEqual(item.action, "replicate")
                    self.assertIn("Proxmox is at work on it", self.service.other_run("debian-13"))
                    self.assertEqual(self.service.prune_stale(), [])
                    self.assertIn(first, self.api.vms)

    def test_an_interruption_while_the_copy_is_removed_says_that_it_may_be_left(self):
        self.add_template(self.source_api, self.source_target.vmid_block.start, "current")
        self.service.api = GoesOn(self.api, r"POST .*/qemu$")
        with mock.patch.object(self.service, "destroy", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.replicator.replicate(["debian-13"])
        self.assertIn(f"VM {self.target.vmid_block.start} may be left on node02. No command counts it as a template", "\n".join(self.logs))

    def test_ctrl_c_during_a_promotion_leaves_one_current_template(self):
        first, second = self.target.vmid_block.start, self.target.vmid_block.start + 1
        for move in ("promote", "rollback"):
            with self.subTest(move):
                self.api.vms.clear()
                self.add_template(self.api, first, "current")
                self.add_template(self.api, second, "tested" if move == "promote" else "retired", digest="ab" * 64)
                real, calls = self.service.api.call, []

                def call(*arguments, **more):
                    calls.append(arguments)
                    if len(calls) == 1:
                        os.kill(os.getpid(), signal.SIGINT)
                    return real(*arguments, **more)
                with mock.patch.object(self.service.api, "call", side_effect=call), self.assertRaises(KeyboardInterrupt):
                    getattr(self.service, move)("debian-13")
                self.assertEqual([vmid for vmid in self.api.vms if "current" in self.api.tags(vmid)], [second])

    def test_a_signal_that_was_ignored_at_the_start_stays_ignored(self):
        """As with nohup."""
        before = signal.signal(signal.SIGHUP, signal.SIG_IGN)
        try:
            with endings_as_interrupts():
                os.kill(os.getpid(), signal.SIGHUP)
                with self.assertRaises(KeyboardInterrupt):
                    os.kill(os.getpid(), signal.SIGTERM)
            self.assertEqual(signal.getsignal(signal.SIGHUP), signal.SIG_IGN)
        finally:
            signal.signal(signal.SIGHUP, before)

    # Configuration -----------------------------------------------------------

    def test_replicated_targets_carry_source_instead_of_build_settings(self):
        for name, digit in (("node02", 2), ("node03", 3)):
            target = self.config.target(name)
            self.assertTrue(target.replica)
            self.assertEqual(target.source, "node01")
            self.assertEqual(target.transfer_storage, STORE)
            self.assertIsNone(target.image_cache_storage)
            self.assertEqual(target.vmid_block.start, 9000 + digit * 100)
            self.assertEqual(target.test_vmid_block.start, 8000 + digit * 100)
            self.assertEqual(target.identity.token_id, "template-builder@pve!grumpylab")
            self.assertEqual(target.identity.secret_env, f"TEMPLATE_BUILDER_TOKEN_SECRET_NODE0{digit}")
            self.assertEqual(target.pending, [])
            # The operator's decision: rocky and ubuntu are replicated; pve-9 is not.
            self.assertEqual(target.images, ["debian-13", "rocky-9", "ubuntu-24.04"])
        self.assertFalse(self.source_target.replica)

    def test_access_scopes_each_target_token_to_its_templates_pool(self):
        self.check_access_scopes(self.config)

    @configuration.real_configuration
    def test_real_configuration_scopes_each_target_token_to_its_templates_pool(self):
        # The limits of the tokens' rights stay checked on this installation's own
        # configuration until the configuration has checks of its own.
        self.check_access_scopes(Config(ROOT, configuration.CONFIG))

    def check_access_scopes(self, config):
        """Node names and the shared store come from the configuration itself."""
        placement = config.placement["targets"]
        replicas = sorted(name for name, target in placement.items() if target.get("source"))
        [source] = {placement[name]["source"] for name in replicas}
        [store] = {placement[name]["transfer_storage"] for name in replicas}
        targets = config.access["pve_access_targets"]
        roles = config.access["pve_custom_roles"]
        self.assertNotIn("VM.GuestAgent.FileRead", roles["GrumpylabTemplateReplica"])
        self.assertIn({"path": "/pool/templates", "role": "GrumpylabTemplateBackup"},
                      targets[source]["identities"]["template-builder"]["acls"])
        self.assertIn("backup", targets[source]["storage_content"][store])
        self.assertTrue(replicas)
        for node in replicas:
            acls = targets[node]["identities"]["template-builder"]["acls"]
            vm_acls = [a for a in acls if a["role"].startswith("GrumpylabTemplate")]
            self.assertEqual(vm_acls, [{"path": "/pool/templates", "role": "GrumpylabTemplateReplica"}])
            # Datastore.Allocate on the shared store, which the replication needs.
            self.assertIn({"path": f"/storage/{store}", "role": "PVEDatastoreAdmin"}, acls)
            # The operator's decisions: a foundation pool and terraform@pve on the
            # replicated nodes, no production pool there, and an agent-hosts pool.
            self.assertEqual([p["id"] for p in targets[node]["pools"]], ["templates", "foundation", "agent-hosts"])
            terraform = targets[node]["identities"]["terraform"]
            self.assertEqual(terraform["secret_env"], f"TERRAFORM_TOKEN_SECRET_{node.upper()}")
            self.assertEqual(terraform["acls"], [
                {"path": "/", "role": "PVEAuditor"},
                {"path": "/pool/foundation", "role": "GrumpylabTerraformVM"},
                {"path": "/pool/foundation", "role": "GrumpylabPoolMember"},
                {"path": "/pool/agent-hosts", "role": "GrumpylabTerraformVM"},
                {"path": "/pool/agent-hosts", "role": "GrumpylabPoolMember"},
                {"path": "/pool/templates", "role": "PVETemplateUser"},
                {"path": "/storage/local-lvm", "role": "PVEDatastoreUser"},
                {"path": f"/storage/{store}", "role": "PVEDatastoreUser"},
                {"path": "/sdn/zones/localnetwork/vmbr0", "role": "PVESDNUser"},
            ])

    def config_with(self, edit):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        for key in ("catalog", "placement", "access", "sandbox", "agent_access", "hypervisors"):
            (tmp / PATHS[key]).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy((ROOT if key == "catalog" else CONFIG) / PATHS[key], tmp / PATHS[key])
        for ca in ("node01", "node02", "node03", "sandbox"):
            path = tmp / f"metadata/config/private/proxmox/ca/{ca}.pem"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("pem")
        placement = yaml.safe_load((CONFIG / PATHS["placement"]).read_text())
        edit(placement["targets"])
        (tmp / PATHS["placement"]).write_text(yaml.safe_dump(placement))
        return Config(tmp)

    def test_replicated_target_rejects_build_settings(self):
        config = self.config_with(lambda t: t["node02"].update(image_cache_storage=STORE))
        with self.assertRaisesRegex(ConfigError, "remove image_cache_storage"):
            config.target("node02")

    def test_validation_requires_a_building_source_with_the_images(self):
        def edit(targets):
            targets["node01"]["linux_versions"] = {"debian": ["LTS"]}  # and node02 takes all of them
            targets["node03"]["source"] = "node02"
        errors, _ = self.config_with(edit).validate()
        self.assertTrue(any("images not built on source node01: rocky-9" in e for e in errors), errors)
        self.assertTrue(any("source node02 must be a building hypervisor target" in e for e in errors), errors)

    # Plan --------------------------------------------------------------------

    def test_plan_copies_only_the_source_current(self):
        self.add_template(self.source_api, 9101, "tested", digest="ef" * 64)
        [item] = self.replicator.plan(["debian-13"])
        self.assertEqual(item.action, "blocked")
        self.assertIn("no current template on node01", item.reason)
        self.add_template(self.source_api, 9100, "current")
        [item] = self.replicator.plan(["debian-13"])
        self.assertEqual((item.action, item.source.vmid), ("replicate", 9100))

    def test_plan_skips_a_current_copy_and_resumes_a_candidate(self):
        self.add_template(self.source_api, 9101, "current")
        self.add_template(self.api, 9200, "current")
        self.assertEqual(self.replicator.plan(["debian-13"])[0].action, "skip")
        self.api.vms.clear()
        self.add_template(self.api, 9200, "candidate")
        item = self.replicator.plan(["debian-13"])[0]
        self.assertEqual((item.action, item.existing.vmid), ("resume", 9200))
        self.api.vms.clear()
        self.add_template(self.api, 9200, "failed")
        self.assertEqual(self.replicator.plan(["debian-13"])[0].action, "blocked")
        self.assertEqual(self.replicator.plan(["debian-13"], force=True)[0].action, "replicate")

    def test_a_source_built_again_with_another_disk_is_copied_once(self):
        self.add_template(self.source_api, 9101, "current", scsi0="local:vm-disk,size=16G")
        self.add_template(self.api, 9200, "current", scsi0="local:vm-disk,size=20G")
        self.boot()
        [item] = self.replicator.plan(["debian-13"])
        self.assertEqual(item.action, "replicate")
        self.assertIn("the disk changes to 16 GiB", item.reason)
        [first] = self.replicator.replicate(["debian-13"])
        self.assertEqual(first.result, "promoted")
        self.assertNotEqual(first.vmid, 9200)
        self.assertEqual(self.service.disk_gib(first.vmid), 16)
        self.assertEqual(self.service.current("debian-13").vmid, first.vmid)
        self.assertIn("retired", self.api.tags(9200))
        [second] = self.replicator.replicate(["debian-13"])
        self.assertEqual((second.result, second.vmid), ("up to date", first.vmid))

    def test_a_source_built_again_from_the_same_image_is_copied_once(self):
        """By the number that the copy was made from, and by the date, as a number is used again after a prune."""
        self.boot()
        self.add_template(self.source_api, 9101, "current")
        [first] = self.replicator.replicate(["debian-13"])
        self.assertEqual(self.replicator.plan(["debian-13"])[0].action, "skip")
        for vmid, day in ((9102, "20261209"), (9102, "20261210")):
            with self.subTest(vmid=vmid, day=day):
                self.source_api.vms.clear()
                self.add_template(self.source_api, vmid, "current")
                config = self.source_api.vms[vmid]["config"]
                config["tags"] = config["tags"].replace("built-20261209", f"built-{day}")
                [item] = self.replicator.plan(["debian-13"])
                self.assertEqual((item.action, item.reason.rpartition("; ")[2]), ("replicate", "built again from the same image"))
                [outcome] = self.replicator.replicate(["debian-13"])
                self.assertEqual((outcome.result, self.replicator.plan(["debian-13"])[0].action), ("promoted", "skip"), outcome.detail)
        self.assertIn("retired", self.api.tags(first.vmid))

    def test_an_unfinished_or_failed_copy_with_another_disk_is_not_used(self):
        self.add_template(self.source_api, 9101, "current", scsi0="local:vm-disk,size=16G")
        for lifecycle in ("candidate", "tested", "failed"):
            with self.subTest(lifecycle):
                self.add_template(self.api, 9200, lifecycle, scsi0="local:vm-disk,size=20G")
                self.assertEqual(self.replicator.plan(["debian-13"])[0].action, "replicate")

    def test_a_copy_whose_disk_size_is_unknown_counts_as_the_same(self):
        for mine, theirs in (("size=16G", ""), ("", "size=16G")):
            with self.subTest(source=mine, copy=theirs):
                self.add_template(self.source_api, 9101, "current", scsi0=f"local:vm-disk,{mine}")
                self.add_template(self.api, 9200, "current", scsi0=f"local:vm-disk,{theirs}")
                self.assertEqual(self.replicator.plan(["debian-13"])[0].action, "skip")

    def test_image_not_enabled_on_target_is_blocked(self):
        [item] = self.replicator.plan(["pve-9"])
        self.assertEqual(item.action, "blocked")
        self.assertIn("not enabled on target node02", item.reason)

    # Replicate ---------------------------------------------------------------

    def test_replicate_restores_retags_boot_checks_and_promotes(self):
        self.boot()
        self.add_template(self.source_api, 9101, "current")
        self.add_template(self.api, 9200, "current", digest="aa" * 64)
        [outcome] = self.replicator.replicate(["debian-13"])
        self.assertEqual(outcome.result, "promoted", outcome.detail)
        self.assertEqual(outcome.vmid, 9201)
        # Dumped on the source to the shared store, without pruning other backups.
        [(_, _, dump)] = [c for c in self.source_api.calls if c[1].endswith("/vzdump")]
        self.assertEqual(dump, {"vmid": 9101, "storage": STORE, "mode": "stop", "compress": "zstd", "remove": 0,
                                "notes-template": "template replication from node01 to node02; may be deleted"})
        # Restored into the target's block, pool, and storage.
        [(_, _, restore)] = [c for c in self.api.calls if c[0] == "POST" and c[1].endswith("/qemu")]
        self.assertEqual(restore["vmid"], 9201)
        self.assertEqual(restore["pool"], "templates")
        self.assertEqual(restore["storage"], "local-lvm")
        self.assertTrue(restore["archive"].startswith(f"{STORE}:backup/vzdump-qemu-9101-"))
        tags = self.api.tags(9201)
        self.assertIn("from-node01-9101", tags)
        self.assertIn(f"sha-{DIGEST[:12]}", tags)
        self.assertEqual(ci.lifecycle_of(tags), "current")
        self.assertEqual(ci.lifecycle_of(self.api.tags(9200)), "retired")
        # The source is untouched; the dump is gone; the clone is destroyed.
        self.assertEqual(ci.lifecycle_of(self.source_api.tags(9101)), "current")
        self.assertEqual(self.shared, {})
        self.assertNotIn(8201, self.api.vms)
        description = self.api.vms[9201]["config"]["description"]
        self.assertIn("- replicated: ", description)
        self.assertIn("from node01 9101", description)
        self.assertIn("boot check ok on node02 (guest agent; dhcp 192.0.2.150)", description)

    def test_boot_check_uses_dhcp_and_the_guest_agent(self):
        self.boot()
        self.add_template(self.source_api, 9101, "current")
        [outcome] = self.replicator.replicate(["debian-13"])
        self.assertEqual(outcome.vmid, 9200)  # first generation slot of the target's block
        [(_, _, clone_config)] = [c for c in self.api.calls if c[1].endswith("/qemu/8200/config") and c[0] == "POST"]
        self.assertEqual(clone_config["ipconfig0"], "ip=dhcp")
        self.assertIn("template-test", clone_config["tags"])
        self.assertIn("/nodes/node02/qemu/8200/agent/ping", self.api.paths("POST"))
        # No SSH, no Ansible, no reserved test address.
        self.assertNotIn("sshkeys", clone_config)

    def test_dhcp_address_is_reported_but_not_required(self):
        self.add_template(self.source_api, 9101, "current")
        [outcome] = self.replicator.replicate(["debian-13"])
        self.assertEqual(outcome.result, "promoted")
        self.assertIn("dhcp not reported", self.api.vms[outcome.vmid]["config"]["description"])

    def test_digest_mismatch_destroys_the_copy(self):
        self.add_template(self.source_api, 9101, "current")
        original = self.source_api._vzdump

        def tampered(params):
            result = original(params)
            for dump in self.shared.values():
                dump["vm"]["config"]["tags"] = dump["vm"]["config"]["tags"].replace(
                    f"sha-{DIGEST[:12]}", "sha-000000000000")
            return result
        self.source_api._vzdump = tampered
        [outcome] = self.replicator.replicate(["debian-13"])
        self.assertEqual(outcome.result, "copy failed")
        self.assertIn("sha-000000000000", outcome.detail)
        self.assertNotIn(9201, self.api.vms)
        self.assertEqual(self.shared, {})

    def test_failed_boot_check_marks_the_copy_failed_and_keeps_current(self):
        self.add_template(self.source_api, 9101, "current")
        self.add_template(self.api, 9200, "current", digest="aa" * 64)
        self.api.fail_on = r"agent/ping"
        self.service.clock = iter(range(0, 10000, 100)).__next__
        [outcome] = self.replicator.replicate(["debian-13"])
        self.assertEqual(outcome.result, "test failed")
        self.assertEqual(ci.lifecycle_of(self.api.tags(9201)), "failed")
        self.assertEqual(ci.lifecycle_of(self.api.tags(9200)), "current")
        self.assertNotIn(8201, self.api.vms)

    def test_restore_failure_still_deletes_the_dump(self):
        self.add_template(self.source_api, 9101, "current")
        self.api.fail_on = r"^POST /nodes/node02/qemu$"
        [outcome] = self.replicator.replicate(["debian-13"])
        self.assertEqual(outcome.result, "copy failed")
        self.assertEqual(self.shared, {})
        self.assertTrue(any(p.startswith(f"/nodes/node01/storage/{STORE}/content/") for p in
                            self.source_api.paths("DELETE")))

    def test_dump_leaves_other_backups_of_the_vmid_alone(self):
        self.boot()
        self.add_template(self.source_api, 9101, "current")
        self.shared[f"{STORE}:backup/vzdump-qemu-9101-operator.vma.zst"] = {"owner": 9101, "vm": {}}
        [outcome] = self.replicator.replicate(["debian-13"])
        self.assertEqual(outcome.result, "promoted", outcome.detail)
        self.assertEqual(list(self.shared), [f"{STORE}:backup/vzdump-qemu-9101-operator.vma.zst"])

    def leftover(self, name, vmid=9101, hours=7, note=None, **extra):
        volid = f"{STORE}:backup/vzdump-qemu-{vmid}-{name}.vma.zst"
        self.shared[volid] = {"owner": vmid, "vm": {}, "notes": self.replicator.note if note is None else note, "ctime": 1765400000 - hours * 3600, **extra}
        return volid

    def test_a_dump_left_by_a_run_that_broke_off_is_removed(self):
        self.boot()
        self.add_template(self.source_api, 9101, "current")
        self.leftover("of-this-template")
        self.leftover("of-the-one-before", vmid=9100, hours=700)
        [outcome] = self.replicator.replicate(["debian-13"])
        self.assertEqual(outcome.result, "promoted", outcome.detail)
        self.assertEqual(self.shared, {})
        self.assertIn("9100-of-the-one-before.vma.zst is left from a run that broke off", "\n".join(self.logs))

    def test_a_run_that_breaks_off_leaves_what_the_next_one_finds(self):
        self.boot()
        self.add_template(self.source_api, 9101, "current")
        with mock.patch.object(self.replicator, "restore", side_effect=KeyboardInterrupt), mock.patch.object(self.replicator, "delete_dump"), \
                self.assertRaises(KeyboardInterrupt):
            self.replicator.replicate(["debian-13"])
        self.assertEqual(len(self.shared), 1)
        self.source_api.time += 7 * 3600
        [outcome] = self.replicator.replicate(["debian-13"])
        self.assertEqual(outcome.result, "promoted", outcome.detail)
        self.assertEqual(self.shared, {})

    def test_no_dump_that_could_be_somebody_elses_is_removed(self):
        self.boot()
        self.add_template(self.source_api, 9101, "current")
        other = self.config.image("rocky-9")["vmid_slot"] * 10 + self.source_target.vmid_block.start
        kept = [self.leftover("by-hand", note=""), self.leftover("another-target", note=self.replicator.note.replace("node02", "node03")),
                self.leftover("like-ours", note=self.replicator.note + " no"), self.leftover("another-image", vmid=other), self.leftover("a-machine", vmid=101),
                self.leftover("at-work", hours=5), self.leftover("no-age", ctime=None)]
        [outcome] = self.replicator.replicate(["debian-13"])
        self.assertEqual(outcome.result, "promoted", outcome.detail)
        self.assertEqual(sorted(self.shared), sorted(kept))
        self.assertIn("at-work.vma.zst: not older than 6h, so another run may be at work", "\n".join(self.logs))

    def left_after(self, *names):
        """Copies once, and says which of the dumps are still there."""
        [outcome] = self.replicator.replicate(["debian-13"], force=True)
        self.assertEqual(outcome.result, "promoted", outcome.detail)
        return [name for name in names if name in self.shared]

    def test_a_note_that_somebody_added_to_keeps_the_dump(self):
        """The list shows the first line only, so it looks like ours there."""
        self.boot()
        self.add_template(self.source_api, 9101, "current")
        kept = [self.leftover("line", note=self.replicator.note + "\nKEEP"), self.leftover("blank", note=self.replicator.note + "\n\nKEEP")]
        ours = self.leftover("ours", note=self.replicator.note + "\n")
        self.assertEqual(self.left_after(*kept, ours), kept)
        self.assertIn("blank.vma.zst: somebody wrote more into its note", "\n".join(self.logs))
        unread = self.leftover("unread")
        self.source_api.fail_on = r"^GET .*unread"
        self.assertEqual(self.left_after(unread), [unread])
        self.assertIn("unread.vma.zst: its note can't be read", "\n".join(self.logs))

    def test_the_nodes_clock_counts_and_not_this_machines(self):
        self.boot()
        self.add_template(self.source_api, 9101, "current")
        at_work = self.leftover("at-work", hours=1)
        self.service.now = self.replicator.now = lambda: 1765400000 + 6 * 3600  # this machine is six hours ahead
        self.assertEqual(self.left_after(at_work), [at_work])
        old = self.leftover("old", hours=700)
        self.source_api.fail_on = r"^GET /nodes/node01/time"
        self.assertEqual(self.left_after(at_work, old), [at_work, old])
        self.assertIn("leaving 2 dump(s) of a broken-off run: the time on node01 is unknown", "\n".join(self.logs))

    def test_a_dump_is_never_stale_before_three_hours(self):
        self.boot()
        self.add_template(self.source_api, 9101, "current")
        young, old = self.leftover("young", hours=2.9), self.leftover("old", hours=3.1)
        self.target.stale_vm_hours = 0.1
        self.assertEqual(self.left_after(young, old), [young])
        self.assertIn("young.vma.zst: not older than 3h", "\n".join(self.logs))

    def test_a_protected_dump_is_not_even_tried(self):
        self.boot()
        self.add_template(self.source_api, 9101, "current")
        protected = self.leftover("protected", protected=1)
        self.assertEqual(self.left_after(protected), [protected])
        self.assertFalse([path for path in self.source_api.paths("DELETE") if "protected" in path])
        self.assertIn("protected.vma.zst: it is protected", "\n".join(self.logs))

    def test_a_leftover_that_cannot_be_removed_stops_nothing(self):
        self.boot()
        self.add_template(self.source_api, 9101, "current")
        left = self.leftover("stuck")
        self.source_api.fail_on = "^DELETE .*stuck"
        [outcome] = self.replicator.replicate(["debian-13"])
        self.assertEqual(outcome.result, "promoted", outcome.detail)
        self.assertEqual(list(self.shared), [left])
        self.assertIn("WARNING: could not delete dump", "\n".join(self.logs))

    def test_resume_boot_checks_an_existing_candidate_without_a_new_dump(self):
        self.boot()
        self.add_template(self.source_api, 9101, "current")
        self.add_template(self.api, 9203, "candidate")
        [outcome] = self.replicator.replicate(["debian-13"])
        self.assertEqual((outcome.result, outcome.vmid), ("promoted", 9203))
        self.assertFalse([c for c in self.source_api.calls if c[1].endswith("/vzdump")])

    def test_no_promote_leaves_the_copy_tested(self):
        self.boot()
        self.add_template(self.source_api, 9101, "current")
        [outcome] = self.replicator.replicate(["debian-13"], promote=False)
        self.assertEqual(outcome.result, "tested")
        self.assertEqual(ci.lifecycle_of(self.api.tags(outcome.vmid)), "tested")

    def test_derived_image_points_at_the_target_base(self):
        self.boot()
        self.target.images = ["debian-13", "pve-9"]
        self.add_template(self.source_api, 9101, "current")
        self.add_template(self.source_api, 9131, "current", image_id="pve-9", digest="99" * 64, base=9101)
        outcomes = self.replicator.replicate()
        self.assertEqual([o.result for o in outcomes], ["promoted", "promoted"], [o.detail for o in outcomes])
        derived = self.api.tags(outcomes[1].vmid)
        self.assertEqual(outcomes[0].vmid, 9200)
        self.assertIn("base-9200", derived)
        self.assertNotIn("base-9101", derived)
        self.assertIn("from-node01-9131", derived)

    def test_derived_image_is_blocked_when_the_target_base_differs(self):
        self.target.images = ["debian-13", "pve-9"]
        self.add_template(self.source_api, 9101, "current")
        self.add_template(self.source_api, 9131, "current", image_id="pve-9", digest="99" * 64, base=9100)
        tags, description = template_config("debian-13", 9200, "current")
        self.api.add_vm(9200, "tmpl-debian-13", tags + [origin_tag("node01", 9101)], template=True,
                        description=description)
        [_, derived] = self.replicator.plan()
        self.assertEqual(derived.action, "blocked")
        self.assertIn("base 9100", derived.reason)

    def test_replicator_requires_a_matching_source(self):
        with self.assertRaisesRegex(ValueError, "not a replicated target"):
            Replicator(self.service, self.source)


class EndingsTests(unittest.TestCase):
    def test_a_signal_during_the_request_waits_for_the_tasks_name(self):
        """The task has started then, so it has to be known."""
        waited = []

        class Api:
            def request(self, *arguments):
                os.kill(os.getpid(), signal.SIGTERM)
                return "UPID:known"

            def wait_task(self, node, upid, timeout=0):
                waited.append(upid)
        with endings_as_interrupts(), self.assertRaises(Cut) as cut:
            run_to_end(Api(), "POST", "node", "/x", log=lambda text: None)
        self.assertTrue(cut.exception.done)
        self.assertEqual(waited, ["UPID:known"])

    def test_a_task_that_fails_or_whose_end_is_unknown(self):
        class Api:
            def __init__(self, then):
                self.answers = [KeyboardInterrupt(), then]

            def request(self, *arguments):
                return "UPID:x"

            def wait_task(self, node, upid, timeout=0):
                raise self.answers.pop(0)
        for then, expected in ((TaskError("task ended with 'job errors'"), Cut), (TaskError("task still running after 900s"), Abandoned), (OSError("no way there"), Abandoned)):
            with self.subTest(then=then), self.assertRaises(expected) as caught:
                run_to_end(Api(then), "POST", "node", "/x", log=lambda text: None)
            if expected is Cut:
                self.assertFalse(caught.exception.done)


class RehearsalTests(unittest.TestCase):
    """core#90: the copy inside the sandbox host, beside what other people have there."""

    def setUp(self):
        config = Config(ROOT, CONFIG)
        self.target = config.target("sandbox")
        self.api = FakePve(self.target.node)
        tags, description = template_config("debian-13", 9005, "current")
        self.api.add_vm(9005, "tmpl-debian-13-20261209-cdcdcdcd", tags, template=True, description=description)
        self.api.add_vm(9004, "tmpl-debian-13-20261201-cdcdcdcd", template_config("debian-13", 9004, "retired")[0], template=True)
        self.api.add_vm(6000, "sbx-web", ["sandbox", "img-debian-13"], status="running")
        self.api.backups["local:backup/by-hand.vma.zst"] = {"owner": 9005, "vm": {}, "notes": "mine", "ctime": 1765400000}
        self.logs: list[str] = []
        source = TemplateService(self.api, self.target, config, log=self.logs.append)
        self.rehearsal = Rehearsal(source, log=self.logs.append, sleep=lambda s: None, now=lambda: 1765400000)
        self.before = self.state()

    def state(self):
        return ({vmid: (vm["template"], vm["status"], dict(vm["config"])) for vmid, vm in self.api.vms.items()}, set(self.api.backups))

    def test_it_copies_checks_and_leaves_everything_as_it_was(self):
        self.assertEqual(self.rehearsal.problems("debian-13"), [])
        outcome = self.rehearsal.run("debian-13")
        self.assertEqual((outcome.result, outcome.vmid), ("tested", 9900))
        self.assertEqual(self.rehearsal.leftovers(), [])
        self.assertEqual(self.state(), self.before)
        text = "\n".join(self.logs)
        for part in ("dumping", "restoring", "as clone 8900", "guest agent answered", "deleted dump"):
            self.assertIn(part, text)

    def test_no_second_template_is_ever_current(self):
        tags_given = []
        original = self.api._config

        def config(params, vmid):
            tags_given.append((vmid, params.get("tags", "")))
            return original(params, vmid)
        self.api._config = config
        self.rehearsal.run("debian-13")
        self.assertTrue(tags_given)
        self.assertFalse([given for given in tags_given if "current" in given[1].split(";")])
        self.assertEqual({vmid for vmid, _ in tags_given}, {9900, 8900})

    def test_what_fails_is_removed_too(self):
        for step in (r"POST .*/qemu$", r"POST .*/9900/config", r"POST .*/8900/status/start"):
            with self.subTest(step=step):
                self.api.fail_on = step
                outcome = self.rehearsal.run("debian-13")
                self.api.fail_on = None
                self.assertIn(outcome.result, ("copy failed", "test failed"))
                self.assertEqual(self.state(), self.before)

    def test_a_task_that_goes_on_after_ctrl_c_is_waited_for_and_leaves_nothing(self):
        for step in (r"POST .*/vzdump", r"POST .*/qemu$", r"POST .*/clone", r"DELETE .*/8900", r"DELETE .*/content/", r"DELETE .*/9900"):
            with self.subTest(step=step):
                self.logs.clear()
                slow = GoesOn(self.api, step)
                with self.assertRaises(Cut):
                    self.with_api(slow).run("debian-13")
                self.assertTrue(slow.finished, "the task was never cut")
                self.assertEqual(self.state(), self.before)
                self.assertEqual(self.rehearsal.leftovers(), [])
                self.assertIn("goes on, so this waits", "\n".join(self.logs))

    def test_a_second_ctrl_c_leaves_it_and_one_command_removes_it(self):
        logs = []
        self.rehearsal.log = self.rehearsal.replicator.log = logs.append
        for step, left in ((r"POST .*/vzdump", "dump"), (r"POST .*/qemu$", "VM 9900"), (r"POST .*/clone", "VM 8900")):
            with self.subTest(step=step):
                slow = GoesOn(self.api, step, cuts=2)
                with self.assertRaises(Abandoned):
                    self.with_api(slow).run("debian-13")
                self.assertNotIn("template-prune", "\n".join(logs))  # it doesn't know a rehearsal's target
                slow.finish()  # on the node, after this program has ended
                self.assertIn(left, ", ".join(self.rehearsal.leftovers()))
                [problem] = self.rehearsal.problems("debian-13")
                self.assertIn("make template-replicate TEMPLATE_TARGET=sandbox TEMPLATE_ARGS='--rehearse --remove-left'", problem)
                self.assertEqual(self.rehearsal.at_work(), "")
                self.rehearsal.clean()
                self.assertEqual(self.state(), self.before)

    def test_what_is_left_is_not_removed_while_somebody_may_be_at_work(self):
        self.api.active_tasks = [{"type": "vzdump", "id": "9005"}]
        self.assertIn("vzdump 9005", self.rehearsal.at_work())
        self.api.active_tasks = [{"type": "vncproxy", "id": "9005"}]
        self.assertEqual(self.rehearsal.at_work(), "")
        self.api.add_vm(8900, "test-tmpl-debian-13-20261209-cdcdcdcd", ["template-test"], status="running")
        self.assertIn("(8900) was started less than 15 minutes ago", self.rehearsal.at_work())

    def test_no_other_command_of_the_sandbox_sees_the_copy(self):
        """Also while it still has its source's tags, right after the restore."""
        for lifecycle in ("current", "tested"):
            self.api.add_vm(9900, "tmpl-debian-13-20261209-cdcdcdcd", template_config("debian-13", 9900, lifecycle)[0], template=True)
            service = self.rehearsal.source
            self.assertEqual(service.current("debian-13").vmid, 9005)
            self.assertEqual(service.promotion_plan(["debian-13"]), [])
            self.assertEqual({t.vmid for t in service.templates()}, {9004, 9005})
            self.assertEqual(SandboxService(self.api, self.target, service.config).template_for("debian-13")[0], 9005)

    def with_api(self, api):
        source = TemplateService(api, self.target, self.rehearsal.source.config, log=self.logs.append)
        return Rehearsal(source, log=self.logs.append, sleep=lambda s: None, now=lambda: 1765400000)

    def test_ctrl_c_leaves_nothing(self):
        with mock.patch.object(self.rehearsal.replicator, "boot_check", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.rehearsal.run("debian-13")
        self.assertEqual(self.state(), self.before)

    def test_it_does_not_start_beside_another_one_or_without_room(self):
        self.api.storage_status = {"content": "images,iso", "avail": 1024 ** 3}
        problems = "; ".join(self.rehearsal.problems("debian-13"))
        self.assertIn("takes no backups", problems)
        self.assertIn("has 1 GiB free", problems)
        self.api.add_vm(9900, "tmpl-debian-13-20261209-cdcdcdcd", template_config("debian-13", 9900, "tested")[0], template=True)
        self.assertIn("another rehearsal is at work", "; ".join(self.rehearsal.problems("debian-13")))
        self.assertEqual([call for call in self.api.calls if call[0] != "GET"], [])

    def test_it_does_not_start_while_another_template_command_is_at_work(self):
        for vmid, name, tags in ((9013, "tmpl-rocky-9-20261210-abababab", ["building"]), (8005, "test-tmpl-debian-13-20261209-cdcdcdcd", ["template-test", "img-debian-13"])):
            with self.subTest(vmid=vmid):
                self.api.add_vm(vmid, name, tags, status="running")
                self.assertIn(f"another run is probably at work: {'build VM' if vmid > 9000 else 'test clone'} {name} ({vmid}", "; ".join(self.rehearsal.problems("debian-13")))
                del self.api.vms[vmid]
        self.assertEqual(self.rehearsal.problems("debian-13"), [])

    def test_no_real_target_has_its_numbers_and_none_may_rehearse(self):
        for folder in (CONFIG, configuration.CONFIG):
            for name, raw in yaml.safe_load((folder / "metadata/config/private/proxmox-templates.yaml").read_text())["targets"].items():
                self.assertNotIn(raw["vmid_block"]["start"], self.rehearsal.target.target.vmid_block, name)
        node = Config(ROOT, CONFIG).target("node01")
        with self.assertRaisesRegex(ValueError, "in the sandbox only"):
            Rehearsal(TemplateService(self.api, node, Config(ROOT, CONFIG)))


class CliTests(unittest.TestCase):
    def test_a_rehearsal_is_for_the_sandbox_and_one_image(self):
        for argv in (["replicate", "--target", "node02", "--image", "debian-13"], ["replicate", "--target", "sandbox"],
                     ["refresh", "--target", "sandbox", "--image", "debian-13"]):
            code, _, err = self.run_cli([*argv, "--rehearse"])
            self.assertEqual(code, 2)
            self.assertIn("--rehearse goes with replicate", err)
        for argv, said in ((["replicate", "--target", "sandbox", "--image", "debian-13", "--rehearse", "--remove-left"], "none with --remove-left"),
                           (["prune", "--target", "sandbox", "--remove-left"], "--remove-left goes with --rehearse")):
            code, _, err = self.run_cli(argv)
            self.assertEqual(code, 2)
            self.assertIn(said, err)

    def test_what_is_left_is_said_after_ctrl_c_too(self):
        cli = self.cli()
        rehearsal = mock.Mock(**{"problems.return_value": [], "run.side_effect": KeyboardInterrupt, "leftovers.return_value": ["VM 9900 tmpl"]})
        cli.Rehearsal = lambda service, log: rehearsal
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(KeyboardInterrupt):
            cli.rehearse(mock.Mock(image=["debian-13"], remove_left=False, dry_run=False), mock.Mock(pending=[]), None)
        self.assertIn("left behind: VM 9900 tmpl", out.getvalue())
        self.assertIn("--rehearse --remove-left", out.getvalue())

    def cli(self):
        loader = importlib.machinery.SourceFileLoader("pve_template_cli", str(ROOT / "scripts/pve-template"))
        spec = importlib.util.spec_from_loader("pve_template_cli", loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        module.Config = lambda: Config(ROOT, CONFIG)
        return module

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = self.cli().main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_from_must_match_the_configured_source(self):
        code, _, err = self.run_cli(["replicate", "--from", "sandbox", "--target", "node02"])
        self.assertEqual(code, 2)
        self.assertIn("replicates from node01, not sandbox", err)

    def test_replicate_refuses_a_building_target_and_build_refuses_a_replica(self):
        cli = self.cli()
        with mock.patch.object(cli, "api_for"):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(cli.main(["replicate", "--target", "node01"]), 2)
                self.assertEqual(cli.main(["build", "--target", "node03"]), 2)
        self.assertIn("builds its own templates", err.getvalue())
        self.assertIn("never builds; use replicate", err.getvalue())

    def test_plan_on_a_replica_previews_replication(self):
        cli = self.cli()
        shared: dict = {}
        apis = {"node01": FakePve("node01", shared), "node02": FakePve("node02", shared)}
        images = (("debian-13", 9101), ("rocky-9", 9111), ("ubuntu-24.04", 9131))
        for image_id, vmid in images:
            tags, description = template_config(image_id, vmid, "current")
            apis["node01"].add_vm(vmid, f"tmpl-{image_id}", tags, template=True, description=description)
        with mock.patch.object(cli, "api_for", side_effect=lambda target: apis[target.name]):
            out = io.StringIO()
            with redirect_stdout(out):
                code = cli.main(["plan", "--target", "node02"])
        self.assertEqual(code, 0)
        for image_id, _ in images:
            self.assertIn(f"replicate {image_id}", out.getvalue())
        self.assertEqual(apis["node02"].paths("POST"), [])


if __name__ == "__main__":
    unittest.main()
