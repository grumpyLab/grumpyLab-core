"""make config-check: a configuration tree against the core's layout list (core#10). Invented trees."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
import configuration  # noqa: E402  (the configuration the tests are given)
sys.path.insert(0, str(ROOT / "scripts"))
import config_check  # noqa: E402

LAYOUT = """# comment
hosts/infra/infra-vms.yaml\trequired
hosts/storage/*.yaml\toptional
metadata/config/private/ssh/**\toptional
**/README.md\toptional
"""


class ConfigCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.tmp / "layout.tsv").write_text(LAYOUT)
        self.layout = config_check.read_layout(self.tmp / "layout.tsv")
        self.tree = self.tmp / "tree"

    def add(self, *names):
        for name in names:
            (self.tree / name).parent.mkdir(parents=True, exist_ok=True)
            (self.tree / name).write_text("x\n")

    def test_a_tree_that_matches_passes(self):
        self.add("hosts/infra/infra-vms.yaml", "hosts/storage/nas01.yaml", "metadata/config/private/ssh/a/b.conf",
                 "hosts/README.md")
        self.assertEqual(config_check.check(self.tree, self.layout), [])

    def test_a_missing_required_path_is_refused(self):
        self.add("hosts/storage/nas01.yaml")
        self.assertEqual(config_check.check(self.tree, self.layout),
                         ["missing required path: hosts/infra/infra-vms.yaml"])

    def test_an_unknown_path_is_refused(self):
        self.add("hosts/infra/infra-vms.yaml", "hosts/storage/deeper/nas01.yaml", "metadata/networks/x.yaml")
        self.assertEqual(config_check.check(self.tree, self.layout), [
            "unknown path (not in metadata/configuration-layout.tsv): hosts/storage/deeper/nas01.yaml",
            "unknown path (not in metadata/configuration-layout.tsv): metadata/networks/x.yaml"])

    def test_the_patch_tests_record_is_a_known_path(self):
        """make sandbox-host-patch-test writes one file a day, to be committed."""
        import patch_sets

        path = f"{patch_sets.DIRECTORY}/2026-12-20.yaml"
        self.assertTrue(any(regex.match(path) for _, _, regex in config_check.read_layout()), path)

    def test_a_machine_of_no_known_kind_has_a_place(self):
        known = config_check.read_layout()
        for path, wanted in (("hosts/other/windows.yaml", True), ("hosts/other/deeper/x.yaml", False), ("hosts/windows/x.yaml", False)):
            self.assertEqual(any(regex.match(path) for _, _, regex in known), wanted, path)

    def test_a_program_that_terraform_fetched_is_not_searched_for_hashes(self):
        """Only a tree without Git lists it at all."""
        path = self.tree / "iac/terraform/environments/private/.terraform/providers/x"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"\x00$6$" + b"a" * 30)
        self.assertFalse([error for error in config_check.check(self.tree, self.layout) if "hash" in error])

    def test_a_password_hash_is_refused_and_not_shown(self):
        name = "hosts/infra/infra-vms.yaml"
        body = "abcdefghijklmnopqrstuv"
        for value in (f"$6${body}", f"$y$j9T${body}", f"$2b$12${body}", "{SSHA}" + body, "{SSHA512}" + body, "{CRYPT}$6$" + body):
            with self.subTest(value[:7]):
                self.add(name)
                (self.tree / name).write_text(f"password: '{value}'\n")
                [error] = config_check.check(self.tree, self.layout)
                self.assertIn(f"{name} holds a password's hash", error)
                self.assertNotIn(body, error)
        for harmless in ("scheme: '{SSHA}'", "cost: $6", "image: x@sha256:" + "a" * 64, "text: 'costs $5$ or $6$ each'"):
            (self.tree / name).write_text(harmless + "\n")
            self.assertEqual(config_check.check(self.tree, self.layout), [], harmless)

    def test_core_files_beside_the_configuration_are_not_looked_at(self):
        self.add("hosts/infra/infra-vms.yaml", "scripts/x.py", "metadata/config/shared/templates/t.yaml")
        self.assertEqual(config_check.check(self.tree, self.layout), [])

    def test_the_dns_tokens_file_needs_a_folder_of_its_own(self):
        name = "metadata/config/private/certificates.yaml"
        self.add(name)
        for file, errors in (("/etc/dns-token.ini", 1), ("/etc/cert_get_put/credentials", 0), ("''", 0), ("'{{ worked_out }}'", 0)):
            (self.tree / name).write_text(f"cert_get_put_dns_credentials_file: {file}\n")
            found = config_check.token_folder(self.tree)
            self.assertEqual(len(found), errors, file)
            self.assertLessEqual(set(found), set(config_check.check(self.tree, self.layout)))
        (self.tree / name).write_text("cert_get_put_dns_credentials_file: /etc/dns-token.ini\n")
        self.assertIn("certificates.yaml: cert_get_put_dns_credentials_file is in /etc, which only root could use afterwards; name a file in a folder "
                      "of its own, such as /etc/cert_get_put/credentials", config_check.token_folder(self.tree))

    def test_the_layout_needs_required_or_optional(self):
        (self.tmp / "bad.tsv").write_text("hosts/x.yaml\tmaybe\n")
        with self.assertRaisesRegex(ValueError, "required or optional"):
            config_check.read_layout(self.tmp / "bad.tsv")

    def test_the_layout_is_sorted_and_this_checkout_matches_it(self):
        lines = [line for line in config_check.LAYOUT.read_text().splitlines() if line and not line.startswith("#")]
        self.assertEqual(lines, sorted(lines))
        # This checkout's own configuration, or its test data in a core alone.
        run = subprocess.run([sys.executable, str(ROOT / "scripts/config_check.py"), str(configuration.CONFIG)],
                             capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)


    def test_the_tests_own_configuration_matches_it(self):
        self.assertEqual(config_check.check(ROOT / "tests/config"), [])

    def test_the_tests_own_configuration_validates(self):
        import os

        run = subprocess.run([sys.executable, str(ROOT / "scripts/validate-config.py")], capture_output=True, text=True,
                             env={**os.environ, "GRUMPYLAB_CONFIG_DIR": str(ROOT / "tests/config")})
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)


if __name__ == "__main__":
    unittest.main()
