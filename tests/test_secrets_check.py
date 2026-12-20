"""make secrets-check (core#118): where each declared secret comes from, never a value. Fakes only."""

import io
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import secrets_check  # noqa: E402
from agent_secrets import FetchedSet  # noqa: E402

VALUE = "fake-value-7Qz-never-printed"
MAKEFILE = (
    "dns-plan dns-apply: private export GRUMPYLAB_SECRETS = CLOUDFLARE_EMAIL CLOUDFLARE_TOKEN\n"
    "certificates-get: private export GRUMPYLAB_SECRETS = $(if $(ANSIBLE_CHECK),,CERT_TOKEN)\n"
    "ldap-ids-apply: private export GRUMPYLAB_SECRETS = LDAP_URI \\\n"
    "\t$(if $(findstring admin,$(LDAP_IDS_ARGS)),LDAP_ADMIN_PASSWORD,LDAP_BIND_PASSWORD)\n"
    "pve-read: private export GRUMPYLAB_SECRETS = AGENT_RO_TOKEN_SECRET_* BWS_ACCESS_TOKEN\n"
    "keys: private export GRUMPYLAB_SECRETS = KEY_PEM@KEY_FILE\n"
    "# comment: private export GRUMPYLAB_SECRETS = NOT_A_KEY\n"
    "other:\n\techo GRUMPYLAB_SECRETS = NOR_THIS\n"
)
CATALOG = {name: "main" for name in (
    "CLOUDFLARE_EMAIL", "CLOUDFLARE_TOKEN", "CERT_TOKEN", "LDAP_URI", "LDAP_ADMIN_PASSWORD",
    "LDAP_BIND_PASSWORD", "AGENT_RO_TOKEN_SECRET_NODE01", "AGENT_RO_TOKEN_SECRET_NODE02", "KEY_PEM")}


class Terminal(io.StringIO):
    def isatty(self):
        return True


class DeclarationTests(unittest.TestCase):
    def test_keys_and_their_targets(self):
        keys = secrets_check.declarations(MAKEFILE)
        self.assertEqual(keys["CLOUDFLARE_TOKEN"], {"dns-plan", "dns-apply"})
        self.assertEqual(keys["CERT_TOKEN"], {"certificates-get"})
        self.assertEqual(keys["KEY_PEM"], {"keys"})
        self.assertIn("LDAP_ADMIN_PASSWORD", keys)
        self.assertIn("LDAP_BIND_PASSWORD", keys)
        self.assertIn("AGENT_RO_TOKEN_SECRET_*", keys)

    def test_make_references_comments_and_recipes_are_no_keys(self):
        keys = secrets_check.declarations(MAKEFILE)
        for word in ("ANSIBLE_CHECK", "LDAP_IDS_ARGS", "KEY_FILE", "NOT_A_KEY", "NOR_THIS"):
            self.assertNotIn(word, keys)

    def test_prefixes_expand_through_the_catalog_and_the_token_is_left_out(self):
        keys = secrets_check.expand(secrets_check.declarations(MAKEFILE), CATALOG)
        self.assertIn("AGENT_RO_TOKEN_SECRET_NODE01", keys)
        self.assertIn("AGENT_RO_TOKEN_SECRET_NODE02", keys)
        self.assertNotIn("AGENT_RO_TOKEN_SECRET_*", keys)
        self.assertNotIn("BWS_ACCESS_TOKEN", keys)

    def test_the_real_makefile_declares_only_catalog_keys(self):
        catalog_file = ROOT / "tests/config/metadata/config/shared/secrets-manager-catalog.yaml"
        from secrets_manager_catalog import catalog_projects

        catalog = catalog_projects(catalog_file)
        keys = secrets_check.expand(secrets_check.declarations((ROOT / "Makefile").read_text()), catalog)
        self.assertIn("CLOUDFLARE_TOKEN", keys)
        self.assertEqual(sorted(key for key in keys if key not in catalog), [])


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.no_set = FetchedSet(Path(self.folder.name) / "no-set")
        self.keys = secrets_check.expand(secrets_check.declarations(MAKEFILE), CATALOG)
        self.asked = []

    def holders(self, found):
        def ask(names):
            self.asked.append(sorted(names))
            return {name: found.get(name, []) for name in names}
        return ask

    def run_report(self, environ=None, file_values=None, fetched=None, found=None, token=True):
        holders = self.holders(found if found is not None else {k: ["main"] for k in CATALOG}) if token else None
        return secrets_check.report(self.keys, environ or {}, file_values or {}, fetched or self.no_set,
                                    CATALOG, holders)

    def assert_no_value(self, lines):
        text = "\n".join(lines)
        self.assertNotIn(VALUE, text)
        self.assertNotIn(str(len(VALUE)), text)

    def test_all_from_secrets_manager_is_the_proof(self):
        lines, holds = self.run_report(file_values={"BWS_ACCESS_TOKEN": VALUE, "OPNSENSE_API_URL": "https://x"})
        self.assertTrue(holds)
        self.assertIn("every declared secret resolves without .env", lines[-1])
        self.assertTrue(any(line.startswith("CERT_TOKEN") and "Secrets Manager (main)" in line for line in lines))
        self.assert_no_value(lines)

    def test_a_secret_in_env_is_named_and_fails_the_proof(self):
        lines, holds = self.run_report(file_values={"CLOUDFLARE_TOKEN": VALUE, "STRAY_SECRET": VALUE})
        self.assertFalse(holds)
        self.assertTrue(any(line.startswith("CLOUDFLARE_TOKEN") and "  .env  " in line for line in lines))
        self.assertIn("still in .env, not a setting: CLOUDFLARE_TOKEN, STRAY_SECRET", lines)
        self.assertNotIn("CLOUDFLARE_TOKEN", self.asked[0])
        self.assert_no_value(lines)

    def test_placeholders_and_settings_in_env_are_not_leftovers(self):
        values = {"CLOUDFLARE_TOKEN": "replace-me", "BWS_PROJECT_ID": "x", "PROXMOX_API_URL_NODE01": "https://y",
                  "AGENT_RO_TOKEN_ID_NODE01": "agent-ro@pve!t", "BWS_ACCESS_TOKEN": VALUE}
        self.assertEqual(secrets_check.leftovers(values), [])

    def test_the_environment_wins_unless_it_is_the_env_file_copy(self):
        lines, _ = self.run_report(environ={"CLOUDFLARE_TOKEN": "other", "CERT_TOKEN": VALUE},
                                   file_values={"CLOUDFLARE_TOKEN": VALUE, "CERT_TOKEN": VALUE})
        self.assertTrue(any(line.startswith("CLOUDFLARE_TOKEN") and "environment" in line for line in lines))
        self.assertTrue(any(line.startswith("CERT_TOKEN") and "  .env  " in line for line in lines))
        self.assert_no_value(lines)

    def test_the_agent_set_comes_before_secrets_manager(self):
        folder = Path(self.folder.name) / "set"
        folder.mkdir()
        (folder / "CERT_TOKEN").write_text(VALUE)
        lines, _ = self.run_report(fetched=FetchedSet(folder))
        self.assertTrue(any(line.startswith("CERT_TOKEN") and "agent set" in line for line in lines))
        self.assertNotIn("CERT_TOKEN", self.asked[0])
        self.assert_no_value(lines)

    def test_missing_keys_are_named_with_the_reason(self):
        found = {k: ["main"] for k in CATALOG if k != "LDAP_URI"}
        found["KEY_PEM"] = ["main", "agents"]
        lines, holds = self.run_report(found=found)
        self.assertFalse(holds)
        self.assertTrue(any(line.startswith("LDAP_URI") and "not in Secrets Manager" in line for line in lines))
        self.assertTrue(any(line.startswith("KEY_PEM") and "2 times" in line for line in lines))

    def test_without_a_token_nothing_is_asked(self):
        lines, holds = self.run_report(token=False)
        self.assertFalse(holds)
        self.assertEqual(self.asked, [])
        self.assertTrue(all("wasn't asked" in line for line in lines if line.startswith("CERT_TOKEN")))

    def test_a_key_outside_the_catalog_is_not_asked(self):
        self.keys["UNKNOWN_KEY"] = {"x"}
        lines, holds = self.run_report()
        self.assertFalse(holds)
        self.assertTrue(any(line.startswith("UNKNOWN_KEY") and "not in the secrets catalog" in line for line in lines))
        self.assertNotIn("UNKNOWN_KEY", self.asked[0])


class TerminalTests(unittest.TestCase):
    def test_without_a_terminal_it_refuses_and_reads_nothing(self):
        stderr, sys.stderr = sys.stderr, io.StringIO()
        try:
            original = secrets_check.read_env
            secrets_check.read_env = lambda path: self.fail("read .env without a terminal")
            self.assertEqual(secrets_check.main(io.StringIO(), Terminal()), 2)
            self.assertEqual(secrets_check.main(Terminal(), io.StringIO()), 2)
            self.assertIn("operator's to run", sys.stderr.getvalue())
        finally:
            secrets_check.read_env = original
            sys.stderr = stderr


if __name__ == "__main__":
    unittest.main()
