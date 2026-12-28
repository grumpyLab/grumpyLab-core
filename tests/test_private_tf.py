import contextlib
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import importlib.machinery
import importlib.util
import io
import json
import os
import pty
import re
import select
import signal
import subprocess
import sys
import tempfile
import termios
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import call, patch

ROOT = Path(__file__).resolve().parents[1]
import configuration  # noqa: E402  (the configuration the tests are given)
sys.path.insert(0, str(ROOT / "scripts"))
from proxmox_config import Config, ConfigError, Identity, load_yaml  # noqa: E402
from checkout_paths import MARKER, Tree  # noqa: E402

_loader = importlib.machinery.SourceFileLoader("private_tf", str(ROOT / "scripts/private-tf"))
_spec = importlib.util.spec_from_loader("private_tf", _loader)
private_tf = importlib.util.module_from_spec(_spec)
_loader.exec_module(private_tf)

# The apply gate and private-tf run on the configuration given: this checkout's own,
# or the core's test data. The checks of this installation's private root are marked
# real_configuration, so make config-check runs them. Node names come from the
# configuration, read in setUp, never from literals here: nothing at import depends on
# how many nodes an installation has.


# private-tf refuses an example configuration: its runs use a live copy, with fakes only.
_LIVE = contextlib.ExitStack()


def setUpModule():
    configuration.live_copy(_LIVE)


def tearDownModule():
    _LIVE.close()


def secret_env(node):
    return f"TERRAFORM_TOKEN_SECRET_{node.upper()}"


TEST_CREDENTIALS = (
    "provider-node",
    {
        "TF_VAR_ssh_public_key": "ssh-ed25519 AAAA test",
        "TF_VAR_proxmox_api_token_secret": "test-token",
    },
    [Path("/test/ca.pem")],
)

def fake_secrets(nodes):
    """Fake token secrets, one per node; none is a real value."""
    return {secret_env(node): f"fake-secret-{n:04d}" for n, node in enumerate(nodes, 1)}


def fake_identity(config, nodes):
    """Terraform identities on every node, as the access apply will create them."""
    real = config.identity

    def identity(target, name):
        if name == "terraform" and target in nodes:
            return Identity(name, "terraform@pve", "grumpylab", f"TERRAFORM_TOKEN_SECRET_{target.upper()}")
        return real(target, name)

    return identity


def wait_until_gone(path, timeout=5.0):
    import time

    deadline = time.monotonic() + timeout
    while os.path.exists(path) and time.monotonic() < deadline:
        time.sleep(0.02)
    return not os.path.exists(path)


FAKE_TTY_FD = 99
APPLY_PROMPT = "Type 'apply grumpyLab' to apply this plan: "


class FakeTerminal:
    def __init__(self, answer, events):
        self.answer = answer
        self.events = events
        self.output = ""

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def write(self, text):
        self.events.append("tty-write")
        self.output += text
        return len(text)

    def flush(self):
        pass

    def fileno(self):
        return FAKE_TTY_FD

    def readline(self):
        self.events.append("tty-read")
        return f"{self.answer}\n"


class PrivateTfTests(unittest.TestCase):
    def setUp(self):
        self.config = Config(ROOT, configuration.CONFIG)
        self.settings = load_yaml(configuration.path(private_tf.SETTINGS))
        # The provider node first, then the others, as the configuration given lists them.
        self.provider = self.settings["provider_node"]
        self.nodes = self.config.hypervisor_names()
        self.others = [node for node in self.nodes if node != self.provider]
        self.secrets = fake_secrets([self.provider, *self.others])

    def need_another_node(self):
        if not self.others:
            self.skipTest(f"needs a second node; {configuration.CONFIG} has only {self.provider}")

    def test_settings_resolve_to_a_pinned_node_and_identity(self):
        node = self.settings["provider_node"]
        identity = self.config.identity(node, self.settings["identity"])
        self.assertEqual(identity.secret_env, secret_env(self.provider))
        self.assertTrue(configuration.path(self.config.hypervisor(node)["api_ca_file"]).exists())

    def test_credentials_come_from_the_environment(self):
        env = {secret_env(self.provider): "s3cret", "TF_VAR_ssh_public_key": "ssh-ed25519 AAAA x"}
        with patch.object(private_tf, "vm_nodes", return_value=[self.provider]):
            node, extra, ca_files = private_tf.credentials(self.config, env)
        self.assertEqual(node, self.provider)
        self.assertEqual(extra["TF_VAR_proxmox_api_token_secret"], "s3cret")
        # Single-node path: an empty map, as the root's default.
        self.assertEqual(json.loads(extra["TF_VAR_node_token_secrets"]), {})
        self.assertNotIn("SSL_CERT_FILE", extra)
        self.assertEqual(ca_files, [configuration.path(f"metadata/config/private/proxmox/ca/{self.provider}.pem")])

    def test_vm_nodes_come_from_the_root(self):
        # Which nodes take VMs is the installation's choice; each must be a node it has.
        enabled = private_tf.vm_nodes(self.config)
        self.assertTrue(enabled)
        self.assertLessEqual(set(enabled), set(self.nodes))

    def test_vm_nodes_parse_and_fail_closed(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config = Config(ROOT, configuration.CONFIG)
            config.tree = Tree(ROOT, Path(temp_dir))
            vms = Path(temp_dir) / private_tf.TF_REL / "vms.tf"
            vms.parent.mkdir(parents=True)
            vms.write_text('locals {\n  vm_nodes = toset(["node-a", "node-c"])\n}\n')
            self.assertEqual(private_tf.vm_nodes(config), ["node-a", "node-c"])
            for text in ("locals {}\n", '  vm_nodes = toset([local.x])\n',
                         '  vm_nodes = toset(["a"])\n  vm_nodes = toset(["b"])\n'):
                vms.write_text(text)
                with self.subTest(text=text), self.assertRaises(ConfigError):
                    private_tf.vm_nodes(config)

    def _run_offline(self, command, environ):
        """main() for an offline command; returns (result, terraform argv, its env, stderr)."""
        stderr = io.StringIO()
        with patch.dict(os.environ, environ), \
                patch.object(private_tf.shutil, "which", return_value="/usr/bin/terraform"), \
                patch.object(private_tf.os, "execvpe") as execvpe, \
                redirect_stderr(stderr):
            result = private_tf.main([command])
        args, env = execvpe.call_args.args[1:] if execvpe.called else (None, None)
        return result, args, env, stderr.getvalue()

    def _config_tree(self, temp_dir, example, root=True):
        config = Path(temp_dir).resolve() / "config"
        config.mkdir()
        (config / MARKER).write_text(f"example: {'true' if example else 'false'}\n")
        if root:
            (config / private_tf.TF_REL).mkdir(parents=True)
        return config

    def test_every_file_that_terraform_loads_by_itself_is_refused(self):
        # Their values beat TF_VAR_*, so each could replace the token (config-private#327, S15).
        for name in ("terraform.tfvars", "terraform.tfvars.json", "site.auto.tfvars", "site.auto.tfvars.json"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temp_dir:
                config = self._config_tree(temp_dir, example=False)
                (config / private_tf.TF_REL / name).write_text("{}\n")
                result, args, _, stderr = self._run_offline("plan", {"GRUMPYLAB_CONFIG_DIR": str(config)})
                self.assertEqual(result, 2)
                self.assertIsNone(args)
                self.assertIn(f"{name} in ", stderr)
                self.assertIn("would override the token", stderr)

    def test_ordinary_terraform_files_are_not_refused(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config = self._config_tree(temp_dir, example=False)
            (config / private_tf.TF_REL / "variables.tf").write_text("")
            result, _, _, stderr = self._run_offline("validate", {"GRUMPYLAB_CONFIG_DIR": str(config)})
            self.assertEqual(result, 0, stderr)

    def test_every_command_gets_the_core_relative_to_the_root(self):
        for command in ("init", "validate"):
            with self.subTest(command=command):
                result, args, env, stderr = self._run_offline(command, {"TF_VAR_core_dir": "/elsewhere"})
                self.assertEqual(result, 0, stderr)
                self.assertEqual(args[1], f"-chdir={Path(os.environ['GRUMPYLAB_CONFIG_DIR']) / private_tf.TF_REL}")
                # The caller's value is replaced by the core relative to the root.
                root = Path(os.environ["GRUMPYLAB_CONFIG_DIR"]) / private_tf.TF_REL
                self.assertEqual(env["TF_VAR_core_dir"], os.path.relpath(ROOT.resolve(), root.resolve()))

    def test_the_root_comes_from_the_configuration_tree(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config = self._config_tree(temp_dir, example=False)
            result, args, env, stderr = self._run_offline("validate", {"GRUMPYLAB_CONFIG_DIR": str(config)})
            self.assertEqual(result, 0, stderr)
            root = config / private_tf.TF_REL
            self.assertEqual(args[1], f"-chdir={root}")
            self.assertEqual((root / env["TF_VAR_core_dir"]).resolve(), ROOT.resolve())
            self.assertTrue(env["TF_VAR_core_dir"].startswith("../"))

    def test_an_example_configuration_or_a_missing_root_is_refused(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            cases = {"an example": (self._config_tree(temp_dir, example=True), "is an example")}
            missing = Path(temp_dir) / "missing"
            missing.mkdir()
            cases["no root"] = (self._config_tree(missing, example=False, root=False), "is not a folder")
            for name, (config, reason) in cases.items():
                for command in ("init", "plan"):
                    with self.subTest(name, command=command):
                        result, args, _, stderr = self._run_offline(command, {"GRUMPYLAB_CONFIG_DIR": str(config)})
                        self.assertEqual(result, 2)
                        self.assertIsNone(args)
                        self.assertIn(reason, stderr)
            # The apply gate is never reached: nothing is shown, nothing asked.
            with patch.dict(os.environ, {"GRUMPYLAB_CONFIG_DIR": str(cases["an example"][0])}), \
                    patch.object(private_tf.shutil, "which", return_value="/usr/bin/terraform"), \
                    patch.object(private_tf, "_apply_saved_plan") as gate, \
                    redirect_stderr(io.StringIO()):
                self.assertEqual(private_tf.main(["apply", "p.tfplan"]), 2)
            gate.assert_not_called()

    def _multinode(self, env, nodes=None):
        nodes = [self.provider, *self.others] if nodes is None else nodes
        with patch.object(private_tf, "vm_nodes", return_value=list(nodes)), \
                patch.object(self.config, "identity", side_effect=fake_identity(self.config, self.nodes)):
            return private_tf.credentials(self.config, env)

    def test_token_map_covers_enabled_nodes_other_than_provider_node(self):
        self.need_another_node()
        env = {**self.secrets, "TF_VAR_ssh_public_key": "ssh-ed25519 AAAA x"}
        node, extra, ca_files = self._multinode(env)
        self.assertEqual(node, self.provider)
        self.assertEqual(extra["TF_VAR_proxmox_api_token_secret"], "fake-secret-0001")
        self.assertEqual(json.loads(extra["TF_VAR_node_token_secrets"]),
                         {n: self.secrets[secret_env(n)] for n in self.others})
        ca_dir = configuration.path(private_tf.CA_DIR)
        self.assertEqual(ca_files, [ca_dir / f"{n}.pem" for n in (self.provider, *self.others)])

        last = self.others[-1]
        _, extra, ca_files = self._multinode(env, [self.provider, last])
        self.assertEqual(json.loads(extra["TF_VAR_node_token_secrets"]), {last: self.secrets[secret_env(last)]})
        self.assertEqual(ca_files, [ca_dir / f"{self.provider}.pem", ca_dir / f"{last}.pem"])

    def test_missing_key_for_an_enabled_node_names_the_key_not_a_value(self):
        self.need_another_node()
        env = {**self.secrets, "TF_VAR_ssh_public_key": "ssh-ed25519 AAAA x"}
        del env[secret_env(self.others[-1])]
        with self.assertRaises(ConfigError) as caught:
            self._multinode(env)
        message = str(caught.exception)
        self.assertIn(secret_env(self.others[-1]), message)
        for value in self.secrets.values():
            self.assertNotIn(value, message)

    def test_enabled_node_without_an_identity_fails(self):
        self.need_another_node()
        env = {**self.secrets, "TF_VAR_ssh_public_key": "ssh-ed25519 AAAA x"}
        with patch.object(private_tf, "vm_nodes", return_value=[self.provider, *self.others]), \
                patch.object(self.config, "identity",
                             side_effect=lambda t, n: (_ for _ in ()).throw(ConfigError("no identity"))
                             if t != self.provider else Config.identity(self.config, t, n)):
            with self.assertRaisesRegex(ConfigError, f"{self.others[0]} is in local.vm_nodes"):
                private_tf.credentials(self.config, env)

    def test_only_pinned_repository_cas_are_accepted(self):
        for ca_file in ("README.md", "/etc/ssl/certs/ca-certificates.crt", None,
                        "metadata/config/private/proxmox/ca/missing.pem"):
            with self.subTest(ca_file=ca_file), \
                    patch.object(self.config, "hypervisor", return_value={"api_ca_file": ca_file}), \
                    self.assertRaises(ConfigError):
                private_tf.pinned_ca(self.config, self.provider)

    def _bundle_in_child(self, ca_files, then):
        """Build a bundle in a child process that then runs `then` (Python) and exits."""
        script = (
            "import importlib.machinery, importlib.util, sys\n"
            "from pathlib import Path\n"
            f"loader = importlib.machinery.SourceFileLoader('private_tf', {str(ROOT / 'scripts/private-tf')!r})\n"
            "spec = importlib.util.spec_from_loader('private_tf', loader)\n"
            "m = importlib.util.module_from_spec(spec); loader.exec_module(m)\n"
            f"path = m.ca_bundle([Path(p) for p in {[str(p) for p in ca_files]!r}])\n"
            "print(path, flush=True)\n"
            + then
        )
        return subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=30)

    def test_bundle_holds_the_pinned_cas_privately_and_is_removed_on_exit(self):
        ca_files = [configuration.path(private_tf.CA_DIR) / f"{n}.pem" for n in self.nodes]
        check = (
            "import os, stat\n"
            "mode = stat.S_IMODE(os.stat(path).st_mode)\n"
            "print(oct(mode))\n"
            "sys.stdout.write(open(path).read())\n"
        )
        result = self._bundle_in_child(ca_files, check)
        self.assertEqual(result.returncode, 0, result.stderr)
        path, mode, contents = result.stdout.split("\n", 2)
        self.assertEqual(mode, "0o600")
        self.assertEqual(contents, "".join(
            (t if t.endswith("\n") else t + "\n") for t in (p.read_text() for p in ca_files)))
        self.assertTrue(wait_until_gone(path), f"bundle left behind: {path}")

    def test_bundle_outlives_exec_until_terraform_exits(self):
        # private-tf execs terraform; the bundle must stay while it runs.
        then = "import os\nos.execvp('sh', ['sh', '-c', 'test -f \"$1\" && echo present', 'sh', path])\n"
        result = self._bundle_in_child([configuration.path(private_tf.CA_DIR) / f"{self.provider}.pem"], then)
        self.assertEqual(result.returncode, 0, result.stderr)
        path, present = result.stdout.splitlines()
        self.assertEqual(present, "present")
        self.assertTrue(wait_until_gone(path), f"bundle left behind: {path}")

    def test_bundle_is_removed_when_the_run_fails(self):
        result = self._bundle_in_child([configuration.path(private_tf.CA_DIR) / f"{self.provider}.pem"], "sys.exit(3)\n")
        self.assertEqual(result.returncode, 3)
        self.assertTrue(wait_until_gone(result.stdout.strip()))

    def test_plan_passes_secrets_only_in_the_environment(self):
        enabled = [self.provider, *self.others]
        env = {**self.secrets, "TF_VAR_ssh_public_key": "ssh-ed25519 AAAA x"}
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, env), \
                patch.object(private_tf, "Config", return_value=self.config), \
                patch.object(private_tf, "vm_nodes", return_value=enabled), \
                patch.object(self.config, "identity", side_effect=fake_identity(self.config, self.nodes)), \
                patch.object(private_tf, "ca_bundle", return_value="/test/bundle.pem") as bundle, \
                patch.object(private_tf.shutil, "which", return_value="/usr/bin/terraform"), \
                patch.object(private_tf.os, "execvpe") as execvpe, \
                redirect_stdout(stdout), redirect_stderr(stderr):
            self.assertEqual(private_tf.main(["plan", "-out=p.tfplan"]), 0)
        bundle.assert_called_once_with([configuration.path(private_tf.CA_DIR) / f"{n}.pem" for n in enabled])
        _, args, run_env = execvpe.call_args.args
        self.assertEqual(run_env["SSL_CERT_FILE"], "/test/bundle.pem")
        # Go reads the system's folder beside the file unless another one is named; this one is no folder.
        self.assertEqual(run_env["SSL_CERT_DIR"], "/dev/null")
        self.assertEqual(run_env["TF_VAR_proxmox_api_token_secret"], "fake-secret-0001")
        self.assertEqual(json.loads(run_env["TF_VAR_node_token_secrets"]),
                         {n: self.secrets[secret_env(n)] for n in self.others})
        for value in self.secrets.values():
            self.assertNotIn(value, " ".join(args))
            self.assertNotIn(value, stdout.getvalue() + stderr.getvalue())

    def test_missing_key_output_names_the_key_only(self):
        self.need_another_node()
        missing = secret_env(self.others[0])
        env = {**self.secrets, "TF_VAR_ssh_public_key": "ssh-ed25519 AAAA x"}
        del env[missing]
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, env), \
                patch.object(private_tf, "Config", return_value=self.config), \
                patch.object(private_tf, "vm_nodes", return_value=[self.provider, *self.others]), \
                patch.object(self.config, "identity", side_effect=fake_identity(self.config, self.nodes)), \
                patch.object(private_tf, "ca_bundle") as bundle, \
                patch.object(private_tf.shutil, "which", return_value="/usr/bin/terraform"), \
                patch.object(private_tf.os, "execvpe") as execvpe, \
                redirect_stdout(stdout), redirect_stderr(stderr):
            os.environ.pop(missing, None)
            # The toolbox has the read token; with it the real secret would be fetched.
            os.environ.pop("BWS_ACCESS_TOKEN", None)
            self.assertEqual(private_tf.main(["plan"]), 2)
        execvpe.assert_not_called()
        bundle.assert_not_called()
        self.assertIn(f"{missing} is not set", stderr.getvalue())
        for value in self.secrets.values():
            self.assertNotIn(value, stdout.getvalue() + stderr.getvalue())

    def test_credentials_fail_closed(self):
        with self.assertRaises(ConfigError):
            private_tf.credentials(self.config, {"TF_VAR_ssh_public_key": "ssh-ed25519 AAAA x"})
        with self.assertRaises(ConfigError):
            private_tf.credentials(self.config, {secret_env(self.provider): "s3cret"})

    def test_root_has_no_insecure_provider_or_literal_network(self):
        tf = configuration.path("iac/terraform/environments/private")
        main = re.sub(r" +=", " =", (tf / "main.tf").read_text())  # terraform fmt aligns the equals signs
        self.assertIn("insecure = false", main)
        self.assertNotIn("insecure = true", main)
        vms = (tf / "vms.tf").read_text()
        services = load_yaml(configuration.path("metadata/config/shared/defaults/services.yaml"))
        domain = next(iter(services.values()))["private_domain"]
        infra = load_yaml(configuration.path("hosts/infra/infra-vms.yaml"))["infra_vms"]
        for literal in (f'"{domain}"', *(f'"{vm["address"]}"' for vm in infra if vm.get("address"))):
            self.assertNotIn(literal, vms)

    def test_production_vms_are_protected_by_default(self):
        module = ROOT / "iac/terraform/modules/proxmox-vm"
        variables = (module / "variables.tf").read_text()
        block = variables[variables.index('variable "protection"'):]
        block = block[: block.index("}\n") + 2]
        self.assertIn("default     = false", block)
        self.assertIn("nullable    = false", block)
        self.assertIn("protection  = var.protection", (module / "main.tf").read_text())

    @configuration.real_configuration  # this installation's root
    def test_the_private_root_protects_production_vms(self):
        vms = (configuration.path("iac/terraform/environments/private/vms.tf")).read_text()
        self.assertIn("protection_default = true", vms)
        modules = [b for b in vms.split("\nmodule ")[1:]]
        self.assertTrue(modules)
        for body in modules:
            body = body[: body.index("\n}\n")]
            if "pool_id        = local.pools." in body:
                self.assertRegex(body, r"protection +=.*local\.protection_default\)", body.splitlines()[0])

    def test_terraform_role_excludes_console_migrate_monitor_and_guest_exec(self):
        access = load_yaml(configuration.path("metadata/config/private/proxmox-access.yaml"))
        role = access["pve_custom_roles"]["GrumpylabTerraformVM"]
        for privilege in ("VM.Console", "VM.Migrate", "VM.Monitor"):
            self.assertNotIn(privilege, role)
        # No exec or file access
        # in guests; the provider only reads IP addresses via the agent.
        guest_agent = [p for p in role if p.startswith("VM.GuestAgent.")]
        self.assertEqual(guest_agent, ["VM.GuestAgent.Audit"])
        for target in access["pve_access_targets"].values():
            terraform = (target.get("identities") or {}).get("terraform")
            if not terraform:
                continue
            for acl in terraform["acls"]:
                if acl["path"] in ("/pool/production", "/pool/foundation", "/pool/agent-hosts"):
                    self.assertNotEqual(acl["role"], "PVEVMAdmin")

    @configuration.real_configuration  # this installation's root
    def test_infra_vms_take_pool_from_inventory_and_podman_is_workload(self):
        vms = (configuration.path("iac/terraform/environments/private/vms.tf")).read_text()
        self.assertIn('foundation = "foundation"', vms)
        self.assertIn('workload   = "production"', vms)
        for node in private_tf.vm_nodes(self.config):
            infra = vms[vms.index(f'module "infra_vm_{node}"'):]
            infra = infra[: infra.index("\n}\n")]
            infra = re.sub(r" +=", " =", infra)  # terraform fmt aligns the equals signs
            self.assertIn("pool_id = local.allowed_pools[each.value.pool]", infra)
            self.assertIn(f"providers = {{ proxmox = proxmox.{node} }}", infra)
            self.assertIn(f'local.infra_vms_by_node["{node}"]', infra)
        allowed = vms[vms.index("allowed_pools = {"):]
        allowed = allowed[: allowed.index("}")]
        self.assertRegex(allowed, r"foundation +=\s*local\.pools\.foundation\n")
        self.assertRegex(allowed, r"production +=\s*local\.pools\.workload\n")
        self.assertRegex(allowed, r'"agent-hosts" +=\s*local\.pools\.agents\n')
        self.assertIn('try(v.name_confirmed, false) == true', vms)
        self.assertIn('"${local.repo}/hosts/infra/infra-vms.yaml"', vms)
        for host in load_yaml(configuration.path("hosts/podman/hosts.yaml"))["podman_hosts"]:
            podman = vms[vms.index(f'module "{host["name"]}"'):]
            self.assertIn("pool_id = local.pools.workload", re.sub(r" +=", " =", podman[: podman.index("\n}\n")]))
        access = load_yaml(configuration.path("metadata/config/private/proxmox-access.yaml"))
        provider = access["pve_access_targets"][self.provider]
        self.assertEqual({"production", "foundation"} & {p["id"] for p in provider["pools"]}, {"production", "foundation"})

    @configuration.real_configuration  # this installation's root
    def test_infra_vms_are_planned_only_on_enabled_nodes(self):
        vms = (configuration.path("iac/terraform/environments/private/vms.tf")).read_text()
        # Every node it names is one this installation has.
        self.assertLessEqual(set(private_tf.vm_nodes(self.config)), set(self.nodes))
        self.assertIn("contains(local.vm_nodes, n)", vms)

    def test_make_plan_and_apply_targets_share_the_saved_plan_path(self):
        makefile = (ROOT / "Makefile").read_text()
        plan_target = re.search(
            r"(?m)^tf-plan-private:[^\n]*\n((?:\t[^\n]*\n)+)", makefile
        )
        apply_target = re.search(
            r"(?m)^tf-apply-private:[^\n]*\n((?:\t[^\n]*\n)+)", makefile
        )
        self.assertIsNotNone(plan_target)
        self.assertIsNotNone(apply_target)

        plan_path = re.search(r"scripts/private-tf plan -out=\$\(([^)]+)\)", plan_target.group(1))
        apply_path = re.search(r"scripts/private-tf apply \$\(([^)]+)\)", apply_target.group(1))
        self.assertIsNotNone(plan_path)
        self.assertIsNotNone(apply_path)
        self.assertEqual(plan_path.group(1), "PRIVATE_TF_PLAN")
        self.assertEqual(apply_path.group(1), "PRIVATE_TF_PLAN")
        default_path = re.search(r"(?m)^PRIVATE_TF_PLAN \?= (.+)$", makefile)
        self.assertIsNotNone(default_path)
        self.assertEqual(default_path.group(1), "private.tfplan")

    def _invoke_apply(
        self,
        arguments,
        *,
        answer="apply grumpyLab",
        plan_json=None,
        tty_path="/test/tty",
        fake_tty=True,
        stdin=None,
    ):
        events = []
        terminal = FakeTerminal(answer, events)
        if plan_json is None:
            plan_json = {"resource_changes": []}

        def fake_run(command, **kwargs):
            events.append("show-json" if "-json" in command else "show")
            self.assertEqual(kwargs["env"]["TF_VAR_proxmox_api_token_secret"], "test-token")
            if "-json" in command:
                return subprocess.CompletedProcess(command, 0, json.dumps(plan_json), "")
            return subprocess.CompletedProcess(command, 0, "Saved plan output\n", "")

        stdout = io.StringIO()
        stderr = io.StringIO()
        stdin_stream = stdin if stdin is not None else io.StringIO()
        with ExitStack() as patches:
            which = patches.enter_context(
                patch.object(private_tf.shutil, "which", return_value="/usr/bin/terraform")
            )
            credential_mock = patches.enter_context(
                patch.object(private_tf, "credentials", return_value=TEST_CREDENTIALS)
            )
            patches.enter_context(patch.object(private_tf, "ca_bundle", return_value="/test/ca.pem"))
            run = patches.enter_context(patch.object(private_tf.subprocess, "run", side_effect=fake_run))
            execvpe = patches.enter_context(patch.object(private_tf.os, "execvpe"))
            open_mock = None
            if fake_tty:
                open_mock = patches.enter_context(patch("builtins.open", return_value=terminal))

                def fake_flush(fd, queue):
                    self.assertEqual((fd, queue), (FAKE_TTY_FD, termios.TCIFLUSH))
                    events.append("tty-flush")

                patches.enter_context(patch.object(private_tf.termios, "tcflush", side_effect=fake_flush))
            patches.enter_context(patch.object(sys, "stdin", stdin_stream))
            with redirect_stdout(stdout), redirect_stderr(stderr):
                result = private_tf.main(["apply", *arguments], tty_path=tty_path)
        return {
            "result": result,
            "stdout": stdout.getvalue(),
            "stderr": stderr.getvalue(),
            "which": which,
            "credentials": credential_mock,
            "run": run,
            "execvpe": execvpe,
            "open": open_mock,
            "terminal": terminal,
            "stdin": stdin_stream,
            "events": events,
        }

    def test_apply_requires_an_interactive_terminal(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            result = self._invoke_apply(
                ["p.tfplan"],
                tty_path=str(Path(temp_dir) / "missing-tty"),
                fake_tty=False,
            )
        self.assertEqual(result["result"], 2)
        self.assertIn(
            "apply needs an interactive terminal; it cannot be confirmed from a pipe or by an agent",
            result["stderr"],
        )
        result["execvpe"].assert_not_called()

    def test_wrong_terminal_answer_does_not_apply(self):
        # Earlier answers, the node's name among them, no longer count.
        for answer in ("yes", "", "apply", f"apply {self.provider}", "apply grumpylab", "Apply grumpyLab",
                       " apply grumpyLab", "apply grumpyLab ", "apply grumpyLab now"):
            with self.subTest(answer=answer):
                result = self._invoke_apply(["p.tfplan"], answer=answer)
                self.assertEqual(result["result"], 1)
                self.assertIn("not applied", result["stderr"])
                result["execvpe"].assert_not_called()

    def test_correct_terminal_answer_applies_only_the_saved_plan(self):
        result = self._invoke_apply(["p.tfplan"])
        self.assertEqual(result["result"], 0)
        result["execvpe"].assert_called_once()
        executable, args, env = result["execvpe"].call_args.args
        self.assertEqual(executable, "terraform")
        self.assertEqual(
            args,
            ["terraform", f"-chdir={private_tf.TF_DIR}", "apply", "-input=false", "p.tfplan"],
        )
        self.assertNotIn("-auto-approve", args)
        self.assertEqual(
            result["run"].call_args_list[0].args[0],
            ["terraform", f"-chdir={private_tf.TF_DIR}", "show", "-no-color", "p.tfplan"],
        )
        self.assertEqual(
            result["run"].call_args_list[1].args[0],
            ["terraform", f"-chdir={private_tf.TF_DIR}", "show", "-json", "p.tfplan"],
        )
        self.assertEqual(
            [call.kwargs["env"] for call in result["run"].call_args_list],
            [env, env],
        )
        self.assertEqual(
            result["open"].call_args_list,
            [
                call("/test/tty", "r", encoding="utf-8"),
                call("/test/tty", "w", encoding="utf-8"),
            ],
        )
        self.assertEqual(
            result["terminal"].output,
            "Type 'apply grumpyLab' to apply this plan: ",
        )
        # What was typed before the prompt is dropped first.
        self.assertEqual(
            [event for event in result["events"] if event.startswith("tty-")],
            ["tty-flush", "tty-write", "tty-read"],
        )

    @staticmethod
    def _read_until(master, text, timeout=10.0):
        """What the terminal showed, read until it shows text (or the time is up)."""
        deadline = time.monotonic() + timeout
        shown = b""
        while text.encode() not in shown:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([master], [], [], remaining)[0]:
                break
            shown += os.read(master, 4096)
        return shown.decode()

    def _invoke_apply_on_pty(self, answer, *, typed_early=None):
        """Run the gate against a real pseudo-terminal, which is not seekable.

        The answer is typed once the prompt is on the terminal, as a person
        would; typed_early is typed before the gate starts.
        """
        # If this process leads its session, the gate's open makes the pty its
        # controlling terminal, and closing the master would then send SIGHUP.
        previous_sighup = signal.signal(signal.SIGHUP, signal.SIG_IGN)
        master, slave = pty.openpty()
        result = {}
        try:
            shown = ""
            if typed_early is not None:
                os.write(master, typed_early.encode())
                # The echo shows the terminal holds the line before the gate starts.
                shown += self._read_until(master, typed_early.rstrip("\n"))
            gate = threading.Thread(target=lambda: result.update(self._invoke_apply(
                ["p.tfplan"], tty_path=os.ttyname(slave), fake_tty=False)))
            gate.start()
            shown += self._read_until(master, APPLY_PROMPT)
            os.write(master, answer.encode())
            gate.join(10)
            self.assertFalse(gate.is_alive(), "the gate is still waiting for an answer")
        finally:
            os.close(master)
            os.close(slave)
            signal.signal(signal.SIGHUP, previous_sighup)
        result["prompt"] = shown
        return result

    def test_real_terminal_answer_applies_the_saved_plan(self):
        result = self._invoke_apply_on_pty("apply grumpyLab\n")
        self.assertEqual(result["result"], 0, result["stderr"])
        self.assertNotIn("interactive terminal", result["stderr"])
        self.assertIn("Type 'apply grumpyLab' to apply this plan: ", result["prompt"])
        result["execvpe"].assert_called_once()
        executable, args, _env = result["execvpe"].call_args.args
        self.assertEqual(executable, "terraform")
        self.assertEqual(
            args,
            ["terraform", f"-chdir={private_tf.TF_DIR}", "apply", "-input=false", "p.tfplan"],
        )

    def test_an_answer_typed_before_the_prompt_is_dropped(self):
        result = self._invoke_apply_on_pty("no\n", typed_early="apply grumpyLab\n")
        self.assertIn(APPLY_PROMPT, result["prompt"])
        self.assertEqual(result["result"], 1)
        self.assertIn("not applied", result["stderr"])
        result["execvpe"].assert_not_called()

    def test_a_file_is_not_a_terminal(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            answer_file = Path(temp_dir) / "answer"
            answer_file.write_text("apply grumpyLab\n")
            result = self._invoke_apply(["p.tfplan"], tty_path=str(answer_file), fake_tty=False)
        self.assertEqual(result["result"], 2)
        self.assertIn(private_tf.APPLY_TTY_ERROR, result["stderr"])
        result["execvpe"].assert_not_called()

    def test_wrong_answer_on_a_real_terminal_does_not_apply(self):
        result = self._invoke_apply_on_pty("yes\n")
        self.assertEqual(result["result"], 1)
        self.assertIn("not applied", result["stderr"])
        result["execvpe"].assert_not_called()

    def test_unopenable_terminal_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            missing = Path(temp_dir) / "missing-tty"
            for tty_path in (missing, Path(temp_dir)):
                with self.subTest(tty_path=tty_path):
                    result = self._invoke_apply(
                        ["p.tfplan"], tty_path=str(tty_path), fake_tty=False
                    )
                    self.assertEqual(result["result"], 2)
                    self.assertIn(private_tf.APPLY_TTY_ERROR, result["stderr"])
                    result["execvpe"].assert_not_called()
            self.assertFalse(missing.exists())

    def test_apply_rejects_missing_extra_and_forbidden_arguments_before_tool_use(self):
        invalid_arguments = [
            [],
            ["p.tfplan", "extra"],
            ["-auto-approve"],
            ["-target=x"],
            ["-target", "x"],
            ["-destroy"],
            ["-replace=x"],
            ["-var", "a=b"],
            ["-var-file=f"],
        ]
        for arguments in invalid_arguments:
            with self.subTest(arguments=arguments):
                result = self._invoke_apply(arguments)
                self.assertEqual(result["result"], 2)
                result["which"].assert_not_called()
                result["run"].assert_not_called()
                result["execvpe"].assert_not_called()
                result["open"].assert_not_called()

    def test_stdin_answer_cannot_replace_the_terminal(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            stdin = io.StringIO("apply grumpyLab\n")
            result = self._invoke_apply(
                ["p.tfplan"],
                tty_path=str(Path(temp_dir) / "missing-tty"),
                fake_tty=False,
                stdin=stdin,
            )
        self.assertEqual(result["result"], 2)
        self.assertEqual(stdin.tell(), 0)
        result["execvpe"].assert_not_called()

    def test_plan_is_shown_before_the_terminal_prompt(self):
        result = self._invoke_apply(["p.tfplan"])
        self.assertEqual(result["result"], 0)
        self.assertIn("Saved plan output", result["stdout"])
        self.assertLess(result["events"].index("show"), result["events"].index("tty-read"))
        self.assertLess(result["events"].index("show-json"), result["events"].index("tty-read"))

    def test_summary_counts_actions_and_warns_for_deletes(self):
        result = self._invoke_apply(
            ["p.tfplan"],
            plan_json={
                "resource_changes": [
                    {"change": {"actions": ["create"], "before": None, "after": {"pool_id": "production"}}},
                    {"change": {"actions": ["update"], "before": {}, "after": {}}},
                    {"change": {"actions": ["delete"], "before": {}, "after": None}},
                    {"change": {"actions": ["delete", "create"], "before": {}, "after": {}}},
                ]
            },
        )
        self.assertIn("Plan summary: create=1 update=1 delete=1 replace=1", result["stdout"])
        self.assertIn("WARNING: plan includes delete or replace changes", result["stdout"])

    def test_summary_warns_for_changes_in_foundation_pool(self):
        result = self._invoke_apply(
            ["p.tfplan"],
            plan_json={
                "resource_changes": [
                    {
                        "change": {
                            "actions": ["update"],
                            "before": {"pool_id": "foundation"},
                            "after": {"pool_id": "foundation"},
                        }
                    }
                ]
            },
        )
        self.assertIn("WARNING: plan includes changes to pool foundation", result["stdout"])


if __name__ == "__main__":
    unittest.main()
