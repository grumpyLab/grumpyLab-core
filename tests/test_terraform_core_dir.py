"""The Terraform roots in a configuration tree of their own find the core's modules
through TF_VAR_core_dir (docs/specifications/technical-specification.md#terraform-roots-and-modules).

The roots and the configuration files they read are copied, as git tracks them,
into a folder outside the checkout; `make tf-check` then runs against that copy.
Nothing reaches a live system: init runs with -backend=false, and no state, saved
plan or terraform.tfvars is copied or read.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import configuration  # noqa: E402  (the configuration the tests are given)
from checkout_paths import CONFIG_PATHS, MARKER  # noqa: E402

ROOTS = ("private", "agent-sandbox")
ENVIRONMENTS = "iac/terraform/environments"


def provider_mirror(folder: Path) -> Path | None:
    """A Terraform CLI configuration that installs providers from this checkout's
    roots, so the test needs no registry. None when they were never initialised
    (a fresh clone): Terraform then downloads them, as make tf-check does."""
    mirror = folder / "mirror"
    for root in ROOTS:
        providers = configuration.path(ENVIRONMENTS) / root / ".terraform/providers"
        for version in providers.glob("*/*/*/*/*"):  # host/namespace/type/version/platform
            target = mirror / version.relative_to(providers)
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.symlink_to(version.resolve())
    if not mirror.is_dir():
        return None
    config = folder / "terraformrc"
    config.write_text(f'provider_installation {{\n  filesystem_mirror {{\n    path = "{mirror}"\n  }}\n}}\n')
    return config


@unittest.skipUnless(shutil.which("terraform"), "terraform is in the toolbox image")
class SeparateRootsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls.directory.name).resolve()
        cls.config = cls.tmp / "config"
        cls.config.mkdir()
        (cls.config / MARKER).write_text("example: false\n")
        if configuration.OWN:  # this checkout's configuration, the files Git knows
            prefixes = [p for p in CONFIG_PATHS if p != MARKER]
            listed = subprocess.run(["git", "-c", f"safe.directory={ROOT}", "ls-files", "-z", "--", *prefixes],
                                    cwd=ROOT, capture_output=True, text=True, check=True).stdout
            for name in filter(None, listed.split("\0")):
                (cls.config / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / name, cls.config / name)
        else:  # a core alone: its test data, roots included
            shutil.copytree(configuration.TEST_DATA, cls.config, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns(".terraform", MARKER))
        cls.env = {"PATH": os.environ["PATH"], "HOME": str(cls.tmp), "TMPDIR": str(cls.tmp),
                   "GRUMPYLAB_CONFIG_DIR": str(cls.config), "GRUMPYLAB_TOOLBOX": "1"}
        rc = provider_mirror(cls.tmp)
        if rc:
            cls.env["TF_CLI_CONFIG_FILE"] = str(rc)

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def terraform(self, root, *args, core_dir=None):
        env = dict(self.env)
        if core_dir is not None:
            env["TF_VAR_core_dir"] = core_dir
        return subprocess.run(["terraform", f"-chdir={self.config / ENVIRONMENTS / root}", *args],
                              env=env, capture_output=True, text=True, timeout=300, check=False)

    def test_make_tf_check_on_the_copy(self):
        result = subprocess.run(["make", "--no-print-directory", "tf-check"], cwd=ROOT, env=self.env,
                                capture_output=True, text=True, timeout=600, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.count("The configuration is valid."), 2, result.stdout)
        for root in ROOTS:
            with self.subTest(root=root):
                folder = self.config / ENVIRONMENTS / root
                self.assertIn(f"-chdir='{folder}'", result.stdout)
                # Used in place: the module is recorded relative to the root, never copied.
                modules = json.loads((folder / ".terraform/modules/modules.json").read_text())["Modules"]
                dirs = {m["Dir"] for m in modules if m["Key"]}
                self.assertEqual(dirs, {os.path.relpath(ROOT, folder) + "/iac/terraform/modules/proxmox-vm"})
                self.assertEqual(sorted(p.name for p in (folder / ".terraform/modules").iterdir()), ["modules.json"])

    def test_a_missing_or_wrong_core_dir_is_refused(self):
        cases = {
            "missing": (None, "core_dir"),
            "absolute": (str(ROOT), "must be the core checkout relative to this root"),
            "not ../": ("core", "must be the core checkout relative to this root"),
            "wrong folder": ("../../../../nowhere", "../../../../nowhere"),
        }
        for root in ROOTS:
            for name, (value, message) in cases.items():
                with self.subTest(root=root, case=name):
                    result = self.terraform(root, "init", "-no-color", "-backend=false", "-input=false", "-lockfile=readonly",
                                            core_dir=value)
                    self.assertNotEqual(result.returncode, 0, result.stdout)
                    self.assertIn(message, " ".join((result.stdout + result.stderr).split()))


if __name__ == "__main__":
    unittest.main()
