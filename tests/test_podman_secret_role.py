import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

from ansible_play import AVAILABLE, templar_render


ROOT = Path(__file__).resolve().parents[1]
TASKS = ROOT / "orchestration/ansible/roles/podman_bitwarden_secrets/tasks/main.yml"


class PodmanSecretRoleTests(unittest.TestCase):
    def setUp(self):
        self.tasks = yaml.safe_load(TASKS.read_text())
        self.by_name = {task["name"]: task for task in self.tasks}

    def test_lookup_runs_only_on_controller_without_become(self):
        task = self.by_name["Retrieve project secrets on the Ansible controller"]
        self.assertEqual(task["delegate_to"], "localhost")
        self.assertIs(task["become"], False)
        self.assertTrue(task["no_log"])
        self.assertEqual(task["ansible.builtin.command"]["argv"][:3], ["bws", "secret", "list"])

    def test_secret_delivery_is_restricted_and_does_not_send_token(self):
        task = self.by_name["Deliver Podman secrets to host files"]
        file = task["secret_file"]
        self.assertEqual((file["mode"], file["owner"], file["group"]), ("0600", "root", "root"))
        self.assertTrue(task["no_log"])
        self.assertNotIn("BWS_ACCESS_TOKEN", str(task))

    @unittest.skipUnless(AVAILABLE, "needs Ansible")
    def test_a_value_ends_with_one_line_break_and_gets_no_second_one(self):
        content = self.by_name["Deliver Podman secrets to host files"]["secret_file"]["content"]
        for value, written in (("synthetic", "synthetic\n"), ("a key\nin lines\n", "a key\nin lines\n"), ("two breaks\n\n", "two breaks\n\n"),
                               ("0123", "0123\n"), ('{"a": 1}', '{"a": 1}\n'), ("ä b ", "ä b \n")):
            with self.subTest(value=value):
                self.assertEqual(base64.b64decode(templar_render({"secret_value": value}, content)).decode(), written)

    def test_checks_missing_and_ambiguous_values_before_delivery(self):
        names = [task["name"] for task in self.tasks]
        self.assertLess(names.index("Reject missing or ambiguous Podman secret keys"),
                        names.index("Deliver Podman secrets to host files"))
        validation = self.by_name["Check missing Podman secret values"]
        self.assertTrue(validation["no_log"])
        self.assertIn("matches | length != 1", " ".join(validation["when"]))
        self.assertLess(names.index("Reject duplicate Podman secret filenames"),
                        names.index("Deliver Podman secrets to host files"))


@unittest.skipUnless(
    os.environ.get("GRUMPYLAB_TEST_ANSIBLE") == "1",
    "Set GRUMPYLAB_TEST_ANSIBLE=1 to run Ansible integration tests",
)
class PodmanSecretRoleIntegrationTests(unittest.TestCase):
    def run_role(self, entries, project_secrets, direct=None, verify_delivery=False):
        ansible = ROOT / ".venv/bin/ansible-playbook"
        if not ansible.exists() and shutil.which("ansible-playbook"):
            ansible = Path(shutil.which("ansible-playbook"))
        if not ansible.exists():
            self.skipTest("Ansible is not installed in the repository virtual environment")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bws = root / "bws"
            bws.write_text(
                "#!/bin/sh\n"
                ': > "$FAKE_BWS_MARKER"\n'
                'printf "%s" "$FAKE_PROJECT_SECRETS"\n'
            )
            bws.chmod(0o700)
            config = root / "ansible.cfg"
            config.write_text(f"[defaults]\nlibrary = {ROOT / 'orchestration/ansible/plugins/modules'}\npipelining = True\n")
            playbook = root / "playbook.yml"
            playbook.write_text(yaml.safe_dump([{
                "hosts": "localhost",
                "connection": "local",
                "gather_facts": False,
                "vars": {
                    "ansible_python_interpreter": sys.executable,
                    "podman_bitwarden_secrets_enabled": True,
                    "podman_bitwarden_secrets_dir": str(root / "secrets"),
                    "podman_bitwarden_secrets_entries": entries,
                },
                "roles": ["podman_bitwarden_secrets"],
            }]))
            environment = {
                "PATH": f"{root}:/usr/bin:/bin",
                "HOME": str(root),
                "ANSIBLE_HOME": str(root / "ansible"),
                "ANSIBLE_LOCAL_TEMP": str(root / "ansible-tmp"),
                "ANSIBLE_CONFIG": str(config),
                "ANSIBLE_ROLES_PATH": str(ROOT / "orchestration/ansible/roles"),
                "ANSIBLE_NOCOLOR": "1",
                "BWS_ACCESS_TOKEN": "synthetic-token",
                "BWS_PROJECT_ID": "00000000-0000-0000-0000-000000000001",
                "FAKE_PROJECT_SECRETS": json.dumps(project_secrets),
                "FAKE_BWS_MARKER": str(root / "bws-called"),
                **(direct or {}),
            }
            command = [str(ansible), "-i", "localhost,"]
            if not verify_delivery:
                command.append("--check")
            command.append(str(playbook))
            result = subprocess.run(
                command,
                env=environment, capture_output=True, text=True, check=False,
            )
            if direct:
                self.assertFalse((root / "bws-called").exists())
            if verify_delivery:
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                self.assertTrue((root / "bws-called").exists())
                delivered = root / "secrets" / entries[0]["filename"]
                self.assertEqual(delivered.read_text(), project_secrets[0]["value"].rstrip("\n") + "\n")
                self.assertEqual(delivered.stat().st_mode & 0o777, 0o600)
                self.assertEqual(delivered.stat().st_uid, 0)
                self.assertEqual([path.name for path in delivered.parent.iterdir()], [entries[0]["filename"]])
                self.assertNotIn(project_secrets[0]["value"], result.stdout + result.stderr)
                self.assertNotIn(environment["BWS_ACCESS_TOKEN"], result.stdout + result.stderr)
            return result

    def test_controller_lookup_and_delivery_check_mode(self):
        result = self.run_role(
            [{"key": "EXAMPLE_TOKEN", "filename": "token"}],
            [{"key": "EXAMPLE_TOKEN", "value": "synthetic-value"}],
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("Deliver Podman secrets to host files", result.stdout)
        self.assertNotIn("synthetic-value", result.stdout + result.stderr)
        self.assertNotIn("synthetic-token", result.stdout + result.stderr)

    def test_missing_and_duplicate_values_fail_before_delivery(self):
        entries = [{"key": "EXAMPLE_TOKEN", "filename": "token"}]
        for secrets in ([], [
            {"key": "EXAMPLE_TOKEN", "value": "synthetic-one"},
            {"key": "EXAMPLE_TOKEN", "value": "synthetic-two"},
        ]):
            with self.subTest(count=len(secrets)):
                result = self.run_role(entries, secrets)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("EXAMPLE_TOKEN", result.stdout)
                self.assertNotIn("Deliver Podman secrets to host files", result.stdout)

    def test_direct_value_avoids_project_retrieval(self):
        result = self.run_role(
            [{"key": "EXAMPLE_TOKEN", "filename": "token"}],
            [],
            {"EXAMPLE_TOKEN": "synthetic-direct"},
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertNotIn("synthetic-direct", result.stdout + result.stderr)

    def test_duplicate_filenames_fail_before_delivery(self):
        result = self.run_role(
            [{"key": "ONE", "filename": "token"}, {"key": "TWO", "filename": "token"}],
            [],
            {"ONE": "synthetic-one", "TWO": "synthetic-two"},
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("filenames must be unique", result.stdout)
        self.assertNotIn("Deliver Podman secrets to host files", result.stdout)

    @unittest.skipUnless(os.geteuid() == 0, "Actual delivery requires a root-owned test host")
    def test_controller_retrieval_delivers_restricted_file(self):
        for value in ("synthetic-value", "synthetic\nkey\n"):
            with self.subTest(value=value):
                self.run_role(
                    [{"key": "EXAMPLE_TOKEN", "filename": "token"}],
                    [{"key": "EXAMPLE_TOKEN", "value": value}],
                    verify_delivery=True,
                )


if __name__ == "__main__":
    unittest.main()
