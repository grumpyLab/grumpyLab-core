"""Secrets fetched at runtime (secrets/README.md#runtime-retrieval): no Bitwarden, invented values."""

import importlib.util
from importlib.machinery import SourceFileLoader
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
import configuration  # noqa: E402  (the configuration the tests are given)
sys.path.insert(0, str(ROOT / "scripts"))

import operator_env  # noqa: E402
import secrets_runtime  # noqa: E402
from proxmox_config import ConfigError, Identity, token_secret  # noqa: E402
from secrets_manager_catalog import catalog_projects  # noqa: E402

CATALOG = configuration.path("metadata/config/shared/secrets-manager-catalog.yaml")
MAIN = "00000000-0000-4000-8000-000000000001"
AGENTS = "00000000-0000-4000-8000-000000000002"
SETTINGS = {"BWS_ACCESS_TOKEN": "0.read-token", "BWS_PROJECT_ID": MAIN, "BWS_PROJECT_ID_AGENTS": AGENTS}


class FetchTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        # The toolbox has the real settings; no test here may see them.
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        for name in SETTINGS:
            os.environ.pop(name, None)

        def retrieve(catalog, token, projects):
            self.calls.append((catalog, token, {k: str(v) for k, v in projects.items()}))
            return {key: f"value-of-{key}" for key in catalog}

        self.retrieve = retrieve

    def test_each_key_is_fetched_from_its_own_project_with_the_token(self):
        values = secrets_runtime.fetch(["CLOUDFLARE_TOKEN", "SANDBOX_TOKEN_SECRET", "CLOUDFLARE_TOKEN"], SETTINGS,
                                       retrieve=self.retrieve)
        self.assertEqual(values, {"CLOUDFLARE_TOKEN": "value-of-CLOUDFLARE_TOKEN",
                                  "SANDBOX_TOKEN_SECRET": "value-of-SANDBOX_TOKEN_SECRET"})
        [(catalog, token, projects)] = self.calls
        self.assertEqual(catalog, {"CLOUDFLARE_TOKEN": "main", "SANDBOX_TOKEN_SECRET": "agents"})
        self.assertEqual(token, "0.read-token")
        self.assertEqual(projects, {"main": MAIN, "agents": AGENTS})

    def test_the_given_settings_count_not_the_process_environment(self):
        other = "00000000-0000-4000-8000-000000000009"
        with mock.patch.dict(os.environ, {"BWS_ACCESS_TOKEN": "0.other", "BWS_PROJECT_ID": other}):
            secrets_runtime.fetch(["CLOUDFLARE_TOKEN"], SETTINGS, retrieve=self.retrieve)
        [(_, token, projects)] = self.calls
        self.assertEqual((token, projects), ("0.read-token", {"main": MAIN, "agents": AGENTS}))

    def test_nothing_is_asked_for_nothing(self):
        self.assertEqual(secrets_runtime.fetch([], {}, retrieve=self.retrieve), {})
        self.assertEqual(self.calls, [])

    def test_a_key_outside_the_catalog_is_refused(self):
        with self.assertRaisesRegex(secrets_runtime.SecretsUnavailable, "not in the secrets catalog: HOME_MADE"):
            secrets_runtime.fetch(["HOME_MADE"], SETTINGS, retrieve=self.retrieve)
        self.assertEqual(self.calls, [])

    def test_without_a_token_it_names_the_keys_and_the_token(self):
        with self.assertRaisesRegex(secrets_runtime.SecretsUnavailable,
                                    "not set: CLOUDFLARE_TOKEN; BWS_ACCESS_TOKEN is not set either"):
            secrets_runtime.fetch(["CLOUDFLARE_TOKEN"], {"BWS_ACCESS_TOKEN": "replace-me"}, retrieve=self.retrieve)

    def test_a_failure_names_keys_never_values(self):
        def failing(catalog, token, projects):
            raise ValueError("Secrets Manager key(s) missing: CLOUDFLARE_TOKEN")

        with self.assertRaises(secrets_runtime.SecretsUnavailable) as caught:
            secrets_runtime.fetch(["CLOUDFLARE_TOKEN"], SETTINGS, retrieve=failing)
        self.assertIn("could not fetch CLOUDFLARE_TOKEN: Secrets Manager key(s) missing", str(caught.exception))
        self.assertNotIn("0.read-token", str(caught.exception))

    def test_no_sdk_says_where_to_run_it(self):
        def missing_sdk(catalog, token, projects):
            raise ImportError("No module named 'bitwarden_sdk'")

        with self.assertRaisesRegex(secrets_runtime.SecretsUnavailable, "run this in the toolbox"):
            secrets_runtime.fetch(["CLOUDFLARE_TOKEN"], SETTINGS, retrieve=missing_sdk)


class DeclaredTests(unittest.TestCase):
    def test_only_missing_keys_are_needed(self):
        env = {"GRUMPYLAB_SECRETS": "CLOUDFLARE_EMAIL CLOUDFLARE_TOKEN", "CLOUDFLARE_EMAIL": "a@example.test",
               "CLOUDFLARE_TOKEN": "replace-me"}
        self.assertEqual(operator_env.declared_needs(env), ["CLOUDFLARE_TOKEN"])
        self.assertEqual(operator_env.declared_needs({}), [])

    def test_a_key_for_a_file_is_needed_only_without_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = Path(tmp) / "key"
            env = {"GRUMPYLAB_SECRETS": "ANSIBLE_PRIVATE_KEY_B64@ANSIBLE_PRIVATE_KEY_FILE",
                   "ANSIBLE_PRIVATE_KEY_FILE": str(key)}
            self.assertEqual(operator_env.declared_needs(env), ["ANSIBLE_PRIVATE_KEY_B64"])
            key.write_text("")
            self.assertEqual(operator_env.declared_needs(env), ["ANSIBLE_PRIVATE_KEY_B64"])
            key.write_text("key")
            self.assertEqual(operator_env.declared_needs(env), [])

    def test_a_bad_declaration_stops(self):
        for word in ("lower", "KEY@", "KEY@lower", "A-B", "KEY*@FILE", "BWS_ACCESS_TOKEN@FILE", "*",
                     "A*", "CLOUDFLARE_*", "CLOUDFLARE_TOKEN*", "TERRAFORM_TOKEN_*", "SECRET*"):
            with self.subTest(word=word), self.assertRaises(ValueError):
                operator_env.declared_needs({"GRUMPYLAB_SECRETS": word})

    def test_a_prefix_and_the_token_are_never_fetched(self):
        env = {"GRUMPYLAB_SECRETS": "TERRAFORM_TOKEN_SECRET_* BWS_ACCESS_TOKEN CLOUDFLARE_TOKEN"}
        self.assertEqual(operator_env.declared_needs(env), ["CLOUDFLARE_TOKEN"])

    def test_the_settings_serve_the_fetch_but_the_environment_wins(self):
        env = {"GRUMPYLAB_SECRETS": "CLOUDFLARE_TOKEN", "BWS_PROJECT_ID": "from-caller"}
        with mock.patch.object(secrets_runtime, "fetch", return_value={"CLOUDFLARE_TOKEN": "fetched"}) as fetch:
            operator_env.add_declared_secrets(env, {"BWS_ACCESS_TOKEN": "file-token", "BWS_PROJECT_ID": "from-file"})
        fetch.assert_called_once_with(["CLOUDFLARE_TOKEN"], {"GRUMPYLAB_SECRETS": "CLOUDFLARE_TOKEN",
                                                             "BWS_PROJECT_ID": "from-caller",
                                                             "BWS_ACCESS_TOKEN": "file-token"})
        self.assertNotIn("BWS_ACCESS_TOKEN", env)

    def test_fetched_values_join_the_environment(self):
        env = {"GRUMPYLAB_SECRETS": "CLOUDFLARE_TOKEN OPNSENSE_API_KEY", "OPNSENSE_API_KEY": "set"}
        with mock.patch.object(secrets_runtime, "fetch", return_value={"CLOUDFLARE_TOKEN": "fetched"}) as fetch:
            operator_env.add_declared_secrets(env)
        fetch.assert_called_once_with(["CLOUDFLARE_TOKEN"], {"GRUMPYLAB_SECRETS": "CLOUDFLARE_TOKEN OPNSENSE_API_KEY",
                                                             "OPNSENSE_API_KEY": "set"})
        self.assertEqual(env["CLOUDFLARE_TOKEN"], "fetched")
        self.assertEqual(env["OPNSENSE_API_KEY"], "set")


class TokenSecretTests(unittest.TestCase):
    identity = Identity(name="reader", user="reader@pve", token="t", secret_env="AGENT_RO_TOKEN_SECRET_NODE01")

    def test_the_environment_wins(self):
        fetch = mock.Mock()
        self.assertEqual(token_secret(self.identity, {"AGENT_RO_TOKEN_SECRET_NODE01": "env"}, fetch=fetch), "env")
        fetch.assert_not_called()

    def test_without_a_bitwarden_token_the_message_stays(self):
        with self.assertRaisesRegex(ConfigError, r"^AGENT_RO_TOKEN_SECRET_NODE01 is not set \(token "):
            token_secret(self.identity, {}, fetch=mock.Mock())

    def test_with_a_bitwarden_token_the_one_secret_is_fetched(self):
        fetch = mock.Mock(return_value={"AGENT_RO_TOKEN_SECRET_NODE01": "fetched\n"})
        self.assertEqual(token_secret(self.identity, SETTINGS, fetch=fetch), "fetched")
        fetch.assert_called_once_with(["AGENT_RO_TOKEN_SECRET_NODE01"], SETTINGS)

    def test_a_failed_fetch_is_a_config_error(self):
        fetch = mock.Mock(side_effect=secrets_runtime.SecretsUnavailable("could not fetch X: no"))
        with self.assertRaisesRegex(ConfigError, "could not fetch X: no"):
            token_secret(self.identity, SETTINGS, fetch=fetch)


class RunnerTests(unittest.TestCase):
    def test_the_tests_never_get_the_operators_settings(self):
        loader = SourceFileLoader("run_tests", str(ROOT / "scripts/run-tests.py"))
        runner = importlib.util.module_from_spec(importlib.util.spec_from_loader("run_tests", loader))
        loader.exec_module(runner)
        environ = {**SETTINGS, "PATH": "/bin", "GRUMPYLAB_ENV_FILE": "/work/.env"}
        runner.drop_operator_settings(environ)
        self.assertEqual(environ, {"PATH": "/bin", "GRUMPYLAB_ENV_FILE": os.devnull,
                                   "GRUMPYLAB_AGENT_SECRETS": os.path.join(os.devnull, "grumpylab-agent-secrets")})
        self.assertFalse(Path(environ["GRUMPYLAB_AGENT_SECRETS"]).exists())
        self.assertEqual(operator_env.read_env(Path(os.devnull)), {})


class MakefileTests(unittest.TestCase):
    DECLARATION = re.compile(r"^([a-z$][a-zA-Z0-9 ()_-]*): private export GRUMPYLAB_SECRETS = (.*?)$", re.M)
    LIST = re.compile(r"^([A-Z][A-Z_]+) := (.*?)$", re.M)

    def setUp(self):
        self.text = (ROOT / "Makefile").read_text().replace("\\\n", " ")
        lists = dict(self.LIST.findall(self.text))

        def expand(words):
            return re.sub(r"\$\(([A-Z_]+)\)", lambda m: lists.get(m.group(1), m.group(0)), words)

        self.declarations = [(expand(targets), expand(words)) for targets, words in self.DECLARATION.findall(self.text)]

    def test_declared_keys_are_catalog_keys_and_targets_exist(self):
        catalog = catalog_projects(CATALOG)
        self.assertGreaterEqual(len(self.declarations), 14)
        for targets, words in self.declarations:
            for target in targets.split():
                self.assertRegex(self.text, rf"(?m)^([a-z0-9 -]* )?{re.escape(target)}( [a-z0-9 -]*)?:(?! private)", target)
            for name in re.findall(r"\b[A-Z][A-Z0-9_]+\*?", words.split("$(if")[0] + " " + words):
                if name in ("GRUMPYLAB_SECRETS", "LDAP_IDS_ARGS", "TEMPLATE_TARGET", "ANSIBLE_PRIVATE_KEY_FILE",
                            "BWS_ACCESS_TOKEN", "ANSIBLE_CHECK"):
                    continue
                if name.endswith("*"):
                    self.assertTrue(any(key.startswith(name[:-1]) for key in catalog), f"{targets}: {name}")
                else:
                    self.assertIn(name, catalog, f"{targets}: {name}")

    def test_the_proxmox_targets_declare_their_tokens(self):
        declared = {target: words for targets, words in self.declarations for target in targets.split()}
        for target, prefix in (("pve-read", "AGENT_RO_TOKEN_SECRET_*"), ("pve-host-key", "HOST_KEY_READER_TOKEN_SECRET_*"),
                               ("template-build", "TEMPLATE_BUILDER_TOKEN_SECRET_*"),
                               ("tf-plan-private", "TERRAFORM_TOKEN_SECRET_*"), ("sandbox-up", "SANDBOX_TOKEN_SECRET*"),
                               ("sandbox-up", "SANDBOX_OPERATOR_TOKEN_SECRET_*"),
                               # The sandbox tools read the outer node's firewall as agent-ro.
                               ("sandbox-host-check", "AGENT_RO_TOKEN_SECRET_*"),
                               ("proxmox-access-bootstrap", "TERRAFORM_TOKEN_SECRET_*")):
            with self.subTest(target=target):
                self.assertIn(prefix, declared.get(target, "").split())
                self.assertIn("BWS_ACCESS_TOKEN", declared[target].split())
        # converge-proxmox-node.yml doesn't include proxmox_access: no tokens.
        self.assertNotIn("proxmox-converge", declared)
        # TEMPLATE_TARGET=sandbox (sandbox-host-rebuild) builds with the sandbox's token.
        self.assertIn("$(if $(filter sandbox,$(TEMPLATE_TARGET)),SANDBOX_TOKEN_SECRET*)", declared["template-list"])

    def test_each_declared_family_matches_only_its_own_names(self):
        # A family's names differ only in a node suffix: a prefix never takes in another family.
        catalog = catalog_projects(CATALOG)
        words = " ".join(words for _, words in self.declarations)
        octodns = " ".join(re.findall(r'GRUMPYLAB_SECRETS\+?="([^"]*)"', (ROOT / "scripts/octodns").read_text()))
        self.assertEqual(octodns.split(), ["CLOUDFLARE_TOKEN", "INTERNAL_DNS_KEY_SECRET"])  # by name, so each is fetched
        self.assertLessEqual(set(octodns.split()), set(catalog))
        prefixes = set(re.findall(r"\b[A-Z][A-Z0-9_]+\*", words))
        self.assertGreaterEqual(len(prefixes), 6)
        for prefix in sorted(prefixes):
            with self.subTest(prefix=prefix):
                self.assertTrue(operator_env.PREFIX_NAME.fullmatch(prefix[:-1]))
                matched = [key for key in catalog if key.startswith(prefix[:-1])]
                self.assertTrue(matched)
                for key in matched:
                    self.assertRegex(key[len(prefix) - 1:], r"^[A-Z0-9]*$", key)

    def test_a_caller_can_neither_widen_nor_unfilter(self):
        self.assertIn("override GRUMPYLAB_ENV_ALL :=\nunexport GRUMPYLAB_ENV_ALL\n"
                      "override GRUMPYLAB_SECRETS :=\nexport GRUMPYLAB_SECRETS\n", self.text)
        wrapper = (ROOT / "scripts/octodns").read_text()
        self.assertIn("unset GRUMPYLAB_ENV_ALL", wrapper)
        self.assertNotIn("${GRUMPYLAB_SECRETS:-", wrapper)

    def test_every_secret_with_a_make_consumer_is_declared(self):
        declared = " ".join(words for _, words in self.declarations)
        for key in ("CLOUDFLARE_TOKEN", "INTERNAL_DNS_KEY_SECRET", "OPNSENSE_API_SECRET", "LDAP_READER_PASSWORD",
                    "LDAP_BIND_PASSWORD", "LDAP_ADMIN_PASSWORD", "ANSIBLE_PRIVATE_KEY_B64"):
            self.assertIn(key, declared)

    def test_a_declared_secret_that_cannot_be_had_stops_the_recipe(self):
        # A real make run through the repository's shell: one value from the env file, one missing.
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "env").write_text("CLOUDFLARE_EMAIL=a@example.test\n")
            (folder / "Makefile").write_text(
                f"SHELL := {ROOT}/scripts/make-env-shell\n"
                "both: private export GRUMPYLAB_SECRETS = CLOUDFLARE_EMAIL CLOUDFLARE_TOKEN\n"
                "one: private export GRUMPYLAB_SECRETS = CLOUDFLARE_EMAIL\n"
                "both one: ; @printf '%s' \"$$CLOUDFLARE_EMAIL\"\n")
            env = {key: value for key, value in os.environ.items()
                   if not key.startswith(("BWS_", "CLOUDFLARE_", "MAKE", "GRUMPYLAB_SECRETS"))}
            env["GRUMPYLAB_ENV_FILE"] = str(folder / "env")
            one = subprocess.run(["make", "-s", "-C", tmp, "one"], capture_output=True, text=True, env=env)
            both = subprocess.run(["make", "-s", "-C", tmp, "both"], capture_output=True, text=True, env=env)
        self.assertEqual((one.returncode, one.stdout), (0, "a@example.test"), one.stderr)
        self.assertNotEqual(both.returncode, 0)
        self.assertIn("not set: CLOUDFLARE_TOKEN; BWS_ACCESS_TOKEN is not set either", both.stderr)
        self.assertNotIn("a@example.test", both.stdout)


if __name__ == "__main__":
    unittest.main()
