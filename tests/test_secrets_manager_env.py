import contextlib
import importlib.util
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock
from uuid import UUID, uuid4


path = Path(__file__).resolve().parents[1] / "scripts/secrets-manager-env.py"
sys.path.insert(0, str(path.parent))
spec = importlib.util.spec_from_file_location("secrets_manager_env", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class FakeClient:
    def __init__(self, project_ids, secrets):
        self.project_ids = project_ids
        self.entries = secrets
        self.fetched = []

    def auth(self):
        return self

    def login_access_token(self, _token):
        return SimpleNamespace(success=True, data=None)

    def projects(self):
        return self

    def secrets(self):
        return self

    def get(self, identifier):
        if identifier in map(str, self.project_ids):
            return SimpleNamespace(success=True, data=SimpleNamespace(organization_id=uuid4()))
        secret = next((item for item in self.entries if str(item.id) == identifier), None)
        if secret is None:
            raise Exception(f"no access to {identifier}: sensitive-example")
        self.fetched.append(identifier)
        return SimpleNamespace(success=True, data=SimpleNamespace(value=secret.value))

    def list(self, _organization):
        return SimpleNamespace(success=True, data=SimpleNamespace(data=self.entries))


def secret(key, value, project_ids):
    return SimpleNamespace(id=uuid4(), key=key, value=value, project_ids=project_ids)


class SecretsManagerEnvTests(unittest.TestCase):
    def setUp(self):
        self.project = UUID("00000000-0000-0000-0000-000000000001")
        self.other = UUID("00000000-0000-0000-0000-000000000002")

    def test_retrieval_scopes_to_project_and_exact_keys(self):
        client = FakeClient([self.project], [
            secret("ONE", "one-value", [self.project]),
            secret("ONE_EXTRA", "other-key", [self.project]),
            secret("ONE", "other-project-value", [self.other]),
        ])
        sdk = SimpleNamespace(
            BitwardenClient=lambda _settings: client,
            DeviceType=SimpleNamespace(SDK="SDK"),
            client_settings_from_dict=lambda values: values,
        )
        with mock.patch.dict(module.sys.modules, {"bitwarden_sdk": sdk}):
            values = module.retrieve({"ONE": "main"}, "synthetic-token", {"main": self.project})
        self.assertEqual(values, {"ONE": "one-value"})
        self.assertEqual(len(client.fetched), 1)

    def test_retrieval_rejects_missing_ambiguous_and_empty(self):
        cases = [
            [secret("OTHER", "value", [self.project])],
            [secret("ONE", "first", [self.project]), secret("ONE", "second", [self.project])],
            [secret("ONE", "replace-me", [self.project])],
        ]
        for entries in cases:
            with self.subTest(entries=entries):
                client = FakeClient([self.project], entries)
                sdk = SimpleNamespace(
                    BitwardenClient=lambda _settings: client,
                    DeviceType=SimpleNamespace(SDK="SDK"),
                    client_settings_from_dict=lambda values: values,
                )
                with mock.patch.dict(module.sys.modules, {"bitwarden_sdk": sdk}):
                    with self.assertRaises(ValueError):
                        module.retrieve({"ONE": "main"}, "synthetic-token", {"main": self.project})

    def test_precedence_skips_empty_and_placeholder_file_values(self):
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "env"
            env.write_text("EMPTY=\nPLACEHOLDER=replace-me\nDIRECT=file-value\n")
            keys = dict.fromkeys(["EMPTY", "PLACEHOLDER", "DIRECT"], "main")
            values = {"EMPTY": "from-manager", "PLACEHOLDER": "from-manager", "DIRECT": "from-manager"}
            with mock.patch.dict(os.environ, {"DIRECT": "direct-value", "BWS_PROJECT_ID": str(self.project)}, clear=True):
                with mock.patch.object(module, "retrieve", return_value=values) as retrieve:
                    result = module.resolve(env, keys)
            retrieve.assert_called_once_with(
                {"EMPTY": "main", "PLACEHOLDER": "main"}, mock.ANY, {"main": self.project})
            self.assertEqual(result, {
                "EMPTY": "from-manager",
                "PLACEHOLDER": "from-manager",
                "DIRECT": "direct-value",
            })

    def test_sdk_errors_do_not_expose_details(self):
        client = FakeClient([self.project], [])
        client.login_access_token = mock.Mock(side_effect=ValueError("sensitive-example"))
        sdk = SimpleNamespace(
            BitwardenClient=lambda _settings: client,
            DeviceType=SimpleNamespace(SDK="SDK"),
            client_settings_from_dict=lambda values: values,
        )
        with mock.patch.dict(module.sys.modules, {"bitwarden_sdk": sdk}):
            with self.assertRaises(RuntimeError) as error:
                module.retrieve({"ONE": "main"}, "synthetic-token", {"main": self.project})
        self.assertNotIn("sensitive-example", str(error.exception))

    def test_sdk_unsuccessful_response_fails_without_exposing_error(self):
        client = FakeClient([self.project], [])
        client.login_access_token = mock.Mock(return_value=SimpleNamespace(
            success=False, error_message="sensitive-example",
        ))
        sdk = SimpleNamespace(
            BitwardenClient=lambda _settings: client,
            DeviceType=SimpleNamespace(SDK="SDK"),
            client_settings_from_dict=lambda values: values,
        )
        with mock.patch.dict(module.sys.modules, {"bitwarden_sdk": sdk}):
            with self.assertRaises(RuntimeError) as error:
                module.retrieve({"ONE": "main"}, "synthetic-token", {"main": self.project})
        self.assertNotIn("sensitive-example", str(error.exception))

    def test_a_failed_login_names_the_token_and_the_way_back(self):
        """Every use says so in the same words: an unattended run has nobody who could try it by hand."""
        for answer in ({"side_effect": OSError("sensitive-example")},
                       {"return_value": SimpleNamespace(success=False, error_message="sensitive-example")}):
            client = FakeClient([self.project], [])
            client.login_access_token = mock.Mock(**answer)
            sdk = SimpleNamespace(BitwardenClient=lambda _settings, client=client: client, DeviceType=SimpleNamespace(SDK="SDK"),
                                  client_settings_from_dict=lambda values: values)
            for use in (lambda: module.retrieve({"ONE": "main"}, "synthetic-token", {"main": self.project}),
                        lambda: module.holders(["ONE"], "synthetic-token", {"main": self.project}),
                        lambda: module.everywhere(["ONE"], "synthetic-token", {"main": self.project}),
                        lambda: module.retrieve_with_settings({"BWS_ACCESS_TOKEN": "synthetic-token", "BWS_PROJECT_ID": str(self.project)}, {"ONE": "main"})):
                with mock.patch.dict(module.sys.modules, {"bitwarden_sdk": sdk}), mock.patch.dict(os.environ, {}, clear=True), \
                        self.assertRaises(module.LoginFailed) as error:
                    use()
                said = str(error.exception)
                self.assertIn("BWS_ACCESS_TOKEN: the token has expired or was revoked, or the network is down", said)
                for hidden in ("sensitive-example", "synthetic-token"):
                    self.assertNotIn(hidden, said)
                way_back = path.parents[1] / said.rpartition(" ")[2]
                self.assertTrue(way_back.is_file(), way_back)

    def test_a_failed_logins_message_is_the_same_for_every_token_and_answer(self):
        """So it can hold no part of either, however the service or the SDK words its answer. Nor does a printed trace show the cause."""
        said = set()
        for token in ("0.11111111-aaaa.first:key==", "0.22222222-bbbb.second:other=="):
            for answer in ({"side_effect": RuntimeError(f"400 invalid_client {token}")}, {"side_effect": OSError("timed out")},
                           {"return_value": SimpleNamespace(success=False, error_message=f"refused {token[:12]}")}):
                client = FakeClient([self.project], [])
                client.login_access_token = mock.Mock(**answer)
                sdk = SimpleNamespace(BitwardenClient=lambda _settings, client=client: client, DeviceType=SimpleNamespace(SDK="SDK"),
                                      client_settings_from_dict=lambda values: values)
                with mock.patch.dict(module.sys.modules, {"bitwarden_sdk": sdk}), self.assertRaises(module.LoginFailed) as error:
                    module.logged_in(token)
                said.add(str(error.exception))
                self.assertTrue(error.exception.__suppress_context__)
        self.assertEqual(len(said), 1, said)

    def test_write_env_does_not_replace_direct_values_and_is_private(self):
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "env"
            env.write_text("# Keep operator notes\nKEEP=direct-value\nEMPTY=\nPLACEHOLDER=replace-me\n")
            module.write_env(env, {
                "KEEP": "manager-value", "EMPTY": "manager-empty", "PLACEHOLDER": "manager-placeholder",
            }, ["KEEP", "EMPTY", "PLACEHOLDER"])
            values = module.read_env(env)
            self.assertEqual(values["KEEP"], "direct-value")
            self.assertEqual(values["EMPTY"], "manager-empty")
            self.assertEqual(values["PLACEHOLDER"], "manager-placeholder")
            self.assertEqual(env.stat().st_mode & 0o777, 0o600)
            self.assertTrue(env.read_text().startswith("# Keep operator notes\n"))

    def test_write_env_rejects_multiline_values_without_modifying_file(self):
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "env"
            original = "EMPTY=\n"
            env.write_text(original)
            with self.assertRaisesRegex(ValueError, "EMPTY"):
                module.write_env(env, {"EMPTY": "line1\nline2"}, ["EMPTY"])
            self.assertEqual(env.read_text(), original)

    def test_missing_values_report_names_not_values(self):
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "env"
            env.write_text("")
            with mock.patch.object(module, "catalog_projects", return_value={"MISSING": "main"}):
                with mock.patch.object(module, "resolve", return_value={}):
                    with mock.patch.object(module.sys, "argv", ["secrets-manager-env.py"]):
                        error = io.StringIO()
                        with contextlib.redirect_stderr(error):
                            result = module.main()
            self.assertEqual(result, 1)
            self.assertIn("MISSING", error.getvalue())
            self.assertNotIn("value", error.getvalue().lower())

    def test_only_selects_required_keys_and_runs_command_without_values_in_argv(self):
        argv = ["secrets-manager-env.py", "--only", "ONE", "--", "consumer", "argument"]
        with mock.patch.object(module.sys, "argv", argv), \
             mock.patch.object(module, "catalog_projects", return_value={"ONE": "main", "TWO": "main"}), \
             mock.patch.object(module, "resolve", return_value={"ONE": "sensitive-test-value"}) as resolve, \
             mock.patch.object(module.os, "execvpe") as execute:
            module.main()
        self.assertEqual(resolve.call_args.args[1], {"ONE": "main"})
        self.assertEqual(execute.call_args.args[0:2], ("consumer", ["consumer", "argument"]))
        self.assertEqual(execute.call_args.args[2]["ONE"], "sensitive-test-value")

    def test_duplicate_assignments_fail(self):
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "env"
            env.write_text("ONE=value1\nONE=value2\n")
            with self.assertRaises(ValueError):
                module.read_env(env)

    def test_command_receives_project_from_env_file(self):
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "env"
            env.write_text(f"BWS_PROJECT_ID={self.project}\nBWS_PROJECT_ID_AGENTS={self.other}\n")
            argv = ["secrets-manager-env.py", "--env-file", str(env), "--only", "ONE", "--", "consumer"]
            with mock.patch.object(module.sys, "argv", argv), \
                 mock.patch.dict(os.environ, {}, clear=True), \
                 mock.patch.object(module, "catalog_projects", return_value={"ONE": "main"}), \
                 mock.patch.object(module, "resolve", return_value={"ONE": "synthetic"}), \
                 mock.patch.object(module.os, "execvpe") as execute:
                module.main()
            self.assertEqual(execute.call_args.args[2]["BWS_PROJECT_ID"], str(self.project))
            self.assertEqual(execute.call_args.args[2]["BWS_PROJECT_ID_AGENTS"], str(self.other))


class TwoProjectRetrievalTests(unittest.TestCase):
    CATALOG = {"PLAIN": "main", "AGENT": "agents"}

    def setUp(self):
        self.main = UUID("00000000-0000-0000-0000-000000000001")
        self.agents = UUID("00000000-0000-0000-0000-000000000002")
        self.both = {"main": self.main, "agents": self.agents}

    def run_retrieve(self, entries, projects, readable=None, catalog=None):
        """Return (values or None, everything shown to the operator)."""
        self.client = FakeClient(list(projects.values()) if readable is None else readable, entries)
        sdk = SimpleNamespace(
            BitwardenClient=lambda _settings: self.client,
            DeviceType=SimpleNamespace(SDK="SDK"),
            client_settings_from_dict=lambda values: values,
        )
        output, values = io.StringIO(), None
        with mock.patch.dict(module.sys.modules, {"bitwarden_sdk": sdk}), \
             contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            try:
                values = module.retrieve(catalog or self.CATALOG, "synthetic-token", projects)
            except (ValueError, RuntimeError) as exc:
                print(exc)
        shown = output.getvalue()
        for hidden in ("synthetic-token", "sensitive-example", *(item.value for item in entries if item.value)):
            self.assertNotIn(hidden, shown)
        return values, shown

    def test_before_the_move_with_one_project_nothing_changes(self):
        entries = [secret("PLAIN", "v-plain", [self.main]), secret("AGENT", "v-agent", [self.main])]
        values, shown = self.run_retrieve(entries, {"main": self.main})
        self.assertEqual((values, shown), ({"PLAIN": "v-plain", "AGENT": "v-agent"}, ""))

    def test_each_key_in_its_own_project(self):
        entries = [secret("PLAIN", "v-plain", [self.main]), secret("AGENT", "v-agent", [self.agents])]
        values, shown = self.run_retrieve(entries, self.both)
        self.assertEqual((values, shown), ({"PLAIN": "v-plain", "AGENT": "v-agent"}, ""))

    def test_during_the_move_a_key_in_the_wrong_project_is_used_with_a_warning(self):
        catalog = {**self.CATALOG, "MOVED": "agents"}
        entries = [secret("PLAIN", "v-plain", [self.agents]), secret("AGENT", "v-agent", [self.main]),
                   secret("MOVED", "v-moved", [self.agents])]
        values, shown = self.run_retrieve(entries, self.both, catalog=catalog)
        self.assertEqual(values, {"PLAIN": "v-plain", "AGENT": "v-agent", "MOVED": "v-moved"})
        self.assertEqual(shown, "Warning: PLAIN is in the agents project; the catalog says main\n"
                                "Warning: AGENT is in the main project; the catalog says agents\n")

    def test_a_key_in_both_projects_or_twice_in_one_is_an_error(self):
        plain = secret("PLAIN", "v-plain", [self.main])
        cases = [
            ([secret("AGENT", "v-1", [self.main]), secret("AGENT", "v-2", [self.agents])], "in more than one project: AGENT"),
            ([secret("AGENT", "v-1", [self.main, self.agents])], "in more than one project: AGENT"),
            ([secret("AGENT", "v-1", [self.agents]), secret("AGENT", "v-2", [self.agents])],
             "more than once in one project: AGENT"),
        ]
        for copies, message in cases:
            with self.subTest(message=message):
                values, shown = self.run_retrieve([plain, *copies], self.both)
                self.assertIsNone(values)
                self.assertIn(message, shown)
                self.assertNotIn("PLAIN", shown)

    def test_missing_key_names_the_unset_setting_only_for_agents_keys(self):
        values, shown = self.run_retrieve([secret("PLAIN", "v-plain", [self.main]),
                                           secret("AGENT", "v-agent", [self.agents])], {"main": self.main})
        self.assertIsNone(values)
        self.assertIn("missing: AGENT; if they have moved, set BWS_PROJECT_ID_AGENTS", shown)
        values, shown = self.run_retrieve([secret("AGENT", "v-agent", [self.main])], {"main": self.main})
        self.assertIsNone(values)
        self.assertEqual(shown, "Secrets Manager key(s) missing: PLAIN\n")
        values, shown = self.run_retrieve([secret("PLAIN", "v-plain", [self.main])], self.both)
        self.assertIsNone(values)
        self.assertEqual(shown, "Secrets Manager key(s) missing: AGENT\n")

    def test_an_unreadable_configured_project_fails_by_setting_name(self):
        entries = [secret("PLAIN", "v-plain", [self.main]), secret("AGENT", "v-agent", [self.main])]
        for readable, name in (([self.main], "BWS_PROJECT_ID_AGENTS;"), ([self.agents], "BWS_PROJECT_ID;")):
            with self.subTest(name=name):
                values, shown = self.run_retrieve(entries, self.both, readable=readable)
                self.assertIsNone(values)
                self.assertIn(f"Cannot read the Secrets Manager project in {name}", shown)
                self.assertEqual(self.client.fetched, [])

    def test_check_looks_up_keys_that_are_set_locally_and_prints_names_only(self):
        with tempfile.TemporaryDirectory() as directory:
            env, catalog = Path(directory) / "env", Path(directory) / "catalog.yaml"
            original = f"ONE=local-value\nBWS_PROJECT_ID={self.main}\nBWS_ACCESS_TOKEN=synthetic-token\n"
            env.write_text(original)
            catalog.write_text("keys: [ONE]\n")
            for entries, code, message in (([secret("ONE", "v-one", [self.main])], 0, "Found once, with a value: ONE\n"),
                                           ([], 1, "Error: Secrets Manager key(s) missing: ONE\n")):
                client = FakeClient([self.main], entries)
                sdk = SimpleNamespace(BitwardenClient=lambda _settings: client,
                                      DeviceType=SimpleNamespace(SDK="SDK"),
                                      client_settings_from_dict=lambda values: values)
                argv = ["secrets-manager-env.py", "--env-file", str(env), "--catalog", str(catalog), "--check"]
                output = io.StringIO()
                with mock.patch.object(module.sys, "argv", argv), \
                     mock.patch.dict(os.environ, {"ONE": "direct-value"}, clear=True), \
                     mock.patch.dict(module.sys.modules, {"bitwarden_sdk": sdk}), \
                     contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                    self.assertEqual(module.main(), code)
                self.assertEqual(output.getvalue(), message)
                self.assertEqual(env.read_text(), original)

    def test_check_refuses_to_write_or_run_anything(self):
        for extra in (["--write-env", "unused"], ["--", "consumer"]):
            with self.subTest(extra=extra), \
                 mock.patch.object(module.sys, "argv", ["secrets-manager-env.py", "--check", *extra]), \
                 mock.patch.object(module, "retrieve") as retrieve, \
                 mock.patch.object(module.os, "execvpe") as execute, \
                 contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(module.main(), 1)
                retrieve.assert_not_called()
                execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
