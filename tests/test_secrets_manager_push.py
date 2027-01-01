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


path = Path(__file__).resolve().parents[1] / "scripts/push-secrets-manager.py"
sys.path.insert(0, str(path.parent))
spec = importlib.util.spec_from_file_location("secrets_manager_push", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


import configuration  # noqa: E402  (the configuration the tests are given)

# The targets here reach live systems: run them on a live copy, with fakes only.
def setUpModule():
    configuration.live_copy()


class FakeClient:
    def __init__(self, project_ids, entries):
        self.project_ids = project_ids
        self.entries = entries
        self.created = []
        self.updated = []

    def projects(self):
        return self

    def secrets(self):
        return self

    def auth(self):
        return self

    def login_access_token(self, _token):
        return SimpleNamespace(success=True, data=None)

    def get(self, identifier):
        if identifier in map(str, self.project_ids):
            return SimpleNamespace(success=True, data=SimpleNamespace(organization_id=uuid4()))
        item = next((item for item in self.entries if str(item.id) == identifier), None)
        if item is None:
            raise Exception(f"no access to {identifier}: sensitive-example")
        return SimpleNamespace(success=True, data=item)

    def list(self, _organization):
        return SimpleNamespace(success=True, data=SimpleNamespace(data=self.entries))

    def create(self, organization, key, value, note, projects):
        self.created.append((key, value, projects))
        return SimpleNamespace(success=True, data=None)

    def update(self, organization, identifier, key, value, note, projects):
        self.updated.append((key, value, note, projects))
        return SimpleNamespace(success=True, data=None)


def entry(key, value, project_ids):
    return SimpleNamespace(id=uuid4(), key=key, value=value, note="keep", project_ids=project_ids)


class PushTests(unittest.TestCase):
    def setUp(self):
        self.project_id = UUID("00000000-0000-0000-0000-000000000001")
        self.other_project = UUID("00000000-0000-0000-0000-000000000002")

    def run_push(self, client, keys, values, force=False):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            result = module.push(client, {"main": self.project_id}, dict.fromkeys(keys, "main"), values, force)
        return result, output.getvalue()

    def test_collisions_continue_and_do_not_leak_values(self):
        client = FakeClient([self.project_id], [
            entry("ONE", "old-value", [self.project_id]),
            entry("SAME", "unchanged-value", [self.project_id]),
        ])
        result, output = self.run_push(
            client, ["ONE", "NEW", "SAME", "EMPTY"],
            {"ONE": "new-value", "NEW": "created-value", "SAME": "unchanged-value", "EMPTY": "replace-me"},
        )
        self.assertEqual(result, 1)
        self.assertIn("collision for ONE", output)
        self.assertEqual([item[0] for item in client.created], ["NEW"])
        self.assertFalse(client.updated)
        for value in ("old-value", "new-value", "created-value", "unchanged-value"):
            self.assertNotIn(value, output)

    def test_force_preserves_note_and_all_project_memberships(self):
        client = FakeClient([self.project_id], [
            entry("ONE", "old-value", [self.project_id, self.other_project]),
        ])
        result, _ = self.run_push(client, ["ONE"], {"ONE": "new-value"}, force=True)
        self.assertEqual(result, 0)
        self.assertEqual(client.updated[0][2:], ("keep", [self.project_id, self.other_project]))

    def test_duplicate_keys_fail_without_update(self):
        client = FakeClient([self.project_id], [
            entry("ONE", "a", [self.project_id]), entry("ONE", "b", [self.project_id]),
        ])
        result, output = self.run_push(client, ["ONE"], {"ONE": "c"}, force=True)
        self.assertEqual(result, 1)
        self.assertIn("ambiguous key ONE", output)
        self.assertFalse(client.updated)

    def test_env_parser_rejects_duplicate_and_accepts_token(self):
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "env"
            env.write_text("A=first\nA=second\n")
            with self.assertRaises(ValueError):
                module.read_env(env)
            env.write_text("BWS_ACCESS_TOKEN=not-a-real-token\n")
            self.assertEqual(module.read_env(env)["BWS_ACCESS_TOKEN"], "not-a-real-token")

    def test_env_parser_preserves_quoted_values(self):
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "env"
            env.write_text("KEY='a value with spaces'\n")
            self.assertEqual(module.read_env(env)["KEY"], "a value with spaces")

    def test_direct_environment_precedes_file_value(self):
        client = FakeClient([self.project_id], [])
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "env"
            catalog = Path(directory) / "catalog.yaml"
            env.write_text("ONE=file-value\n")
            catalog.write_text("keys:\n  - ONE\n")
            arguments = ["push", "--env-file", str(env), "--catalog", str(catalog)]
            environment = {
                "BWS_ACCESS_TOKEN": "synthetic-token",
                "BWS_PROJECT_ID": str(self.project_id),
                "ONE": "direct-value",
            }
            sdk = SimpleNamespace(
                BitwardenClient=lambda _settings: client,
                DeviceType=SimpleNamespace(SDK="SDK"),
                client_settings_from_dict=lambda values: values,
            )
            output = io.StringIO()
            with mock.patch.object(module.sys, "argv", arguments), \
                 mock.patch.dict(os.environ, {**configuration.child_env(), **(environment)}, clear=True), \
                 mock.patch.dict(module.sys.modules, {"bitwarden_sdk": sdk}), \
                 mock.patch.object(module, "write_token", return_value="typed-write-token"), \
                 contextlib.redirect_stdout(output):
                result = module.main()
            self.assertEqual(result, 0)
            self.assertEqual(client.created[0][1], "direct-value")
            self.assertNotIn("direct-value", output.getvalue())

    def test_sdk_error_does_not_expose_values_and_processing_continues(self):
        client = FakeClient([self.project_id], [])
        original_create = client.create

        def create(organization, key, value, note, projects):
            if key == "ONE":
                raise Exception("sensitive-example")
            original_create(organization, key, value, note, projects)

        client.create = create
        result, output = self.run_push(client, ["ONE", "TWO"], {"ONE": "a", "TWO": "b"})
        self.assertEqual(result, 1)
        self.assertNotIn("sensitive-example", output)
        self.assertEqual(client.created[0][0], "TWO")

    def test_failed_sdk_response_is_not_reported_as_success(self):
        client = FakeClient([self.project_id], [])
        original_create = client.create

        def create(organization, key, value, note, projects):
            if key == "ONE":
                return SimpleNamespace(success=False, error_message="sensitive-example")
            return original_create(organization, key, value, note, projects)

        client.create = create
        result, output = self.run_push(client, ["ONE", "TWO"], {"ONE": "a", "TWO": "b"})
        self.assertEqual(result, 1)
        self.assertIn("operation failed for ONE", output)
        self.assertNotIn("Created ONE", output)
        self.assertNotIn("sensitive-example", output)
        self.assertEqual(client.created[0][0], "TWO")

    def test_explicit_missing_selection_fails_before_authentication(self):
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "env"
            catalog = Path(directory) / "catalog.yaml"
            env.write_text("ONE=replace-me\n")
            catalog.write_text("keys:\n  - ONE\n")
            arguments = ["push", "--env-file", str(env), "--catalog", str(catalog), "--only", "ONE"]
            output = io.StringIO()
            with mock.patch.object(module.sys, "argv", arguments), \
                 mock.patch.dict(os.environ, {**configuration.child_env(), **({})}, clear=True), \
                 contextlib.redirect_stderr(output):
                result = module.main()
            self.assertEqual(result, 1)
            self.assertIn("ONE", output.getvalue())


class WriteTokenTests(unittest.TestCase):
    """Every push asks for the write token; the stored or injected read token is never used."""

    def ask(self, typed, terminal=True, environment=None):
        prompts = []
        with mock.patch.object(module.sys, "stdin", SimpleNamespace(isatty=lambda: terminal)), \
             mock.patch.object(module.getpass, "getpass", side_effect=lambda message: prompts.append(message) or typed), \
             mock.patch.dict(os.environ, {**configuration.child_env(), **(environment or {})}, clear=True):
            return module.write_token(), prompts

    def test_the_typed_token_wins_over_the_environment(self):
        token, prompts = self.ask("typed", environment={"BWS_ACCESS_TOKEN": "stored-read"})
        self.assertEqual(token, "typed")
        self.assertEqual(len(prompts), 1)
        self.assertIn("hidden", prompts[0])

    def test_no_terminal_or_no_answer_is_refused(self):
        with self.assertRaisesRegex(ValueError, "run it in a terminal"):
            self.ask("typed", terminal=False)
        for typed in ("", "replace-me"):
            with self.subTest(typed=typed), self.assertRaisesRegex(ValueError, "nothing was pushed"):
                self.ask(typed)

    def test_main_logs_in_with_the_typed_token_only(self):
        client = FakeClient([UUID(int=1)], [])
        logins = []
        client.login_access_token = lambda token: logins.append(token) or SimpleNamespace(success=True, data=None)
        with tempfile.TemporaryDirectory() as directory:
            env, catalog = Path(directory) / "env", Path(directory) / "catalog.yaml"
            env.write_text(f"ONE=file-value\nBWS_ACCESS_TOKEN=stored-read\nBWS_PROJECT_ID={UUID(int=1)}\n")
            catalog.write_text("keys: [ONE]\n")
            sdk = SimpleNamespace(BitwardenClient=lambda _settings: client, DeviceType=SimpleNamespace(SDK="SDK"),
                                  client_settings_from_dict=lambda values: values)
            output = io.StringIO()
            with mock.patch.object(module.sys, "argv", ["push", "--env-file", str(env), "--catalog", str(catalog)]), \
                 mock.patch.dict(os.environ, {**configuration.child_env(), **({"BWS_ACCESS_TOKEN": "injected-read"})}, clear=True), \
                 mock.patch.dict(module.sys.modules, {"bitwarden_sdk": sdk}), \
                 mock.patch.object(module.sys, "stdin", SimpleNamespace(isatty=lambda: True)), \
                 mock.patch.object(module.getpass, "getpass", return_value="typed-write"), \
                 contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                self.assertEqual(module.main(), 0)
            self.assertEqual(logins, ["typed-write"])
            for hidden in ("file-value", "stored-read", "injected-read", "typed-write"):
                self.assertNotIn(hidden, output.getvalue())


class TwoAccountsTests(unittest.TestCase):
    """What only reads works with a token that can only read, and storing needs the other one (core#624). Every value is invented."""

    def setUp(self):
        self.folder, self.server, self.token = Path(self.enterContext(tempfile.TemporaryDirectory())), FakeClient([UUID(int=1)], [entry("ONE", "a", [UUID(int=1)])]), []
        create = self.server.create

        def login(token):
            self.token[:] = [token]
            return SimpleNamespace(success=True, data=None)

        def only_with_the_other_token(*given):
            if self.token != ["may-write"]:
                raise Exception("no right to write")
            return create(*given)
        self.server.login_access_token = login
        self.server.create = self.server.update = self.server.delete = only_with_the_other_token
        sdk = SimpleNamespace(BitwardenClient=lambda _settings: self.server, DeviceType=SimpleNamespace(SDK="SDK"), client_settings_from_dict=dict)
        self.enterContext(mock.patch.dict(sys.modules, {"bitwarden_sdk": sdk}))
        self.env, self.catalog = self.folder / "env", self.folder / "catalog.yaml"
        self.env.write_text(f"TWO=b\nBWS_ACCESS_TOKEN=only-reads\nBWS_PROJECT_ID={UUID(int=1)}\n")
        self.enterContext(mock.patch.dict(os.environ, configuration.child_env(), clear=True))

    def run_it(self, program, keys, *given):
        self.catalog.write_text(f"keys: [{keys}]\n")
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["x", "--env-file", str(self.env), "--catalog", str(self.catalog), *given]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            return program.main(), out.getvalue()

    def test_reading(self):
        reader = importlib.util.module_from_spec(found := importlib.util.spec_from_file_location("reader", path.with_name("secrets-manager-env.py")))
        found.loader.exec_module(reader)
        for given in (["--check"], ["--write-env", str(self.folder / "new")]):
            code, said = self.run_it(reader, "ONE", *given)
            self.assertEqual((code, self.token), (0, ["only-reads"]), said)
        for ask in (reader.holders, reader.everywhere):
            self.assertTrue(ask(["ONE"], "only-reads", {"main": UUID(int=1)})["ONE"])
        # Nobody else talks to the secrets manager through its library.
        self.assertEqual({file.name for file in path.parent.iterdir() if file.is_file() and b"BitwardenClient(" in file.read_bytes()}, {reader.__spec__.origin.rpartition("/")[2], path.name})

    def test_storing(self):
        for typed, code, stored in (("only-reads", 1, []), ("may-write", 0, [("TWO", "b", [UUID(int=1)])])):
            with mock.patch.object(module, "write_token", return_value=typed):
                self.assertEqual(self.run_it(module, "TWO")[0], code, typed)
            self.assertEqual((self.token, self.server.created), ([typed], stored))


class TwoProjectPushTests(unittest.TestCase):
    CATALOG = {"PLAIN": "main", "AGENT": "agents"}
    VALUES = {"PLAIN": "new-plain", "AGENT": "new-agent"}

    def setUp(self):
        self.main = UUID("00000000-0000-0000-0000-000000000001")
        self.agents = UUID("00000000-0000-0000-0000-000000000002")
        self.both = {"main": self.main, "agents": self.agents}

    def run_push(self, entries, projects, force=False, only=None):
        self.client = FakeClient(list(projects.values()), entries)
        catalog = {key: project for key, project in self.CATALOG.items() if only in (None, key)}
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            result = module.push(self.client, projects, catalog, self.VALUES, force)
        for hidden in (*self.VALUES.values(), *(item.value for item in entries)):
            self.assertNotIn(hidden, output.getvalue())
        return result, output.getvalue()

    def test_keys_are_created_in_their_own_project(self):
        result, _ = self.run_push([], self.both)
        self.assertEqual(result, 0)
        self.assertEqual(self.client.created, [("PLAIN", "new-plain", [self.main]), ("AGENT", "new-agent", [self.agents])])

    def test_keys_are_updated_in_their_own_project(self):
        entries = [entry("PLAIN", "old-plain", [self.main]), entry("AGENT", "old-agent", [self.agents])]
        result, output = self.run_push(entries, self.both)
        self.assertEqual((result, self.client.updated), (1, []))
        self.assertIn("collision for AGENT", output)
        result, _ = self.run_push(entries, self.both, force=True)
        self.assertEqual(result, 0)
        self.assertEqual([(item[0], item[3]) for item in self.client.updated],
                         [("PLAIN", [self.main]), ("AGENT", [self.agents])])
        self.assertEqual(self.client.created, [])

    def test_a_key_in_the_other_project_is_refused_with_and_without_force(self):
        entries = [entry("PLAIN", "old-plain", [self.agents]), entry("AGENT", "new-agent", [self.main])]
        for force in (False, True):
            with self.subTest(force=force):
                result, output = self.run_push(entries, self.both, force=force)
                self.assertEqual((result, self.client.created, self.client.updated), (1, [], []))
                self.assertIn("PLAIN is in the agents project but belongs in main", output)
                self.assertIn("AGENT is in the main project but belongs in agents", output)

    def test_a_key_in_both_projects_is_refused_and_other_keys_continue(self):
        entries = [entry("PLAIN", "old-1", [self.main]), entry("PLAIN", "old-2", [self.agents])]
        result, output = self.run_push(entries, self.both, force=True)
        self.assertEqual((result, self.client.updated), (1, []))
        self.assertIn("PLAIN is in more than one project", output)
        self.assertEqual([item[0] for item in self.client.created], ["AGENT"])

    def test_without_the_agents_setting_an_agents_key_is_updated_but_never_created(self):
        projects = {"main": self.main}
        for force in (False, True):
            result, output = self.run_push([], projects, force=force)
            self.assertEqual(result, 1)
            self.assertEqual([item[0] for item in self.client.created], ["PLAIN"])
            self.assertIn("set BWS_PROJECT_ID_AGENTS to create it", output)
        result, _ = self.run_push([entry("AGENT", "old-agent", [self.main])], projects, force=True, only="AGENT")
        self.assertEqual(result, 0)
        self.assertEqual([(item[0], item[3]) for item in self.client.updated], [("AGENT", [self.main])])

    def test_main_writes_nothing_when_a_configured_project_is_unusable(self):
        for agents, message in ((str(self.agents), "Cannot read the Secrets Manager project in BWS_PROJECT_ID_AGENTS"),
                                ("oops", "BWS_PROJECT_ID_AGENTS must be a project UUID"),
                                (str(self.main), "must be different projects")):
            with self.subTest(message=message), tempfile.TemporaryDirectory() as directory:
                client = FakeClient([self.main], [])
                env, catalog = Path(directory) / "env", Path(directory) / "catalog.yaml"
                env.write_text(f"ONE=file-value\nBWS_PROJECT_ID={self.main}\nBWS_PROJECT_ID_AGENTS={agents}\n")
                catalog.write_text("keys: [ONE]\n")
                sdk = SimpleNamespace(BitwardenClient=lambda _settings: client,
                                      DeviceType=SimpleNamespace(SDK="SDK"),
                                      client_settings_from_dict=lambda values: values)
                output = io.StringIO()
                with mock.patch.object(module.sys, "argv", ["push", "--env-file", str(env), "--catalog", str(catalog)]), \
                     mock.patch.dict(os.environ, {**configuration.child_env(), **({"BWS_ACCESS_TOKEN": "synthetic-token"})}, clear=True), \
                     mock.patch.dict(module.sys.modules, {"bitwarden_sdk": sdk}), \
                     mock.patch.object(module, "write_token", return_value="typed-write-token"), \
                     contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                    self.assertEqual(module.main(), 1)
                self.assertIn(message, output.getvalue())
                for hidden in ("file-value", "synthetic-token", "sensitive-example"):
                    self.assertNotIn(hidden, output.getvalue())
                self.assertEqual(client.created, [])



class PromptTests(unittest.TestCase):
    """--prompt KEY: one cataloged value, typed in at a hidden prompt."""

    project_id = UUID("00000000-0000-0000-0000-000000000001")
    TOKEN = "scoped-token-Abc_123"

    def run_prompt(self, client, key, typed, tty=True, catalog_keys=("CERT_GET_PUT_DNS_TOKEN", "OTHER")):
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "env"
            catalog = Path(directory) / "catalog.yaml"
            env.write_text(f"{key}=file-value\n" + ("ANOTHER=other-file-value\n" if key == "OTHER" else "OTHER=other-file-value\n"))
            catalog.write_text("keys:\n" + "".join(f"  - {name}\n" for name in catalog_keys))
            arguments = ["push", "--env-file", str(env), "--catalog", str(catalog), "--prompt", key]
            environment = {"BWS_PROJECT_ID": str(self.project_id), key: "direct-value"}
            sdk = SimpleNamespace(
                BitwardenClient=lambda _settings: client,
                DeviceType=SimpleNamespace(SDK="SDK"),
                client_settings_from_dict=lambda values: values,
            )
            client.logins = 0
            login = client.login_access_token

            def counted(token):
                client.logins += 1
                return login(token)

            client.login_access_token = counted
            output = io.StringIO()
            with mock.patch.object(module.sys, "argv", arguments), \
                 mock.patch.dict(os.environ, {**configuration.child_env(), **environment}, clear=True), \
                 mock.patch.dict(module.sys.modules, {"bitwarden_sdk": sdk}), \
                 mock.patch.object(module.sys, "stdin", SimpleNamespace(isatty=lambda: tty)), \
                 mock.patch.object(module.getpass, "getpass", return_value=typed) as asked, \
                 mock.patch.object(module, "write_token", return_value="typed-write-token"), \
                 contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                result = module.main()
            text = output.getvalue()
            for secret in (typed, "file-value", "direct-value", "typed-write-token"):
                if secret:
                    self.assertNotIn(secret, text)
            return result, text, asked

    def test_creates_the_key_from_the_typed_value_only(self):
        client = FakeClient([self.project_id], [])
        result, text, asked = self.run_prompt(client, "CERT_GET_PUT_DNS_TOKEN", self.TOKEN)
        self.assertEqual(result, 0)
        self.assertEqual(client.created, [("CERT_GET_PUT_DNS_TOKEN", self.TOKEN, [self.project_id])])
        self.assertEqual(text.strip(), "Created CERT_GET_PUT_DNS_TOKEN")
        self.assertIn("hidden", asked.call_args.args[0])

    def test_updates_a_differing_value_and_a_second_run_changes_nothing(self):
        stored = entry("CERT_GET_PUT_DNS_TOKEN", "old-token", [self.project_id])
        client = FakeClient([self.project_id], [stored])
        result, text, _ = self.run_prompt(client, "CERT_GET_PUT_DNS_TOKEN", self.TOKEN)
        self.assertEqual((result, text.strip()), (0, "Updated CERT_GET_PUT_DNS_TOKEN"))
        self.assertEqual(client.updated[0][:2], ("CERT_GET_PUT_DNS_TOKEN", self.TOKEN))
        stored.value = self.TOKEN
        again = FakeClient([self.project_id], [stored])
        result, text, _ = self.run_prompt(again, "CERT_GET_PUT_DNS_TOKEN", self.TOKEN)
        self.assertEqual((result, text.strip()), (0, "Unchanged CERT_GET_PUT_DNS_TOKEN"))
        self.assertEqual((again.created, again.updated), ([], []))

    def test_refused_values_push_nothing_and_never_log_in(self):
        refused = {
            "": "empty",
            "changeme": "empty",
            "two words": "spaces or line breaks",
            "line\nbreak": "spaces or line breaks",
            "a" * 37: "global API key",
            "0123456789abcdef0123456789ABCDEF01234": "global API key",
        }
        for typed, reason in refused.items():
            with self.subTest(typed=typed):
                client = FakeClient([self.project_id], [])
                result, text, _ = self.run_prompt(client, "CERT_GET_PUT_DNS_TOKEN", typed)
                self.assertEqual(result, 1)
                self.assertIn(reason, text)
                self.assertIn("nothing was pushed", text)
                self.assertEqual((client.created, client.logins), ([], 0))

    def test_the_global_key_shape_is_refused_only_for_scoped_token_keys(self):
        client = FakeClient([self.project_id], [])
        result, _, _ = self.run_prompt(client, "OTHER", "a" * 37)
        self.assertEqual(result, 0)
        self.assertEqual(client.created[0][:2], ("OTHER", "a" * 37))

    def test_an_unknown_key_or_no_terminal_is_refused_before_any_prompt(self):
        client = FakeClient([self.project_id], [])
        result, text, asked = self.run_prompt(client, "NOT_IN_CATALOG", self.TOKEN)
        self.assertEqual(result, 1)
        self.assertIn("Unknown catalog key: NOT_IN_CATALOG", text)
        asked.assert_not_called()
        result, text, asked = self.run_prompt(client, "CERT_GET_PUT_DNS_TOKEN", self.TOKEN, tty=False)
        self.assertEqual(result, 1)
        self.assertIn("run it in a terminal", text)
        asked.assert_not_called()
        self.assertEqual((client.created, client.logins), ([], 0))


if __name__ == "__main__":
    unittest.main()
