import datetime as dt
from pathlib import Path
import copy
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import cloud_images as ci  # noqa: E402
from proxmox_config import Config  # noqa: E402
from pve_fake import FakePve  # noqa: E402
from pve_templates import AnsibleProvisioner, PlanItem, TemplateService  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
# The tests' own invented configuration (tests/config), never this installation's.
CONFIG = ROOT / "tests/config"
DIGEST = "ab" * 64


import configuration  # noqa: E402  (the configuration the tests are given)

# The targets here reach live systems: run them on a live copy, with fakes only.
def setUpModule():
    configuration.live_copy()


class FakeProvisioner:
    def __init__(self, fail=False, fail_test=False):
        self.runs = []
        self.fail = fail
        self.fail_test = fail_test

    def keypair(self, directory):
        key = directory / "build_key"
        key.write_text("private")
        return key, "ssh-ed25519 AAAABUILD pve-template-build"

    def provision(self, address, user, host_key, private_key, extra_vars, playbooks):
        self.runs.append({"address": address, "user": user, "host_key": host_key, "vars": extra_vars,
                          "playbooks": [p.name for p in playbooks]})
        if self.fail:
            raise RuntimeError("provisioning failed")
        if self.fail_test and "test-cloud-template.yml" in [p.name for p in playbooks]:
            raise RuntimeError("smoke test failed")


def resolver(image):
    return ci.Resolved(image["id"], "20251117-2299", f"https://example.invalid/{image['id']}.qcow2", "sha512",
                       DIGEST, "qcow2", "unsigned", "https://example.invalid/SHA512SUMS")


class TemplateServiceTests(unittest.TestCase):
    def setUp(self):
        self.config = Config(ROOT, CONFIG)
        self.target = self.config.target("node01")
        self.target.build_network.addresses = ["192.0.2.200/24", "192.0.2.201/24"]
        self.api = FakePve(self.target.node)
        self.api.add_vm(100, "unrelated", status="running", ipconfig0="ip=192.0.2.200/24")
        self.provisioner = FakeProvisioner()
        self.service = TemplateService(self.api, self.target, self.config, provisioner=self.provisioner,
                                       resolver=resolver, today=lambda: dt.date(2026, 12, 8), log=lambda m: None,
                                       sleep=lambda s: None)

    def build(self, image_id="debian-13"):
        [item] = self.service.plan([image_id])
        self.assertEqual(item.action, "build")
        return self.service.build(item)

    def test_build_creates_tagged_candidate_from_config(self):
        template = self.build()
        block = self.target.vmid_block
        self.assertEqual(template.vmid, block.start)
        vm = self.api.vms[template.vmid]
        self.assertTrue(vm["template"])
        self.assertEqual(self.api.tags(template.vmid), set(ci.template_tags(
            self.config.image("debian-13"), "20251117-2299", DIGEST, dt.date(2026, 12, 8), "candidate",
            login="deploy")))
        self.assertIn("login-deploy", self.api.tags(template.vmid))
        config = vm["config"]
        self.assertTrue(config["scsi0"].startswith(f"{self.target.template_storage}:0,import-from="
                                                   f"{self.target.image_cache_storage}:import/debian-13-"))
        self.assertEqual(config["pool"], self.target.template_pool)
        self.assertNotIn("ipconfig0", config)
        self.assertNotIn("sshkeys", config)
        # The build's own login is not left on the template for its clones.
        self.assertNotIn("ciuser", config)
        self.assertIn(DIGEST, config["description"])
        # .200 is used by another VM in the block? No: VMID 100 is outside the block, so .200 is free.
        self.assertEqual(self.provisioner.runs[0]["address"], "192.0.2.200/24")
        self.assertEqual(self.provisioner.runs[0]["user"], "debian")
        self.assertEqual(self.provisioner.runs[0]["host_key"], "ssh-ed25519 AAAAFAKEKEY0")
        self.assertEqual(self.provisioner.runs[0]["vars"]["template_provision_package_manager"], "apt")
        self.assertEqual(self.provisioner.runs[0]["vars"]["template_provision_login_user"], "deploy")
        # The build VM logs in as the image's user, also on a base that already has the login baked in.
        built = [c[2] for c in self.api.calls if c[1].endswith("/qemu") and c[2].get("vmid") == template.vmid]
        self.assertEqual(built[-1]["ciuser"], "debian")

    def test_vmids_follow_node_image_generation(self):
        block = self.target.vmid_block
        first = self.build()
        self.assertEqual(first.vmid, block.start)
        [forced] = self.service.plan(["debian-13"], force=True)
        second = self.service.build(forced)
        self.assertEqual(second.vmid, block.start + 1)
        rocky = self.build("rocky-9")
        self.assertEqual(rocky.vmid, block.start + 10 * self.config.image("rocky-9")["vmid_slot"])
        self.service.test("debian-13", vmid=second.vmid)
        clone = self.target.test_vmid_block.start + 1
        self.assertTrue(any(p.endswith(f"/qemu/{second.vmid}/clone") for p in self.api.paths("POST")))
        self.assertTrue(any(c[2].get("newid") == clone for c in self.api.calls if c[1].endswith("/clone")))

    def test_test_clone_logs_in_as_the_baked_login_without_ciuser(self):
        self.build()
        self.service.test("debian-13")
        run = self.provisioner.runs[-1]
        self.assertEqual(run["user"], "deploy")
        self.assertEqual(run["vars"]["template_test_login_user"], "deploy")
        self.assertEqual(run["vars"]["template_test_absent_users"], ["debian"])
        configs = [c[2] for c in self.api.calls if c[1].endswith("/config") and "template-test" in str(c[2].get("tags"))]
        self.assertNotIn("ciuser", configs[-1])
        # The build itself still connects as the image's default user.
        self.assertEqual(self.provisioner.runs[0]["user"], "debian")
        self.assertEqual(self.provisioner.runs[0]["vars"]["template_provision_build_user"], "debian")

    def test_a_template_built_before_logins_were_baked_in_is_not_tested(self):
        template = self.build()
        self.api.vms[template.vmid]["config"]["tags"] = ";".join(
            sorted(t for t in self.api.tags(template.vmid) if not t.startswith("login-")))
        with self.assertRaisesRegex(RuntimeError, "no login- tag"):
            self.service.test("debian-13")

    def test_image_is_downloaded_once_and_rebuild_is_skipped(self):
        self.build()
        [item] = self.service.plan(["debian-13"])
        self.assertEqual(item.action, "skip")
        downloads = [p for p in self.api.paths("POST") if p.endswith("download-url")]
        self.assertEqual(len(downloads), 1)
        [forced] = self.service.plan(["debian-13"], force=True)
        self.service.build(forced)
        downloads = [p for p in self.api.paths("POST") if p.endswith("download-url")]
        self.assertEqual(len(downloads), 1)

    def test_failed_build_is_destroyed(self):
        self.service.provisioner = FakeProvisioner(fail=True)
        [item] = self.service.plan(["debian-13"])
        with self.assertRaises(RuntimeError):
            self.service.build(item)
        self.assertEqual(set(self.api.vms), {100})

    def test_failed_build_logs_guest_diagnostics_first(self):
        messages = []
        self.service.log = messages.append
        self.service.provisioner = FakeProvisioner(fail=True)
        vmid = self.target.vmid_block.start
        self.api.files[(vmid, "/run/cloud-init/status.json")] = '{"v1": {"stage": "modules-final"}}\n'
        [item] = self.service.plan(["debian-13"])
        with self.assertRaises(RuntimeError):
            self.service.build(item)
        joined = "\n".join(messages)
        self.assertIn('"stage": "modules-final"', joined)
        for path in ("/run/udev/data/n2", "/proc/net/dev", "/var/log/kern.log"):  # how the interface got its name
            self.assertIn(path, joined)
        self.assertLess(joined.index("diagnostics:"), joined.index("destroying"))

    def test_image_not_on_target_is_blocked(self):
        self.target.images = [i for i in self.target.images if i != "ubuntu-24.04"]
        [item] = self.service.plan(["ubuntu-24.04"])
        self.assertEqual(item.action, "blocked")

    def test_derived_image_needs_tested_or_current_base(self):
        [item] = self.service.plan(["pve-9"])
        self.assertEqual(item.action, "blocked")
        base = self.build()
        [item] = self.service.plan(["pve-9"])
        self.assertEqual(item.action, "blocked")  # an untested base is not enough
        self.service.test("debian-13")
        [item] = self.service.plan(["pve-9"])
        self.assertEqual(item.action, "build")
        self.assertEqual(item.base.vmid, base.vmid)
        derived = self.service.build(item)
        self.assertEqual(self.provisioner.runs[-1]["playbooks"], ["build-pve-template.yml", "build-cloud-template.yml"])
        self.assertEqual(self.api.vms[derived.vmid]["config"]["cpu"], "host")
        self.assertIn(f"base-{base.vmid}", self.api.tags(derived.vmid))
        [again] = self.service.plan(["pve-9"])
        self.assertEqual(again.action, "skip")

    def test_the_plan_names_the_template_in_use_not_a_failed_one(self):
        failed = self.build()
        self.service._record_test(failed, "failed", "no address")
        self.assertIn(f"({failed.vmid}, failed) already built", self.service.plan(["debian-13"])[0].reason)
        [outcome] = self.service.refresh(["debian-13"], force=True)
        self.assertEqual(outcome.result, "promoted")
        self.assertIn(f"({outcome.vmid}, current) already built", self.service.plan(["debian-13"])[0].reason)
        [forced] = self.service.plan(["debian-13"], force=True)
        self.service.build(forced)  # a newer candidate beside it
        self.assertIn(f"({outcome.vmid}, current) already built", self.service.plan(["debian-13"])[0].reason)

    # Disk size ----------------------------------------------------------------

    def disk(self, vmid):
        return self.api.vms[vmid]["config"]["scsi0"].rpartition("size=")[2]

    def set_disk(self, vmid, size):
        config = self.api.vms[vmid]["config"]
        config["scsi0"] = config["scsi0"].rpartition("size=")[0] + f"size={size}"

    def test_every_image_gets_the_same_16_gib_disk(self):
        sizes = {i: self.config.image(i)["defaults"]["disk_gib"]
                 for i in ("debian-13", "rocky-9", "pve-9", "ubuntu-24.04")}
        self.assertEqual(set(sizes.values()), {16}, sizes)
        self.assertEqual(self.disk(self.build().vmid), "16G")

    def test_a_changed_disk_size_is_built_again_without_force_and_only_once(self):
        first = self.refresh_all(promote=True)
        for outcome in first.values():
            self.set_disk(outcome.vmid, "20G")  # as built before the catalog changed
        [base] = self.service.plan(["debian-13"])
        self.assertEqual(base.action, "build")
        self.assertIn("the disk changes to 16 GiB", base.reason)
        second = self.refresh_all(promote=True)
        self.assertEqual({o.result for o in second.values()}, {"promoted"})
        for image_id, outcome in second.items():
            self.assertNotEqual(outcome.vmid, first[image_id].vmid)
            self.assertEqual(self.disk(outcome.vmid), "16G")
        self.assertEqual(self.service.current("pve-9").base_vmid, second["debian-13"].vmid)
        third = self.refresh_all(promote=True)
        self.assertEqual({o.result for o in third.values()}, {"up to date"})

    def test_the_same_size_in_another_unit_is_not_built_again(self):
        template = self.build()
        self.set_disk(template.vmid, "16384M")
        self.assertEqual(self.service.plan(["debian-13"])[0].action, "skip")

    def test_an_unknown_disk_size_counts_as_right(self):
        template = self.build()
        self.api.vms[template.vmid]["config"]["scsi0"] = "local:vm-disk"
        self.assertEqual(self.service.plan(["debian-13"])[0].action, "skip")

    def test_a_derived_image_waits_for_a_base_that_is_not_too_large(self):
        base = self.build()
        self.service.test("debian-13")
        self.set_disk(base.vmid, "20G")
        [item] = self.service.plan(["pve-9"])
        self.assertEqual(item.action, "blocked")
        self.assertIn("rebuild debian-13 first", item.reason)

    def test_an_image_larger_than_the_catalog_size_fails_and_is_destroyed(self):
        self.config.image("debian-13")["defaults"]["disk_gib"] = 2  # the fake's image has 3 GiB
        [item] = self.service.plan(["debian-13"])
        with self.assertRaisesRegex(RuntimeError, "needs 3 GiB, more than the catalog's"):
            self.service.build(item)
        self.assertEqual(set(self.api.vms), {100})

    # Refresh, batch promote, rollback, prune ---------------------------------

    def refresh_all(self, promote=False):
        self.target.images = ["pve-9", "debian-13"]  # deliberately derived first
        return {o.image_id: o for o in self.service.refresh(promote=promote)}

    def test_refresh_promotes_what_passes_and_keeps_one_rollback(self):
        self.target.retention = 1
        first = self.refresh_all(promote=True)
        self.assertEqual({o.result for o in first.values()}, {"promoted"})
        self.assertEqual(self.service.current("pve-9").base_vmid, first["debian-13"].vmid)
        self.service.today = lambda: dt.date(2026, 12, 9)
        # A new vendor image: the base and everything derived from it refresh.
        self.service.resolver = lambda image: ci.Resolved(image["id"], "20261209-1", "https://example.invalid/new",
                                                          "sha512", "cd" * 64, "qcow2", "unsigned",
                                                          "https://example.invalid/SHA512SUMS")
        second = self.refresh_all(promote=True)
        self.assertEqual(second["debian-13"].result, "promoted")
        self.assertEqual(second["pve-9"].result, "promoted")  # rebuilt on the new base
        self.assertEqual(self.service.current("pve-9").base_vmid, second["debian-13"].vmid)
        self.assertEqual([t.vmid for t in self.service.find("debian-13", "retired")], [first["debian-13"].vmid])
        self.service.prune("debian-13")
        self.service.prune("pve-9")
        self.assertEqual(len(self.service.find("pve-9", "retired")), 1)
        self.service.rollback("pve-9")
        self.assertEqual(self.service.current("pve-9").vmid, first["pve-9"].vmid)

    def test_refresh_builds_and_tests_base_then_derived(self):
        outcomes = self.refresh_all()
        self.assertEqual(outcomes["debian-13"].result, "tested")
        self.assertEqual(outcomes["pve-9"].result, "tested")
        derived = self.api.tags(outcomes["pve-9"].vmid)
        self.assertIn(f"base-{outcomes['debian-13'].vmid}", derived)
        again = self.refresh_all()
        self.assertEqual({o.result for o in again.values()}, {"up to date"})

    def test_refresh_marks_a_failed_test_and_continues(self):
        self.provisioner.fail_test = True
        outcomes = self.refresh_all()
        self.assertEqual(outcomes["debian-13"].result, "test failed")
        self.assertIn("failed", self.api.tags(outcomes["debian-13"].vmid))
        self.assertEqual(outcomes["pve-9"].result, "blocked")  # no tested base to build on
        self.assertEqual(self.service.find("debian-13", "candidate"), [])

    def test_batch_promote_moves_base_and_derived_together(self):
        outcomes = self.refresh_all()
        pending = self.service.promote_all(dry_run=True)
        self.assertEqual([(p.image_id, p.blocked) for p in pending], [("debian-13", False), ("pve-9", False)])
        self.assertIsNone(self.service.current("debian-13"))
        with self.assertRaisesRegex(RuntimeError, "promote both together"):
            self.service.promote("pve-9")
        self.service.promote_all()
        self.assertEqual(self.service.current("debian-13").vmid, outcomes["debian-13"].vmid)
        self.assertEqual(self.service.current("pve-9").vmid, outcomes["pve-9"].vmid)
        self.assertEqual(self.service.promote_all(dry_run=True), [])

    def test_batch_promote_blocks_derived_without_its_base(self):
        self.refresh_all()
        pending = self.service.promote_all(["pve-9"], dry_run=True)
        self.assertEqual(len(pending), 1)
        self.assertTrue(pending[0].blocked)

    def test_promote_reads_the_base_of_templates_built_before_base_tags(self):
        outcomes = self.refresh_all()
        derived = outcomes["pve-9"].vmid
        config = self.api.vms[derived]["config"]
        config["tags"] = ";".join(t for t in config["tags"].split(";") if not t.startswith("base-"))
        self.assertIn(f"- base: ", config["description"])
        self.assertEqual(self.service.base_of(self.service.find("pve-9", "tested")[0]), outcomes["debian-13"].vmid)
        self.assertFalse(any(p.blocked for p in self.service.promote_all(dry_run=True)))

    def test_rollback_restores_the_previous_template(self):
        first, second = self.two_generations()
        self.service.promote("debian-13", vmid=second)
        self.service.rollback("debian-13")
        self.assertEqual(self.service.current("debian-13").vmid, first)
        self.assertIn("failed", self.api.tags(second))
        self.assertEqual([t.vmid for t in self.service.prune("debian-13")], [second])

    def two_generations(self):
        """An older template that is current, and a newer one that is tested."""
        first = self.build()
        self.service.test("debian-13")
        self.service.promote("debian-13")
        self.service.today = lambda: dt.date(2026, 12, 9)
        [item] = self.service.plan(["debian-13"], force=True)
        second = self.service.build(item)
        self.service.test("debian-13", vmid=second.vmid)
        return first.vmid, second.vmid

    def killed_after_one_request(self, call):
        """Runs it until the first template has its new tag; the second request never goes out, and nothing after it runs."""
        steps = iter([self.service._set_lifecycle, mock.Mock(side_effect=KeyboardInterrupt)])
        with mock.patch.object(self.service, "_set_lifecycle", lambda *args: next(steps)(*args)), self.assertRaises(KeyboardInterrupt):
            call()

    def lifecycles(self, *vmids):
        return [ci.lifecycle_of(self.api.tags(vmid)) for vmid in vmids]

    def test_a_promotion_killed_halfway_is_ended_by_the_command_in_the_message(self):
        first, second = self.two_generations()
        self.killed_after_one_request(lambda: self.service.promote("debian-13", vmid=second))
        self.assertEqual(self.lifecycles(first, second), ["current", "current"])
        for command in (self.service.promote_all, lambda: self.service.prune("debian-13"), lambda: self.service.rollback("debian-13")):
            with self.assertRaisesRegex(RuntimeError, "A promotion was broken off") as stopped:
                command()
        self.assertEqual(self.lifecycles(first, second), ["current", "current"])
        self.assertIn(f"make template-promote TEMPLATE_TARGET={self.target.name} TEMPLATE_IMAGE=debian-13 "
                      f"TEMPLATE_ARGS='--vmid {second}'", str(stopped.exception))
        self.service.promote("debian-13", vmid=second)
        self.assertEqual(self.lifecycles(first, second), ["retired", "current"])
        self.service.rollback("debian-13")  # the way back is there as after any promotion
        self.assertEqual(self.lifecycles(first, second), ["current", "failed"])

    def test_two_current_ones_keep_the_older_one_when_a_person_names_it(self):
        first, second = self.two_generations()
        self.killed_after_one_request(lambda: self.service.promote("debian-13", vmid=second))
        self.service.promote("debian-13", vmid=first)
        # Not retired: a later rollback would take the newest retired one, and so the one that was turned down.
        self.assertEqual(self.lifecycles(first, second), ["current", "failed"])

    def test_a_rollback_killed_halfway_is_ended_by_the_command_in_the_message(self):
        first, second = self.two_generations()
        self.service.promote("debian-13", vmid=second)
        self.killed_after_one_request(lambda: self.service.rollback("debian-13"))
        self.assertEqual(self.lifecycles(first, second), ["retired", "failed"])
        with self.assertRaisesRegex(RuntimeError, "a rollback was broken off; make template-rollback "
                                                  f"TEMPLATE_TARGET={self.target.name} TEMPLATE_IMAGE=debian-13 ends it"):
            self.service.promote_all()
        self.service.rollback("debian-13")
        self.assertEqual(self.lifecycles(first, second), ["current", "failed"])

    def test_prune_removes_failed_superseded_and_stale(self):
        old = self.build()
        self.service.today = lambda: dt.date(2026, 12, 9)
        [item] = self.service.plan(["debian-13"], force=True)
        new = self.service.build(item)
        self.service.test("debian-13", vmid=new.vmid)
        self.service.promote("debian-13", vmid=new.vmid)
        self.assertIn("candidate", self.api.tags(old.vmid))
        self.service.now = lambda: 1_800_000_000
        test_block = self.target.test_vmid_block
        self.api.add_vm(test_block.start, "test-leftover", tags=("template-test",), meta="ctime=1700000000")
        self.api.add_vm(test_block.start + 1, "test-running", tags=("template-test",), meta="ctime=1799999000")
        self.api.add_vm(100 + 1, "not-ours", tags=("template-test",), meta="ctime=1700000000")
        # A clone keeps its template's ctime; its own creation time is rtime, in milliseconds.
        self.api.add_vm(test_block.start + 2, "test-new-clone", tags=("template-test",),
                        meta="creation-qemu=9.2.0,ctime=1700000000,rtime=1799999000000")
        self.api.add_vm(test_block.start + 3, "test-old-clone", tags=("template-test",),
                        meta="ctime=1790000000,rtime=1700000000000")
        removed = self.service.prune("debian-13", dry_run=True)
        self.assertEqual([t.vmid for t in removed], [old.vmid])
        self.assertIn(old.vmid, self.api.vms)
        self.service.prune("debian-13")
        self.assertNotIn(old.vmid, self.api.vms)
        self.assertIn(new.vmid, self.api.vms)
        self.assertEqual(self.service.prune_stale(), [test_block.start, test_block.start + 3])
        self.assertIn(test_block.start + 1, self.api.vms)
        self.assertIn(test_block.start + 2, self.api.vms)
        self.assertIn(101, self.api.vms)

    # One run per image -------------------------------------------------------

    NOW = 1_800_000_000

    BUILD, TEST = "tmpl-debian-13-20261208-5edd7292", "test-tmpl-debian-13-20261208-5edd7292"

    def leave(self, vmid, minutes, *tags, name=None, status="running", **more):
        self.service.now = lambda: self.NOW
        name = name or (self.TEST if vmid in self.target.test_vmid_block else self.BUILD)
        self.api.add_vm(vmid, name, tags=tags, status=status, meta=f"ctime={self.NOW - minutes * 60}", **more)
        return name

    def changes(self):
        return [c for c in self.api.calls if c[0] != "GET"]

    def test_a_second_refresh_is_refused_at_its_start(self):
        build, test = self.target.vmid_block.start + 3, self.target.test_vmid_block.start + 3
        for vmid, tags, kind in ((build, ("building", "img-debian-13"), "build VM"), (build, (), "build VM"),
                                 (test, ("template-test", "img-debian-13"), "test clone")):
            with self.subTest(vmid=vmid, tags=tags):
                name = self.leave(vmid, 4, *tags)
                self.api.calls.clear()
                for force in (False, True):
                    [outcome] = self.service.refresh(["debian-13"], force=force)
                    self.assertEqual(outcome.result, "blocked")
                    self.assertIn(f"another run is probably at work: {kind} {name} ({vmid}, running, 4 min old) is there", outcome.detail)
                    self.assertIn("once it is 6 h old", outcome.detail)
                with self.assertRaisesRegex(RuntimeError, "debian-13: another run is probably at work"):
                    self.build()
                self.assertEqual(self.changes(), [])
                del self.api.vms[vmid]

    def test_another_image_is_built_meanwhile(self):
        self.leave(self.target.vmid_block.start, 4, "building", "img-debian-13")
        results = {o.image_id: o.result for o in self.service.refresh(["debian-13", "rocky-9"])}
        self.assertEqual(results, {"debian-13": "blocked", "rocky-9": "promoted"})

    def test_a_leftover_gives_the_command_that_removes_it(self):
        for vmid, tags in ((self.target.vmid_block.start, ("building", "img-debian-13")), (self.target.vmid_block.start, ()),
                           (self.target.test_vmid_block.start, ("template-test", "img-debian-13"))):
            with self.subTest(vmid=vmid, tags=tags):
                self.leave(vmid, 7 * 60, *tags)
                [outcome] = self.service.refresh(["debian-13"])
                self.assertEqual(outcome.result, "blocked")
                self.assertIn("7 h old) is left from a broken-off run; remove it with make template-prune TEMPLATE_TARGET=node01", outcome.detail)
                self.assertEqual(self.service.prune_stale(), [vmid])  # what that command does
                self.assertEqual(self.service.other_run("debian-13"), "")

    def test_a_vm_that_has_no_configuration_yet_counts_as_another_run(self):
        vmid = self.target.vmid_block.start
        self.api.add_vm(vmid, "", lock="create")
        self.api.fail_on = rf"GET .*/qemu/{vmid}/config"
        self.assertIn("another run is probably at work", self.service.other_run("debian-13"))

    def test_somebody_elses_vm_is_never_removed_and_its_number_passed_over(self):
        block, tests = self.target.vmid_block.start, self.target.test_vmid_block.start
        said = []
        self.service.log = said.append
        for vmid, name, tags in ((block, "my-own-test", ()), (block, "my-own-test", ("building",)), (block, "", ()), (block, "tmpl-debian-13", ()),
                                 (block, "my-clone", ("template", "img-debian-13", "current")), (block, self.BUILD, ("mine",)), (tests, "my-own-test", ())):
            for status in ("running", "stopped"):
                with self.subTest(vmid=vmid, name=name, tags=tags, status=status):
                    self.leave(vmid, 7 * 60, *tags, name=name or " ", status=status)
                    self.api.vms[vmid]["name"] = name
                    said.clear()
                    [outcome] = self.service.refresh(["debian-13"])
                    self.assertEqual((outcome.result, outcome.vmid), ("promoted", block + 1), outcome.detail)
                    self.assertEqual([line for line in said if "passed over" in line],
                                     [f"debian-13: {block} is passed over: {vmid} is somebody else's VM, {name or 'without a name'}"])
                    self.assertEqual(self.service.prune_stale(), [])
                    self.assertIn(vmid, self.api.vms)
                    for number in (vmid, block + 1):
                        del self.api.vms[number]

    def test_without_a_free_number_it_refuses(self):
        numbers = ci.image_vmids(self.target.vmid_block, self.config.image("debian-13")["vmid_slot"])
        for vmid in numbers:
            self.leave(vmid, 7 * 60, name="my-own-test")
        [outcome] = self.service.refresh(["debian-13"])
        self.assertEqual(outcome.result, "build failed")
        self.assertIn("are in use", outcome.detail)
        self.assertEqual(self.changes(), [])

    def test_a_template_whose_test_number_is_taken_later_is_not_tested(self):
        template = self.build()
        self.leave(ci.test_vmid(template.vmid, self.target.vmid_block, self.target.test_vmid_block), 4, name="my-own-test")
        with self.assertRaisesRegex(RuntimeError, "no test made it. Nothing was changed"):
            self.service.test("debian-13")

    def test_a_copy_that_is_no_template_yet_is_no_leftover(self):
        """It has its source's name, tags and creation time; so has a person's clone of a template."""
        block, tests = self.target.vmid_block.start, self.target.test_vmid_block.start
        for vmid, lock, said in ((block, "create", "another run is probably at work"), (block, None, "template-prune never removes it"),
                                 (tests, "clone", "another run is probably at work"), (tests, None, "template-prune never removes it")):
            with self.subTest(vmid=vmid, lock=lock):
                self.leave(vmid, 14 * 24 * 60, "template", "img-debian-13", "current", status="stopped", **({"lock": lock} if lock else {}))
                [outcome] = self.service.refresh(["debian-13"])
                self.assertEqual(outcome.result, "blocked")
                self.assertIn(said, outcome.detail)
                self.assertNotIn("left from a broken-off run; remove it", outcome.detail)
                self.assertEqual(self.service.prune_stale(), [])
                del self.api.vms[vmid]

    def test_a_lock_counts_as_at_work_whatever_the_age(self):
        self.leave(self.target.vmid_block.start, 7 * 60, "building", "img-debian-13", lock="clone")
        self.assertIn("another run is probably at work", self.service.other_run("debian-13"))
        self.assertEqual(self.service.prune_stale(), [])

    def test_what_was_kept_on_purpose_is_never_pruned_but_named(self):
        said = []
        self.service.log = said.append
        for vmid, tags in ((self.target.vmid_block.start, ("building", "kept")), (self.target.test_vmid_block.start, ("template-test", "kept"))):
            self.leave(vmid, 7 * 24 * 60, *tags)
        self.assertEqual(self.service.prune_stale(), [])
        self.assertEqual(len([line for line in said if "kept on purpose" in line]), 2, said)
        self.assertEqual(self.service.other_run("debian-13"), "")

    def test_the_names_it_looks_for_are_the_names_it_gives(self):
        from pve_templates import BUILD_NAME, TEST_NAME
        for image_id in ("debian-13", "rocky-9", "ubuntu-24.04", "pve-9"):
            name = ci.template_name(image_id, dt.date(2026, 12, 8), DIGEST)
            self.assertTrue(BUILD_NAME.fullmatch(name), name)
            self.assertTrue(TEST_NAME.fullmatch(f"test-{name}"[:63]), name)

    def test_a_refresh_tests_and_promotes_its_own_template(self):
        original, others = self.service.build, []

        def build(item, **kwargs):
            mine = original(item, **kwargs)
            others.append(self.api.vms.setdefault(mine.vmid + 1, copy.deepcopy(self.api.vms[mine.vmid])))  # another run's, newer
            return mine
        self.service.build = build
        [outcome] = self.service.refresh(["debian-13"])
        self.assertEqual((outcome.result, outcome.vmid), ("promoted", self.target.vmid_block.start))
        self.assertIn("candidate", self.api.tags(outcome.vmid + 1))
        self.assertEqual(len(others), 1)

    def test_what_was_kept_on_purpose_stops_no_refresh(self):
        self.provisioner.provision = mock.Mock(side_effect=RuntimeError("no"))
        [item] = self.service.plan(["debian-13"])
        with self.assertRaises(RuntimeError):
            self.service.build(item, keep_failed=True)
        self.assertIn(self.target.vmid_block.start, self.api.vms)
        self.assertEqual(self.service.other_run("debian-13"), "")
        self.provisioner.provision = mock.Mock()
        template = self.build()
        self.service.test("debian-13", keep=True)
        self.assertEqual(self.service.other_run("debian-13"), "")
        with self.assertRaisesRegex(RuntimeError, "was kept by an earlier --keep"):
            self.service.test("debian-13", vmid=template.vmid)

    def test_dns_check_name_is_the_vendor_index_host(self):
        image = self.config.image("debian-13")
        host = __import__("urllib.parse").parse.urlparse(image["source"]["index_url"]).hostname
        self.assertEqual(self.service.dns_check_name(image), host)
        # A derived image uses its base's vendor host.
        self.assertEqual(self.service.dns_check_name(self.config.image("pve-9")), host)

    def test_test_promote_and_prune_lifecycle(self):
        first = self.build()
        self.service.test("debian-13")
        self.assertIn("tested", self.api.tags(first.vmid))
        self.assertEqual([v for v in self.api.vms if v in self.target.test_vmid_block], [])
        self.service.promote("debian-13")
        self.assertIn("current", self.api.tags(first.vmid))
        retired = []
        for day in (9, 10, 11):
            self.service.today = lambda d=day: dt.date(2026, 12, d)
            [item] = self.service.plan(["debian-13"], force=True)
            built = self.service.build(item)
            self.service.test("debian-13", vmid=built.vmid)
            previous = self.service.current("debian-13")
            self.service.promote("debian-13", vmid=built.vmid)
            retired.append(previous.vmid)
        self.assertEqual(len(self.service.find("debian-13", "retired")), 3)
        removed = self.service.prune("debian-13")
        self.assertEqual(sorted(t.vmid for t in removed), retired[:3 - self.target.retention])
        self.assertEqual(len(self.service.find("debian-13", "retired")), self.target.retention)
        self.assertEqual(len(self.service.find("debian-13", "current")), 1)

    def test_promote_requires_tested(self):
        self.build()
        with self.assertRaises(RuntimeError):
            self.service.promote("debian-13")

    def test_destroy_refuses_vms_outside_template_blocks(self):
        with self.assertRaises(RuntimeError):
            self.service.destroy(100)

    def test_build_refuses_nothing_to_build(self):
        with self.assertRaises(RuntimeError):
            self.service.build(PlanItem("debian-13", "skip", "already built"))


class ProvisionerTests(unittest.TestCase):
    def test_ssh_config_pins_host_key_and_uses_jump(self):
        import tempfile
        config = Config(ROOT, CONFIG)
        target = config.target("node01")
        provisioner = AnsibleProvisioner(target, runner=lambda *a, **k: None, environ={})
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            ssh_config = provisioner.ssh_files(directory, "192.0.2.200/24", "debian", "ssh-ed25519 AAAAKEY",
                                               directory / "build_key")
            text = ssh_config.read_text()
            self.assertIn("HostName 192.0.2.200\n", text)
            self.assertIn("StrictHostKeyChecking yes", text)
            self.assertIn(f"agent-rw@{target.ssh_jumps[-1]}", text)
            self.assertEqual((directory / "known_hosts").read_text(), "192.0.2.200 ssh-ed25519 AAAAKEY\n")

    def test_ansible_keeps_the_pinned_host_key(self):
        # With the check off, Ansible puts StrictHostKeyChecking=no on the ssh command
        # line, ahead of the pinning config. The build doesn't rely on the settings for it.
        import json
        import subprocess
        import tempfile
        config = Config(ROOT, CONFIG)
        target = config.target(config.target_names()[0])
        calls = []

        def runner(args, **kwargs):
            if args[0] == "ansible-playbook":
                calls.append((json.loads(Path(args[args.index("-i") + 1]).read_text()), kwargs["env"]))
            return subprocess.CompletedProcess(args, 0, "", "")

        provisioner = AnsibleProvisioner(target, runner=runner, environ={}, sleep=lambda s: None, clock=lambda: 0.0)
        with tempfile.TemporaryDirectory() as tmp:
            provisioner.provision("192.0.2.200/24", "debian", "ssh-ed25519 AAAAKEY", Path(tmp) / "build_key", {},
                                  [Path("a.yml"), Path("b.yml")])
        self.assertEqual(len(calls), 2)
        for inventory, env in calls:
            self.assertIs(inventory["all"]["hosts"]["build"]["ansible_host_key_checking"], True)
            self.assertEqual(env["ANSIBLE_HOST_KEY_CHECKING"], "True")

    def test_wait_ssh_retries_then_reports_the_ssh_error(self):
        import subprocess
        target = Config(ROOT, CONFIG).target("node01")
        results = [subprocess.CompletedProcess([], 255, "", "Connection refused"),
                   subprocess.CompletedProcess([], 0, "", "")]
        calls, sleeps = [], []
        provisioner = AnsibleProvisioner(target, runner=lambda args, **k: calls.append(args) or results.pop(0),
                                         environ={}, sleep=sleeps.append, clock=lambda: 0.0)
        provisioner.wait_ssh(Path("/cfg"), {})
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][-2:], ["build", "true"])
        self.assertEqual(sleeps, [10])

        now = iter([0.0, 500.0])
        failing = AnsibleProvisioner(target, environ={}, sleep=lambda s: None, clock=lambda: next(now),
                                     runner=lambda args, **k: subprocess.CompletedProcess(
                                         [], 255, "", "channel 0: open failed: connect failed: No route to host"))
        with self.assertRaisesRegex(RuntimeError, "No route to host"):
            failing.wait_ssh(Path("/cfg"), {})
