from pathlib import Path
import contextlib
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from proxmox_config import PATHS, ApiTunnel, Config, ConfigError, expand_range, secrets_dir, ssh_env, token_secret  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
# The tests' own invented configuration (tests/config), never this installation's.
CONFIG = ROOT / "tests/config"




import configuration  # noqa: E402  (the configuration the tests are given)

# Some targets here reach live systems: run them on a live copy, with fakes only.
_LIVE = contextlib.ExitStack()


def setUpModule():
    configuration.live_copy(_LIVE)


def tearDownModule():
    _LIVE.close()


class RepoConfigTests(unittest.TestCase):
    def test_test_config_has_no_errors(self):
        errors, pending = Config(ROOT, CONFIG).validate()
        self.assertEqual(errors, [])
        self.assertIsInstance(pending, list)

    @configuration.real_configuration
    def test_real_configuration_has_no_errors(self):
        # make check doesn't run config-validate, and this validation guards the
        # Tier 1 rights and the sandbox's boundary: it stays on this installation's
        # own configuration until the configuration has checks of its own.
        errors, pending = Config(ROOT, configuration.CONFIG).validate()
        self.assertEqual(errors, [])
        self.assertIsInstance(pending, list)

    def test_targets_resolve_from_config(self):
        config = Config(ROOT, CONFIG)
        for name in config.target_names():
            target = config.target(name)
            self.assertTrue(target.images)
            self.assertTrue(target.identity.secret_env)

    def test_token_secret_comes_only_from_environment(self):
        identity = Config(ROOT, CONFIG).target("node01").identity
        with self.assertRaises(ConfigError) as ctx:
            token_secret(identity, {})
        self.assertIn(identity.secret_env, str(ctx.exception))
        self.assertEqual(token_secret(identity, {identity.secret_env: "s3cr3t"}), "s3cr3t")

    def test_expand_range(self):
        self.assertEqual(expand_range("10.1.0.10", "10.1.0.11", "10.1.0.0/24"), ["10.1.0.10/24", "10.1.0.11/24"])
        with self.assertRaises(ConfigError):
            expand_range("10.2.0.10", "10.2.0.11", "10.1.0.0/24")


class FakeProcess:
    def __init__(self, exit_code=None, stderr=b""):
        self.exit_code = exit_code
        self.stderr = __import__("io").BytesIO(stderr)
        self.terminated = False

    def poll(self):
        return self.exit_code

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0


class ApiTunnelTests(unittest.TestCase):
    def tunnel(self, process, connects):
        attempts = iter(connects)

        def connect(port):
            if not next(attempts):
                raise OSError("refused")

        return ApiTunnel("bastion01.example", "agent-rw", "192.0.2.70", 8006, Path("/cfg"),
                         runner=lambda cmd: process, connect=connect, clock=lambda: 0.0, sleep=lambda s: None)

    def test_sandbox_target_tunnels_through_the_jump_host(self):
        target = Config(ROOT, CONFIG).target("sandbox")
        self.assertEqual(target.api_via, "bastion01.lab.example.net")
        self.assertIsNone(Config(ROOT, CONFIG).target("node01").api_via)

    def test_forward_command_and_local_url(self):
        process = FakeProcess()
        tunnel = self.tunnel(process, [False, True])
        tunnel.start()
        port = tunnel.local_port
        self.assertEqual(tunnel.command[-2:], [f"127.0.0.1:{port}:192.0.2.70:8006", "agent-rw@bastion01.example"])
        self.assertIn("ExitOnForwardFailure=yes", tunnel.command)
        self.assertEqual(tunnel.url("https://192.0.2.70:8006/api2/json"), f"https://127.0.0.1:{port}/api2/json")
        tunnel.close()
        self.assertTrue(process.terminated)

    def test_ssh_failure_is_reported(self):
        tunnel = self.tunnel(FakeProcess(exit_code=255, stderr=b"Permission denied (publickey)."), [False])
        with self.assertRaisesRegex(ConfigError, "Permission denied"):
            tunnel.start()

    def test_ssh_is_started_ignoring_ctrl_c(self):
        # Ctrl-C reaches ssh too, and the cleanup that follows still needs the tunnel.
        probe = "import signal, sys; sys.stderr.write(str(signal.getsignal(signal.SIGINT) == signal.SIG_IGN))"
        with mock.patch("proxmox_config.ssh_env", return_value=dict(os.environ)):
            tunnel = ApiTunnel("bastion01.example", "agent-rw", "192.0.2.70", 8006, Path("/cfg"))
        process = tunnel._runner([sys.executable, "-c", probe])
        self.assertEqual(process.communicate(timeout=30)[1], b"True")


class SecretsDirTests(unittest.TestCase):
    def test_a_configurations_worktree_uses_its_main_checkouts_secrets(self):
        self.enterContext(mock.patch.dict(os.environ))
        with tempfile.TemporaryDirectory() as tmp:
            main = Path(tmp, "main")
            (main / "secrets/runtime").mkdir(parents=True)
            # A worktree elsewhere: found through its .git file.
            other = Path(tmp, "other-worktree")
            other.mkdir()
            (other / ".git").write_text(f"gitdir: {main}/.git/worktrees/other\n")
            # A worktree nested in the main checkout whose .git names a path
            # that does not exist here (the toolbox): found by walking up.
            nested = main / ".claude/worktrees/x"
            nested.mkdir(parents=True)
            (nested / ".git").write_text("gitdir: /Users/someone/main/.git/worktrees/x\n")
            for config in (main, other, nested):
                with self.subTest(config=config.name):
                    (config / "grumpylab-config.yaml").write_text("example: false\n")  # a real configuration tree
                    os.environ["GRUMPYLAB_CONFIG_DIR"] = str(config)
                    self.assertEqual(secrets_dir(), main / "secrets/runtime")
                    env = ssh_env({})
                    self.assertEqual(env["GRUMPYLAB_ROOT"], str(config))
                    self.assertEqual(env["GRUMPYLAB_SECRETS_DIR"], str(main / "secrets/runtime"))


class InvalidConfigTests(unittest.TestCase):
    """Copy the test configuration, break one thing, and expect a specific error."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for relative in [*PATHS.values(), "orchestration/ansible/playbooks/build-pve-template.yml",
                         "metadata/virtual-machines/images/snippets/template-vendor.yaml"]:
            source = (ROOT if relative.startswith(("metadata/virtual-machines/", "orchestration/")) else CONFIG) / relative
            if source.exists():
                (self.root / relative).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(source, self.root / relative)

    def tearDown(self):
        self.tmp.cleanup()

    def mutate(self, key, change):
        path = self.root / PATHS[key]
        data = yaml.safe_load(path.read_text())
        change(data)
        path.write_text(yaml.safe_dump(data))

    def errors(self):
        return "\n".join(Config(self.root).validate()[0])

    def test_vmid_in_catalog_is_rejected(self):
        self.mutate("catalog", lambda d: d["images"][0].update(vmid=9000))
        self.assertIn("placement (vmid, storage, bridge) belongs in proxmox-templates.yaml", self.errors())

    def test_unsigned_source_needs_reason(self):
        self.mutate("catalog", lambda d: d["images"][0]["source"]["signature"].pop("unsigned_reason"))
        self.assertIn("unsigned_reason", self.errors())

    def test_overlapping_outer_blocks(self):
        def add(d):
            d["targets"]["node03"] = dict(d["targets"]["node01"], hypervisor="node03")
        self.mutate("placement", add)
        self.mutate("access", lambda d: d["pve_access_targets"].__setitem__("node03", d["pve_access_targets"]["node01"]))
        self.assertIn("VMID blocks overlap", self.errors())

    def test_image_slots_are_unique(self):
        self.mutate("catalog", lambda d: d["images"][1].update(vmid_slot=d["images"][0]["vmid_slot"]))
        self.assertIn("vmid_slot 0 also used by debian-13", self.errors())

    def test_no_image_takes_a_slot_that_another_template_uses(self):
        self.mutate("catalog", lambda d: d["images"][1].update(vmid_slot=4))
        self.assertIn("vmid_slot 4 also used by the sandbox's firewall template", self.errors())

    def test_reserved_slots_say_who_uses_them(self):
        for wrong in ({4: ""}, {10: "x"}, {"4": "x"}, [4]):
            with self.subTest(wrong):
                self.mutate("catalog", lambda d: d.update(reserved_slots=wrong))
                self.assertIn("reserved_slots needs slots 0-9", self.errors())

    def test_template_blocks_follow_the_convention(self):
        self.mutate("placement", lambda d: d["targets"]["node01"].update(
            vmid_block={"start": 9150, "end": 9249}, test_vmid_block={"start": 8900, "end": 8909}))
        errors = self.errors()
        self.assertIn("vmid_block must be 9N00-9N99", errors)
        self.assertIn("test_vmid_block must mirror vmid_block", errors)

    def test_a_building_target_needs_a_login(self):
        self.mutate("placement", lambda d: d["targets"]["node01"].pop("login_user"))
        self.assertIn("target node01: login_user must be a Linux login name", self.errors())

    def test_the_login_differs_from_the_images_own_user(self):
        # The template test checks that the image's own user is gone.
        self.mutate("placement", lambda d: d["targets"]["node01"].update(login_user="debian"))
        self.assertIn("login_user debian is the default user of image debian-13", self.errors())

    def test_the_sandbox_templates_log_in_as_the_guests_login(self):
        self.mutate("placement", lambda d: d["targets"]["sandbox"].update(login_user="deploy"))
        self.assertIn("login_user deploy must be agent-sandbox.yaml inner.guest.user (agent)", self.errors())

    def test_a_replicated_target_has_no_login_of_its_own(self):
        self.mutate("placement", lambda d: d["targets"]["node02"].update(login_user="deploy"))
        self.assertIn("a replicated target carries source instead of build settings; remove login_user",
                      self.errors())

    def test_sandbox_host_vmid_follows_its_address(self):
        self.mutate("sandbox", lambda d: d["outer"].update(vmid=2900))
        self.assertIn("outer.vmid must be 1070", self.errors())

    def test_nat_subnet_must_not_overlap_segments(self):
        segments = self.root / PATHS["segments"]
        segments.parent.mkdir(parents=True, exist_ok=True)
        segments.write_text(yaml.safe_dump({"network_segments": {"servers": "10.20.40.0/24"}}))
        self.mutate("sandbox", lambda d: d["inner"]["nat"].update(cidr="10.20.40.0/24", gateway="10.20.40.1",
                                                                  dhcp_range={"start": "10.20.40.100", "end": "10.20.40.199"},
                                                                  static_range={"start": "10.20.40.10", "end": "10.20.40.49"}))
        self.assertIn("overlaps 10.20.40.0/24", self.errors())

    def test_sandbox_vmids_stay_in_tier2_range(self):
        self.mutate("sandbox", lambda d: d["inner"].update(vmid_range={"start": 2000, "end": 2100}))
        self.assertIn("6000-6999", self.errors())

    def test_unknown_role_and_pool(self):
        def change(d):
            acls = d["pve_access_targets"]["node01"]["identities"]["template-builder"]["acls"]
            acls.append({"path": "/pool/nope", "role": "MadeUp"})
        self.mutate("access", change)
        errors = self.errors()
        self.assertIn("unknown role MadeUp", errors)
        self.assertIn("undefined pool /pool/nope", errors)

    def test_a_snippet_is_a_file_of_the_core(self):
        self.assertNotIn("snippets", self.errors())
        self.mutate("access", lambda d: d["pve_access_targets"]["node01"]["snippets"][0].update(src="metadata/old/vendor.yaml"))
        self.assertIn("node01/snippets: src 'metadata/old/vendor.yaml' is not a file of the core", self.errors())

    def test_tier1_identity_is_pam_or_pve_and_read_only(self):
        def change(d):
            ident = d["pve_access_targets"]["node01"]["identities"]["agent-ro"]
            ident["user"] = "someone@pam"
            ident["acls"].append({"path": "/vms", "role": "PVEVMAdmin"})
            d["pve_access_targets"]["node01"]["identities"]["terraform"]["user"] = "terraform@pam"
        self.mutate("access", change)
        errors = self.errors()
        self.assertIn("agent-ro: user must be agent-ro@pam or agent-ro@pve", errors)
        self.assertIn("agent-ro: the Tier 1 identity may hold only PVEAuditor", errors)
        self.assertIn("node01/terraform: user must be name@pve", errors)

    def test_tier1_identity_on_every_outer_node(self):
        self.check_tier1_identity(Config(ROOT, CONFIG))

    @configuration.real_configuration
    def test_real_configuration_has_the_tier1_identity_on_every_outer_node(self):
        self.check_tier1_identity(Config(ROOT, configuration.CONFIG))

    def check_tier1_identity(self, config):
        """Read-only on every hypervisor; the names come from the configuration."""
        nodes = config.hypervisor_names()
        self.assertTrue(nodes)
        for node in nodes:
            ident = config.access["pve_access_targets"][node]["identities"]["agent-ro"]
            self.assertEqual(ident["user"], "agent-ro@pam")
            self.assertEqual(ident["secret_env"], f"AGENT_RO_TOKEN_SECRET_{node.upper()}")
            self.assertEqual(ident["acls"], [{"path": "/", "role": "PVEAuditor"}])

    def test_derived_image_needs_base_on_target(self):
        # Without linux_versions, which keeps the base by itself.
        def edit(data):
            del data["linux_versions"]
            data["targets"]["node01"]["images"] = ["pve-9"]
        self.mutate("placement", edit)
        self.assertIn("target node01: pve-9 needs its base debian-13", self.errors())


if __name__ == "__main__":
    unittest.main()
