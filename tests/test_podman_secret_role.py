# check-fast: slow (158 s)
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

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
        self.assertEqual((file["mode"], file["owner"]), ("{{ '0600' if _root else '0640' }}", "root"))
        self.assertIn("/secrets/{{ item.filename }}", file["path"])
        self.assertTrue(task["no_log"])
        self.assertIs(task["diff"], False)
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
    def run_role(self, entries, project_secrets, direct=None, verify_delivery=False, services=None):
        entries = [{"service": "demo", **entry} for entry in entries]
        services = services or {"demo": {"uid": 70501, "parts": {"secrets": "local"}}}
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
            for service in services:  # as the pod layout makes them
                (root / "local" / service / "secrets").mkdir(parents=True)
            playbook = root / "playbook.yml"
            playbook.write_text(yaml.safe_dump([{
                "hosts": "localhost",
                "connection": "local",
                "gather_facts": False,
                "vars": {
                    "ansible_python_interpreter": sys.executable,
                    "podman_bitwarden_secrets_enabled": True,
                    "podman_bitwarden_secrets_layout": {"folders": {"local": str(root / "local")}, "services": services},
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
                for entry in entries:
                    delivered = root / "local" / entry["service"] / "secrets" / entry["filename"]
                    if entry["service"] not in services:
                        self.assertFalse(delivered.exists())  # another host's
                        continue
                    self.assertEqual(delivered.read_text(), project_secrets[0]["value"].rstrip("\n") + "\n")
                    uid, found = services[entry["service"]]["uid"], delivered.stat()
                    alone = uid == 0 or entry["filename"].endswith(".env")
                    self.assertEqual((found.st_mode & 0o777, found.st_uid, found.st_gid), (0o600, 0, 0) if alone else (0o640, 0, uid))
                for service in services:  # nothing of a temporary file is left beside them
                    self.assertEqual(sorted(path.name for path in (root / "local" / service / "secrets").iterdir()), sorted(entry["filename"] for entry in entries if entry["service"] == service))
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

    def test_a_service_without_a_place_for_it_is_refused(self):
        result = self.run_role([{"key": "ONE", "filename": "token"}], [], {"ONE": "synthetic-one"}, services={"demo": {"uid": 70501, "parts": {"data": "local"}}})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("demo has a secret, and no secrets in the parts of its entry", " ".join(result.stdout.split()))

    @unittest.skipUnless(os.geteuid() == 0, "Actual delivery requires a root-owned test host")
    def test_controller_retrieval_delivers_restricted_file(self):
        """One for an account, one that Podman reads, one for a container as root, and one for a service of another host."""
        for value in ("synthetic-value", "synthetic\nkey\n"):
            with self.subTest(value=value):
                self.run_role(
                    [{"key": "EXAMPLE_TOKEN", "filename": "token"}, {"key": "EXAMPLE_TOKEN", "filename": "demo.env"},
                     {"key": "EXAMPLE_TOKEN", "filename": "token", "service": "job"}, {"key": "EXAMPLE_TOKEN", "filename": "token", "service": "elsewhere"}],
                    [{"key": "EXAMPLE_TOKEN", "value": value}],
                    verify_delivery=True,
                    # A number that a rootless container has too; the pod layout's own begin at 70500.
                    services={"demo": {"uid": 1234, "parts": {"secrets": "local"}}, "job": {"uid": 0, "parts": {"secrets": "local"}}},
                )


@unittest.skipUnless(shutil.which("ansible-playbook"), "needs Ansible")
class OldFolderTests(unittest.TestCase):
    """roles/podman_runtime/tasks/old-folder.yml: the folder where all containers' secrets and environment files lay together."""

    CONTENT = "what-is-in-it"

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.old = self.root / "podman"
        (self.root / "ansible.cfg").write_text("[defaults]\n")
        for folder in ("env", "secrets"):
            (self.old / folder).mkdir(parents=True)
        for folder in ("quadlets", "run"):
            (self.root / folder).mkdir()

    def run_it(self, *options, known=(), waiting=(), off=(), elsewhere=(), units_in=("quadlets", "run", "missing")):
        """known: this run has written them; waiting: the next deployment does; off: the role is off; elsewhere: another host's service."""
        tasks = ROOT / "orchestration/ansible/roles/podman_runtime/tasks/old-folder.yml"
        play = [{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": [{"ansible.builtin.include_tasks": str(tasks), "vars": {
            "podman_runtime_old_folder": str(self.old), "podman_runtime_old_units_in": [str(self.root / name) for name in units_in],
            "podman_runtime_old_entries": [{"key": "K", "service": "far" if name in elsewhere else "demo", "filename": name} for name in (*known, *waiting, *off, *elsewhere)],
            "podman_runtime_old_services": ["demo"], "podman_runtime_old_enabled": not off, "podman_runtime_old_written": bool(known)}}]}]
        (self.root / "play.yml").write_text(json.dumps(play))
        done = subprocess.run(["ansible-playbook", "-i", "localhost,", "-vv", "--diff", *options, str(self.root / "play.yml")], capture_output=True, text=True, check=False,
                              env={**os.environ, "ANSIBLE_NOCOLOR": "1", "ANSIBLE_CONFIG": str(self.root / "ansible.cfg")})
        shown = " ".join((done.stdout + done.stderr).split())
        self.assertEqual(done.returncode, 0, shown)
        self.assertNotIn(self.CONTENT, shown)
        return shown

    def there(self):
        return sorted(str(path.relative_to(self.old)) for path in self.old.rglob("*") if path.is_file()) if self.old.exists() else None

    def put(self, *names):
        for name in names:
            (self.old / name).write_text(self.CONTENT + "\n")

    def test_an_empty_one_goes_and_a_missing_one_is_fine(self):
        self.assertIn(f"a run removes {self.old}/secrets, {self.old}/env, {self.old}.", self.run_it("--check"))
        self.assertEqual(self.there(), [])
        self.run_it()
        self.assertIsNone(self.there())
        shown = self.run_it()
        self.assertRegex(shown, r"changed=0\b")
        self.assertNotIn("is not a directory", shown)  # as a warning at each run
        self.old.symlink_to(self.root / "quadlets")
        self.assertIn(f"{self.old}, from before the pod layout, is no folder", self.run_it(known=["token"]))
        self.assertTrue(self.old.is_symlink())

    def test_what_nobody_knows_is_named_and_stays(self):
        self.put("env/demo.env", "secrets/token", "secrets/.hidden")
        for options in (("--check",), ()):
            shown = self.run_it(*options)
            for name in ("env/demo.env", "secrets/token", "secrets/.hidden"):
                self.assertIn(f"{self.old}/{name}", shown)
            self.assertIn("look whose it is", shown)
        self.assertEqual(self.there(), ["env/demo.env", "secrets/.hidden", "secrets/token"])

    def test_a_unit_that_names_the_folder_keeps_every_file(self):
        """Podman follows links in its folders, so a unit behind one counts as any other."""
        self.put("secrets/token")
        aside = self.root / "aside"
        (aside / "folder").mkdir(parents=True)
        unit, names = f"[Container]\nVolume={self.old}/secrets/token:/token\n", []
        for text, at in ((unit, "quadlets/plain.container"), (unit, "quadlets/sub/deep.container"), (unit, "run/runtime.container")):
            (self.root / at).parent.mkdir(exist_ok=True)
            names.append((self.root / at, lambda path, text=text: path.write_text(text)))
        (aside / "one.container").write_text(unit)
        (aside / "folder/two.container").write_text(unit)
        names += [(self.root / "quadlets/link.container", lambda path: path.symlink_to(aside / "one.container")), (self.root / "quadlets/linked", lambda path: path.symlink_to(aside / "folder"))]
        for path, make in names:
            with self.subTest(path=path.name):
                make(path)
                for options in (("--check",), ()):
                    self.assertIn("still names the folder, so nothing in it is deleted", self.run_it(*options, known=["token"]))
                self.assertEqual(self.there(), ["secrets/token"])
                path.unlink()
        # A link that leads nowhere holds no unit, and one that goes round in a circle is read once.
        (self.root / "quadlets/dead.container").symlink_to(self.root / "nowhere")
        (self.root / "quadlets/round").symlink_to(self.root / "quadlets")
        self.run_it(known=["token"])
        self.assertIsNone(self.there())

    def test_every_place_of_a_unit_is_searched(self):
        """A unit needn't be enabled: a timer may start it. The places are Podman's, and systemd's as `systemd-analyze unit-paths` names them."""
        searched = yaml.safe_load((ROOT / "orchestration/ansible/roles/podman_runtime/defaults/main.yml").read_text())["podman_runtime_old_units_in"]
        places = ["etc/containers/systemd", "run/containers/systemd", "usr/share/containers/systemd", "usr/local/lib/systemd/system", "usr/lib/systemd/system",
                  *(f"{top}/systemd/{name}" for top in ("etc", "run") for name in ("system", "system.control", "system.attached")),
                  *(f"run/systemd/{name}" for name in ("transient", "generator", "generator.early", "generator.late"))]
        self.put("secrets/token")
        for place in places:
            (self.root / place).mkdir(parents=True)
            (self.root / place / "demo.service").write_text(f"[Service]\nEnvironmentFile={self.old}/secrets/token\n")
        shown = self.run_it(known=["token"], units_in=[folder.lstrip("/") for folder in searched])
        self.assertIn("still names the folder, so nothing in it is deleted", shown)
        named = shown.split("is from before the pod layout.")[-1]
        for place in places:
            with self.subTest(place=place):
                self.assertIn(f"{self.root}/{place}/demo.service", named)
        self.assertEqual(self.there(), ["secrets/token"])

    @unittest.skipUnless(os.geteuid() == 0, "needs an account that a file can be closed to")
    def test_a_unit_that_cannot_be_read_keeps_every_file(self):
        self.put("secrets/token")
        grep = self.root / "bin/grep"
        grep.parent.mkdir()
        grep.write_text("#!/bin/sh\necho 'grep: /x/closed.container: Input/output error' >&2\nexit 2\n")
        grep.chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": f"{grep.parent}:{os.environ['PATH']}"}):
            shown = self.run_it(known=["token"])
        self.assertIn("Nobody can say whether another unit names the folder", shown)
        self.assertIn("closed.container: Input/output error", shown)
        self.assertEqual(self.there(), ["secrets/token"])

    def test_each_file_that_stays_has_its_reason(self):
        self.put("secrets/token", "secrets/other")
        for given, words in (({"off": ["token"]}, "podman_bitwarden_secrets_enabled is false, so nothing writes it to its new place"),
                             ({"known": ["nothing"], "elsewhere": ["token"]}, "its entry names a service that this host does not have"),
                             ({"waiting": ["nothing"], "elsewhere": ["token"]}, "its entry names a service that this host does not have")):
            with self.subTest(given=given):
                shown = self.run_it(**given)
                self.assertIn(words, shown)
                self.assertIn(f"No entry knows {self.old}/secrets/other.", shown)
                self.assertNotIn("goes with make podman-deploy", shown)
                self.assertEqual(self.there(), ["secrets/other", "secrets/token"])

    def test_what_is_in_the_new_place_goes_and_the_rest_stays(self):
        self.put("secrets/token", "secrets/other")
        self.assertIn("goes with make podman-deploy", self.run_it(waiting=["token"]))
        self.assertEqual(self.there(), ["secrets/other", "secrets/token"])
        self.run_it("--check", known=["token"])
        self.assertEqual(self.there(), ["secrets/other", "secrets/token"])
        self.run_it(known=["token"])
        self.assertEqual(self.there(), ["secrets/other"])
        (self.old / "secrets/other").unlink()
        self.run_it(known=["token"])
        self.assertIsNone(self.there())


if __name__ == "__main__":
    unittest.main()
