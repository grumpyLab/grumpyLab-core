import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest import mock
from uuid import UUID


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from secrets_manager_catalog import PROJECT_SETTINGS, catalog_keys, catalog_projects, project_ids

ROOT = Path(__file__).resolve().parents[1]
import configuration  # noqa: E402  (the configuration the tests are given)
CATALOG = configuration.path("metadata/config/shared/secrets-manager-catalog.yaml")
MAIN = "00000000-0000-0000-0000-00000000000a"
AGENTS = "00000000-0000-0000-0000-00000000000b"


class CatalogTests(unittest.TestCase):
    def test_invalid_key_lists_are_rejected(self):
        examples = [
            "keys: []\n",
            "keys: [DUPLICATE, DUPLICATE]\n",
            "keys: [BAD-KEY]\n",
            "keys: [BWS_ACCESS_TOKEN]\n",
            "keys: [unfinished\n",
            "keys: [{name: ONE, project: sandbox}]\n",
            "keys: [{name: ONE, project: [agents]}]\n",
            "keys: [{name: ONE}]\n",
            "keys: [{name: ONE, project: agents, note: extra}]\n",
            "keys: [{name: BAD-KEY, project: agents}]\n",
            "keys: [{name: BWS_ACCESS_TOKEN, project: agents}]\n",
            "keys: [ONE, {name: ONE, project: agents}]\n",
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.yaml"
            for content in examples:
                with self.subTest(content=content):
                    path.write_text(content)
                    with self.assertRaises(ValueError):
                        catalog_keys(path)

    def test_valid_catalog_preserves_key_case(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.yaml"
            path.write_text("keys: [TF_VAR_example_token_id, CLOUDFLARE_TOKEN]\n")
            self.assertEqual(catalog_keys(path), ["TF_VAR_example_token_id", "CLOUDFLARE_TOKEN"])

    def test_plain_names_belong_to_main(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.yaml"
            path.write_text("keys: [ONE, {name: TWO, project: agents}, {name: THREE, project: main}]\n")
            self.assertEqual(catalog_projects(path), {"ONE": "main", "TWO": "agents", "THREE": "main"})
            self.assertEqual(catalog_keys(path), ["ONE", "TWO", "THREE"])

    def test_every_key_of_this_lab_names_its_project(self):
        import yaml

        entries = yaml.safe_load(CATALOG.read_text())["keys"]
        plain = [entry for entry in entries if not isinstance(entry, dict)]
        self.assertEqual(plain, [], "name the project of every key: {name: KEY, project: main}")
        self.assertEqual(set(catalog_projects(CATALOG).values()), set(PROJECT_SETTINGS))

    @configuration.real_configuration  # this installation's approved list
    def test_agents_keys_match_the_approved_list(self):
        import yaml

        # The list is optional (configuration-layout.tsv): without it there is nothing to compare,
        # and the check passes rather than skips, because a skip fails make config-check.
        path = configuration.path("metadata/config/private/agent-secrets.yaml")
        if not path.exists():
            return
        approved = yaml.safe_load(path.read_text())["agents_project_keys"]
        self.assertTrue(approved)
        agents = [key for key, project in catalog_projects(CATALOG).items() if project == "agents"]
        self.assertEqual(sorted(agents), sorted(approved))


class ProjectSettingTests(unittest.TestCase):
    def ids(self, file_values, environ=None):
        with mock.patch.dict(os.environ, environ or {}, clear=True):
            return project_ids(file_values)

    def test_agents_project_is_optional(self):
        for unset in ({}, {"BWS_PROJECT_ID_AGENTS": ""}, {"BWS_PROJECT_ID_AGENTS": "replace-with-project-id"}):
            with self.subTest(unset=unset):
                self.assertEqual(self.ids({"BWS_PROJECT_ID": MAIN, **unset}), {"main": UUID(MAIN)})

    def test_environment_wins_over_the_file_unless_empty(self):
        values = {"BWS_PROJECT_ID": MAIN, "BWS_PROJECT_ID_AGENTS": MAIN}
        self.assertEqual(self.ids(values, {"BWS_PROJECT_ID": "", "BWS_PROJECT_ID_AGENTS": AGENTS}),
                         {"main": UUID(MAIN), "agents": UUID(AGENTS)})

    def test_bad_settings_are_rejected_by_name(self):
        cases = [
            ({}, "^BWS_PROJECT_ID must be a project UUID$"),
            ({"BWS_PROJECT_ID_AGENTS": AGENTS}, "^BWS_PROJECT_ID must be a project UUID$"),
            ({"BWS_PROJECT_ID": MAIN, "BWS_PROJECT_ID_AGENTS": "oops"}, "^BWS_PROJECT_ID_AGENTS must be a project UUID$"),
            ({"BWS_PROJECT_ID": MAIN, "BWS_PROJECT_ID_AGENTS": MAIN.upper()}, "must be different projects"),
        ]
        for values, message in cases:
            with self.subTest(values=values), self.assertRaisesRegex(ValueError, message):
                self.ids(values)

    def test_settings_are_listed_and_the_unused_one_is_gone(self):
        makefile = (ROOT / "Makefile").read_text()
        operator_vars = makefile.split("OPERATOR_ENV_VARS :=", 1)[1].split("\n\n", 1)[0].split()
        example = (ROOT / ".env.example").read_text()
        for name in PROJECT_SETTINGS.values():
            self.assertIn(name, operator_vars)
            self.assertIn(f"\n{name}=\n", example)
        for text in (makefile, example):
            self.assertNotIn("SANDBOX_BWS_PROJECT_ID", text)


if __name__ == "__main__":
    unittest.main()
