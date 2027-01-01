import datetime as dt
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from checkout_paths import Tree  # noqa: E402
from proxmox_config import Config  # noqa: E402
from pve_api import ApiError  # noqa: E402
from pve_fake import FakePve  # noqa: E402
from sandbox_vms import (SandboxError, SandboxService, expiry_tag, guest_lines, parse_expiry, reset_host,  # noqa: E402
                         session_owner, take_baseline)

ROOT = Path(__file__).resolve().parents[1]
NOW = dt.datetime(2026, 12, 8, 3, 0, tzinfo=dt.timezone.utc)
KEY = "ssh-ed25519 AAAAAGENT agent-rw"


class SandboxTests(unittest.TestCase):
    def setUp(self):
        self.config = Config(ROOT)
        self.target = self.config.target("sandbox")
        self.inner = self.config.sandbox["inner"]
        self.api = FakePve(self.target.node)
        self.api.add_vm(9000, "tmpl-debian-13", tags=["template", "img-debian-13", "current"], template=True)
        self.api.add_vm(9001, "tmpl-rocky-9", tags=["template", "img-rocky-9", "candidate"], template=True)
        self.now = NOW
        self.service = SandboxService(self.api, self.target, self.config, now=lambda: self.now, log=lambda m: None)

    def test_create_uses_config_limits(self):
        guest = self.service.create("web", public_key=KEY)
        start = self.inner["vmid_range"]["start"]
        self.assertEqual(guest.vmid, start)
        config = self.api.vms[start]["config"]
        # A template built before logins were baked in still needs ciuser.
        self.assertEqual(config["ciuser"], self.inner["guest"]["user"])
        self.assertIn(f"bridge={self.inner['nat']['bridge']}", config["net0"])
        self.assertIn("sandbox", self.api.tags(start))
        self.assertEqual(parse_expiry(self.api.tags(start)),
                         NOW + dt.timedelta(hours=self.inner["ttl"]["default_hours"]))
        self.assertEqual(self.api.vms[start]["status"], "running")

    def test_a_template_with_the_login_baked_in_gives_no_ciuser(self):
        user = self.inner["guest"]["user"]
        self.api.vms[9000]["config"]["tags"] += f";login-{user}"
        guest = self.service.create("web", public_key=KEY)
        config = self.api.vms[guest.vmid]["config"]
        self.assertNotIn("ciuser", config)
        self.assertIn("sshkeys", config)

    def test_a_template_with_another_login_is_refused_before_cloning(self):
        self.api.vms[9000]["config"]["tags"] += ";login-someone-else"
        with self.assertRaisesRegex(SandboxError, "logs in as someone-else"):
            self.service.create("web", public_key=KEY)
        self.assertEqual(self.service.guests(), [])

    def test_create_refusals(self):
        with self.assertRaises(SandboxError):
            self.service.create("Bad_Name", public_key=KEY)
        with self.assertRaises(SandboxError):
            self.service.create("web", ttl_hours=self.inner["ttl"]["max_hours"] + 1, public_key=KEY)
        with self.assertRaises(SandboxError):
            self.service.create("web", public_key="")
        with self.assertRaises(SandboxError):
            self.service.create("web", image_id="rocky-9", public_key=KEY)  # no current template
        self.service.create("web", public_key=KEY)
        with self.assertRaises(SandboxError):
            self.service.create("web", public_key=KEY)  # duplicate name

    def test_quota_on_count_and_memory(self):
        quotas = self.inner["quotas"]
        # The fake reports a fixed disk size per guest; keep the disk quota out
        # of this count/memory test (test_quota_on_disk covers it).
        quotas["max_disk_gib"] = 10_000
        with self.assertRaises(SandboxError):
            self.service.create("big", memory_mib=quotas["max_memory_mib"] + 1, public_key=KEY)
        for i in range(quotas["max_vms"]):
            self.service.create(f"vm{i}", memory_mib=512, disk_gib=3, public_key=KEY)
        with self.assertRaises(SandboxError):
            self.service.create("one-more", memory_mib=512, public_key=KEY)

    def test_quota_on_disk(self):
        # The fake reports 20 GiB for each existing guest.
        self.inner["quotas"]["max_disk_gib"] = 50
        self.service.create("aa", disk_gib=3, public_key=KEY)
        self.service.create("bb", disk_gib=3, public_key=KEY)
        with self.assertRaises(SandboxError):
            self.service.create("too-big", disk_gib=20, public_key=KEY)
        self.service.create("fits", disk_gib=5, public_key=KEY)

    def test_the_disk_is_the_catalogs_or_the_larger_templates(self):
        def size(guest):
            return self.api.vms[guest.vmid]["config"]["scsi0"].rpartition("size=")[2]

        self.inner["quotas"]["max_disk_gib"] = 10_000
        catalog = self.config.image("debian-13")["defaults"]["disk_gib"]
        self.assertEqual(size(self.service.create("aa", public_key=KEY)), f"{catalog}G")
        # A template from before the catalog's size went down.
        self.api.vms[9000]["config"]["scsi0"] = "local:vm-disk,size=20G"
        guest = self.service.create("bb", public_key=KEY)
        self.assertEqual((size(guest), guest.disk_gib), ("20G", 20))
        self.assertEqual(size(self.service.create("cc", disk_gib=32, public_key=KEY)), "32G")

    def test_a_template_size_that_is_no_whole_gib_is_rounded_up(self):
        self.api.vms[9000]["config"]["scsi0"] = "local:vm-disk,size=20992M"  # 20.5 GiB
        guest = self.service.create("web", public_key=KEY)
        self.assertEqual(guest.disk_gib, 21)
        self.assertTrue(self.api.vms[guest.vmid]["config"]["scsi0"].endswith("size=21G"))

    def test_less_than_the_template_is_refused_before_cloning(self):
        self.api.vms[9000]["config"]["scsi0"] = "local:vm-disk,size=20G"
        with self.assertRaisesRegex(SandboxError, "less than the debian-13 template's 20 GiB"):
            self.service.create("web", disk_gib=16, public_key=KEY)
        self.assertEqual(self.service.guests(), [])

    def test_the_quota_counts_the_templates_larger_disk(self):
        self.api.vms[9000]["config"]["scsi0"] = "local:vm-disk,size=20G"
        self.inner["quotas"]["max_disk_gib"] = 18
        with self.assertRaisesRegex(SandboxError, "total guest disk"):
            self.service.create("web", public_key=KEY)

    def test_gc_destroys_expired_and_untagged(self):
        keep = self.service.create("keep", ttl_hours=10, public_key=KEY)
        gone = self.service.create("gone", ttl_hours=1, public_key=KEY)
        self.api.add_vm(6500, "sbx-untagged", tags=["sandbox"])
        self.now = NOW + dt.timedelta(hours=2)
        self.assertEqual(sorted(g.vmid for g in self.service.gc(dry_run=True)), [gone.vmid, 6500])
        self.assertIn(gone.vmid, self.api.vms)
        self.service.gc()
        self.assertEqual(sorted(v for v in self.api.vms if v >= 6000 and v < 7000), [keep.vmid])

    def test_extend_and_destroy_only_touch_sandbox_guests(self):
        guest = self.service.create("web", public_key=KEY)
        expires = self.service.extend(guest.vmid, 24)
        self.assertEqual(parse_expiry(self.api.tags(guest.vmid)), expires)
        self.assertEqual(len([t for t in self.api.tags(guest.vmid) if t.startswith("expires-")]), 1)
        with self.assertRaises(SandboxError):
            self.service.extend(guest.vmid, self.inner["ttl"]["max_hours"] + 1)
        with self.assertRaisesRegex(SandboxError, "due for its rebuild"):
            self.service.extend(guest.vmid, 24, latest=NOW + dt.timedelta(hours=23))
        self.assertEqual([g.vmid for g in self.service.active()], [guest.vmid])
        with self.assertRaises(SandboxError):
            self.service.destroy(9000)  # a template, outside the range
        self.api.add_vm(6600, "not-ours", tags=["something"])
        with self.assertRaises(SandboxError):
            self.service.destroy(6600)  # in range but not tagged sandbox
        self.service.destroy(guest.vmid)
        self.assertNotIn(guest.vmid, self.api.vms)

    # One session's guest: up and down --------------------------------------

    def vmids(self):
        return sorted(v for v in self.api.vms if v in self.service.vmids)

    def test_up_and_down_leave_other_sessions_guests_alone(self):
        theirs = self.service.up("ldap", "other-session", public_key=KEY)
        mine = self.service.up("sbx-web", "my-session", public_key=KEY)
        self.assertEqual((mine.name, mine.owner), ("sbx-web", "my-session"))
        self.assertIn("owner-my-session", self.api.tags(mine.vmid))
        with self.assertRaisesRegex(SandboxError, "belongs to other-session"):
            self.service.down("ldap", "my-session")
        self.api.add_vm(6500, "sbx-old", tags=["sandbox", "expires-20991231t0000z"])
        with self.assertRaisesRegex(SandboxError, "unknown session"):
            self.service.down("old", "my-session")
        self.assertTrue(self.service.down("sbx-web", "my-session"))
        self.assertFalse(self.service.down("web", "my-session"))
        self.assertEqual(self.vmids(), [theirs.vmid, 6500])

    def test_up_removes_only_guests_whose_expiry_has_passed(self):
        gone = self.service.up("gone", "other-session", ttl_hours=1, public_key=KEY)
        keep = self.service.up("keep", "other-session", ttl_hours=10, public_key=KEY)
        self.api.add_vm(6500, "sbx-untagged", tags=["sandbox"])
        self.now = NOW + dt.timedelta(hours=2)
        mine = self.service.up("web", "my-session", public_key=KEY)
        self.assertEqual(mine.vmid, gone.vmid)  # the number is free again
        self.assertEqual(self.vmids(), [mine.vmid, keep.vmid, 6500])

    def replace_after(self, pattern, change):
        """Run `change` once, right after the first API call that matches."""
        request, done = self.api.request, []

        def hooked(method, path, params=None):
            result = request(method, path, params)
            if not done and pattern in f"{method} {path}":
                done.append(True)
                change()
            return result

        self.api.request = hooked

    def test_a_reused_vmid_is_not_destroyed(self):
        old = self.service.up("old", "other-session", ttl_hours=1, public_key=KEY)
        self.now = NOW + dt.timedelta(hours=2)
        fresh = ["sandbox", "owner-third-session", "expires-20991231t0000z"]
        # Another session removes the expired guest and reuses its number
        # between this session's stop and its delete.
        self.replace_after(f"POST /nodes/{self.target.node}/qemu/{old.vmid}/status/stop",
                           lambda: self.api.add_vm(old.vmid, "sbx-new", tags=fresh))
        self.service.reap_expired()
        self.assertEqual(self.api.vms[old.vmid]["name"], "sbx-new")

    def test_a_guest_extended_meanwhile_is_not_destroyed(self):
        old = self.service.up("old", "other-session", ttl_hours=1, public_key=KEY)
        self.now = NOW + dt.timedelta(hours=2)
        listed = self.service.guests()
        self.service.extend(old.vmid, 5)
        with self.assertRaises(SandboxError):
            self.service.destroy(old.vmid, expect=listed[0])
        self.assertIn(old.vmid, self.api.vms)

    def test_a_vmid_taken_meanwhile_is_not_reused(self):
        start = self.inner["vmid_range"]["start"]
        allocated = []
        names = self.service._names

        def stale():
            # The first look does not show the other session's new guest yet.
            current = names()
            if not allocated:
                allocated.append(True)
                self.api.add_vm(start, "sbx-theirs", tags=["sandbox", "owner-other-session", "expires-20991231t0000z"])
            return current

        self.service._names = stale
        mine = self.service.up("web", "my-session", public_key=KEY)
        self.assertEqual(mine.vmid, start + 1)
        self.assertEqual(self.api.vms[start]["name"], "sbx-theirs")

    def test_a_locked_vmid_not_yet_listed_is_skipped(self):
        # Another session's clone holds the lowest VMID but is not listed yet.
        start = self.inner["vmid_range"]["start"]
        request = self.api.request

        def locked(method, path, params=None):
            if path.endswith("/clone") and int(params["newid"]) == start:
                raise ApiError(method, path, 500, f"can't lock file '/var/lock/qemu-server/lock-{start}.conf' - got timeout")
            return request(method, path, params)

        self.api.request = locked
        mine = self.service.up("web", "my-session", public_key=KEY)
        self.assertEqual(mine.vmid, start + 1)
        self.assertNotIn(start, self.api.vms)

    def test_any_other_clone_failure_is_not_retried(self):
        self.api.fail_on = "/clone"
        with self.assertRaisesRegex(ApiError, "injected failure"):
            self.service.up("web", "my-session", public_key=KEY)
        self.assertEqual(sum(1 for _, path, _ in self.api.calls if path.endswith("/clone")), 1)

    def test_an_empty_sandbox_says_so(self):
        self.assertEqual(self.service.guests(), [])
        self.assertEqual(guest_lines(self.service.guests()), ["no sandbox guests"])
        guest = self.service.create("web", public_key=KEY)
        lines = guest_lines(self.service.guests())
        self.assertEqual(len(lines), 1)
        self.assertRegex(lines[0], rf"^ *{guest.vmid}  sbx-web +running +debian-13 +expires 20")

    def test_the_same_name_at_the_same_time(self):
        start = self.inner["vmid_range"]["start"]
        self.api.add_vm(start, "other", tags=["something"])
        self.replace_after("/clone", lambda: self.api.vms[start].update(name="sbx-web"))
        with self.assertRaisesRegex(SandboxError, "at the same time"):
            self.service.up("web", "my-session", public_key=KEY)
        self.assertEqual(self.vmids(), [start])

    def wait(self, codes, configs=None):
        guest = self.service.up("web", "my-session", public_key=KEY)
        clock = iter(range(0, 10_000, 5))
        self.service.clock, self.service.sleep = lambda: next(clock), lambda seconds: None
        self.service.guest_address, self.service.host_key = lambda v: "10.10.0.50", lambda v: "ssh-ed25519 AAAA"
        ran, codes = [], iter(codes)

        def run(command, timeout, quiet):
            ran.append(command)
            return next(codes)

        self.service.wait_ready(guest, lambda: [guest.name], run, 60)
        return ran

    def test_wait_ready_retries_ssh_then_waits_for_cloud_init(self):
        ran = self.wait([255, 255, 0, 0])
        self.assertEqual(ran[:3], ["true"] * 3)
        # As root: another user can lose sight of the state during the first boot, and then waits for ever.
        self.assertTrue(ran[3].startswith("sudo -n cloud-init status --wait"), ran[3])
        self.assertEqual(ran[3].count("cloud-init status"), ran[3].count("sudo -n cloud-init status"))

    def test_wait_ready_accepts_cloud_init_warnings(self):
        self.wait([0, 2])

    def test_wait_ready_reports_failures_and_keeps_the_guest(self):
        with self.assertRaisesRegex(SandboxError, "cloud-init did not finish cleanly"):
            self.wait([0, 1])
        self.assertEqual(len(self.vmids()), 1)
        self.service.down("web", "my-session")
        with self.assertRaisesRegex(SandboxError, "did not accept SSH"):
            self.wait([255] * 100)

    def test_session_owner_is_the_worktree(self):
        self.assertEqual(session_owner(Path("/x/repo/.claude/worktrees/Secrets-Record-1")), "secrets-record-1")
        self.assertEqual(session_owner(Path("/x/repo")), "main")

    def test_ssh_config_uses_portable_paths(self):
        import tempfile
        self.service.create("web", public_key=KEY)
        [guest] = self.service.guests()
        self.api.vms[guest.vmid]["status"] = "running"
        self.service.guest_address = lambda vmid: "10.10.0.50"
        self.service.host_key = lambda vmid: "ssh-ed25519 AAAAGUEST"
        with tempfile.TemporaryDirectory() as tmp:
            self.config.tree = Tree(ROOT, Path(tmp))
            self.service.write_ssh_config("192.0.2.60", "agent-rw")
            text = Path(tmp, self.inner["ssh_config"]).read_text()
            self.inner["ssh_config"] = f"{tmp}/elsewhere.conf"
            with self.assertRaisesRegex(ValueError, "inner.ssh_config: .* inside the configuration"):
                self.service.write_ssh_config("192.0.2.60", "agent-rw")
            self.assertFalse(Path(tmp, "elsewhere.conf").exists())
        self.assertIn("IdentityFile ${GRUMPYLAB_SECRETS_DIR}/agent-rw.key", text)
        self.assertIn("ProxyCommand ssh -F ${GRUMPYLAB_ROOT}/metadata/config/private/ssh/agent_ssh_config", text)
        self.assertNotIn(str(ROOT), text)

    def test_a_guest_on_the_isolated_network_alone_is_reached_through_its_owners_other_guest(self):
        import tempfile
        with self.assertRaisesRegex(SandboxError, "create that one first, with --network both"):
            self.service.create("far", public_key=KEY, owner="me", network="test")
        near = self.service.create("near", public_key=KEY, owner="me", network="both")
        with self.assertRaisesRegex(SandboxError, "create that one first"):  # another session's is no way in
            self.service.create("far", public_key=KEY, owner="other", network="test")
        far = self.service.create("far", public_key=KEY, owner="me", network="test")
        config = self.api.vms[far.vmid]["config"]
        self.assertEqual(config["net0"], f"virtio,bridge={self.inner['test_bridge']}")
        self.assertEqual(config["ipconfig0"], "ip=198.18.0.2/16")
        self.assertNotIn("net1", config)
        self.api.interfaces = {vmid: [{"ip-addresses": [{"ip-address-type": "ipv4", "ip-address": address}]}]
                               for vmid, address in ((near.vmid, self.inner["nat"]["dhcp_range"]["start"]), (far.vmid, "198.18.0.2"))}
        with tempfile.TemporaryDirectory() as tmp:
            self.config.tree = Tree(ROOT, Path(tmp))
            self.assertEqual(self.service.write_ssh_config("192.0.2.60", "agent-rw"), ["sbx-near", "sbx-far"])
            text = Path(tmp, self.inner["ssh_config"]).read_text()
        self.assertIn("ProxyJump sbx-near", text.partition("Host sbx-far")[2])

    def test_no_guest_joins_the_isolated_network_beside_a_firewall(self):
        self.service.create("web", public_key=KEY, network="both")
        self.api.add_vm(6500, "sbx-fw-build-aaaaaa")  # its run was killed before it got its tags
        with self.assertRaisesRegex(SandboxError, "a test firewall has the isolated test network"):
            self.service.create("late", public_key=KEY, network="both")
        self.service.create("plain", public_key=KEY)  # the NAT network has nothing to do with it
        del self.api.vms[6500]
        before = set(self.api.vms)
        resize = self.api._resize
        def a_run_starts_meanwhile(params, vmid):
            self.api.add_vm(6500, "sbx-fw-client")
            return resize(params, vmid)
        self.api._resize = a_run_starts_meanwhile
        with self.assertRaisesRegex(SandboxError, "a test firewall has"):
            self.service.create("late", public_key=KEY, network="both")
        self.assertEqual(set(self.api.vms) - {6500}, before)

    def test_expiry_tag_round_trip(self):
        tag = expiry_tag(NOW)
        self.assertEqual(tag, "expires-20261208t0300z")
        self.assertEqual(parse_expiry({tag}), NOW)
        self.assertIsNone(parse_expiry({"expires-garbage"}))

    def test_take_baseline_refuses_overwrite_without_replace(self):
        api = FakePve("node")
        api.add_vm(1070, "host", status="running")
        take_baseline(api, "node", 1070, "clean-baseline", log=lambda m: None)
        self.assertEqual(api.snapshots[1070], ["clean-baseline"])
        with self.assertRaises(SandboxError):
            take_baseline(api, "node", 1070, "clean-baseline", log=lambda m: None)
        take_baseline(api, "node", 1070, "clean-baseline", replace=True, log=lambda m: None)
        self.assertEqual(api.snapshots[1070], ["clean-baseline"])
        snap = [c for c in api.calls if c[0] == "POST" and c[1].endswith("/snapshot")][-1]
        self.assertFalse(snap[2]["vmstate"])

    def test_reset_host(self):
        outer = self.config.sandbox["outer"]
        api = FakePve(outer["target"])
        api.add_vm(outer["vmid"], outer["name"], status="running")
        with self.assertRaises(SandboxError):
            reset_host(api, outer["target"], outer["vmid"], outer["baseline_snapshot"], log=lambda m: None)
        api.snapshots[outer["vmid"]] = [outer["baseline_snapshot"]]
        reset_host(api, outer["target"], outer["vmid"], outer["baseline_snapshot"], log=lambda m: None)
        self.assertTrue(any(p.endswith(f"/snapshot/{outer['baseline_snapshot']}/rollback") for p in api.paths("POST")))
        self.assertEqual(api.vms[outer["vmid"]]["status"], "running")


if __name__ == "__main__":
    unittest.main()
