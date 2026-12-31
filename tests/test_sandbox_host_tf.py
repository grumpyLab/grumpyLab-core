"""Checks for scripts/sandbox-host-tf (docs/runbooks/agent-sandbox.md#rebuild-the-sandbox-host)."""

import contextlib
import io
import importlib.util
from importlib.machinery import SourceFileLoader
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
_loader = SourceFileLoader("sandbox_host_tf", str(ROOT / "scripts/sandbox-host-tf"))
TF = importlib.util.module_from_spec(importlib.util.spec_from_loader("sandbox_host_tf", _loader))
_loader.exec_module(TF)
RESOURCE = re.compile(r'^resource "([^"]+)" "([^"]+)"', re.M)
import configuration  # noqa: E402  (the configuration the tests are given)

# sandbox-host-tf refuses an example configuration: its runs use a live copy, with fakes only.
_LIVE = contextlib.ExitStack()


def setUpModule():
    configuration.live_copy(_LIVE)


def tearDownModule():
    _LIVE.close()


class RebuildTests(unittest.TestCase):
    def test_a_rebuild_replaces_every_resource_of_the_sandbox_host(self):
        """Proxmox VE deletes the firewall configuration with the VM, so a resource left out would be missing after it."""
        own = {".".join(m) for m in RESOURCE.findall((configuration.path(TF.TF_REL) / "main.tf").read_text())}
        module = {"module.sandbox_host." + ".".join(m)
                  for m in RESOURCE.findall((ROOT / "iac/terraform/modules/proxmox-vm/main.tf").read_text())}
        self.assertEqual(set(TF.REBUILD), own | module)

    def test_rebuild_goes_only_with_plan_and_apply(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(TF.main(["init", "--rebuild"]), 2)


class RootTests(unittest.TestCase):
    def run_offline(self, command, environ):
        stderr = io.StringIO()
        with mock.patch.dict(os.environ, environ), \
                mock.patch.object(TF.shutil, "which", return_value="/usr/bin/terraform"), \
                mock.patch.object(TF.os, "execvpe") as execvpe, \
                contextlib.redirect_stderr(stderr):
            result = TF.main([command])
        args, env = execvpe.call_args.args[1:] if execvpe.called else (None, None)
        return result, args, env, stderr.getvalue()

    def test_the_root_and_the_core_dir(self):
        result, args, env, stderr = self.run_offline("init", {"TF_VAR_core_dir": "/elsewhere"})
        self.assertEqual(result, 0, stderr)
        root = Path(os.environ["GRUMPYLAB_CONFIG_DIR"]) / TF.TF_REL
        self.assertEqual(args[1], f"-chdir={root}")
        self.assertEqual(env["TF_VAR_core_dir"], os.path.relpath(ROOT.resolve(), root.resolve()))

    def test_terraform_trusts_only_the_pinned_ca(self):
        config = mock.MagicMock()
        config.sandbox = {"outer": {"target": "node01", "network": {"address": "192.0.2.70/24"}}, "inner": {"guest": {"public_key_env": "KEY"}}}
        config.target.return_value.ca_file = __file__  # any file that is there
        with mock.patch.object(TF, "Config", return_value=config), mock.patch.object(TF, "token_secret", return_value="s"):
            result, _, env, stderr = self.run_offline("plan", {"KEY": "ssh-ed25519 AAAA x"})
        self.assertEqual(result, 0, stderr)
        # Go reads the system's folder beside the file unless another one is named; this one is no folder.
        self.assertEqual((env["SSL_CERT_FILE"], env["SSL_CERT_DIR"]), (__file__, "/dev/null"))

    def test_an_example_configuration_is_refused(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config = Path(temp_dir).resolve()
            (config / "grumpylab-config.yaml").write_text("example: true\n")
            (config / TF.TF_REL).mkdir(parents=True)
            for command in ("init", "plan", "apply"):
                with self.subTest(command=command):
                    result, args, _, stderr = self.run_offline(command, {"GRUMPYLAB_CONFIG_DIR": str(config)})
                    self.assertEqual(result, 2)
                    self.assertIsNone(args)
                    self.assertIn("is an example", stderr)


if __name__ == "__main__":
    unittest.main()
