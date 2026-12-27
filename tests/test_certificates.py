"""Certificates through the cert_get_put collection (grumpyLab-core#180).

The wiring only: the collection's own tests cover what it does. Nothing here
reaches a certificate authority or a DNS provider."""

import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ANSIBLE = ROOT / "orchestration/ansible"
PLAYBOOKS = ANSIBLE / "playbooks"
MAKEFILE = (ROOT / "Makefile").read_text()
_spec = importlib.util.spec_from_file_location("own_folder", PLAYBOOKS / "filter_plugins/own_folder.py")
_own_folder = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_own_folder)


def recipe(target):
    match = re.search(rf"^{re.escape(target)}:([^\n]*)\n((?:\t[^\n]*\n)+)", MAKEFILE, re.M)
    if not match:
        raise AssertionError(f"no target {target}")
    return match.group(1), match.group(2)


class WiringTests(unittest.TestCase):
    def test_the_collection_follows_main_unless_the_configuration_pins_it(self):
        listed = yaml.safe_load((ANSIBLE / "requirements.yml").read_text())["collections"]
        self.assertEqual(listed, [{"name": "https://github.com/grumpyLab/grumpyLab-ansible-cert_get_put.git",
                                   "type": "git", "version": "main"}])
        self.assertIn("$(wildcard $(CONFIG_DIR)/metadata/config/private/certificates-collection.yaml)", MAKEFILE)

    def test_it_is_installed_into_a_folder_outside_git_that_ansible_reads_first(self):
        _, body = recipe("certificates-collection")
        self.assertIn("ansible-galaxy collection install --force", body)
        self.assertIn("-p orchestration/ansible/collections", body)
        self.assertRegex((ANSIBLE / "ansible.cfg").read_text(), r"(?m)^collections_path = collections:")
        self.assertIn("\norchestration/ansible/collections/\n", (ROOT / ".gitignore").read_text())

    def test_every_job_installs_it_first_and_so_do_the_checks(self):
        for target, playbook in (("certificates-get", "certificates-get.yml"),
                                 ("certificates-put", "certificates-put.yml"),
                                 ("certificates-put-files", "certificates-put-files.yml"),
                                 ("certificates-check", "certificates-check.yml")):
            with self.subTest(target=target):
                needs, body = recipe(target)
                self.assertIn("certificates-collection", needs)
                self.assertIn(f"$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/{playbook}", body)
                self.assertIn("$(CERTIFICATES_ONLY_ARGS)", body)
        self.assertIn("$(ANSIBLE_CHECK_ARGS)", recipe("certificates-get")[1])
        self.assertIn("$(ANSIBLE_CHECK_ARGS)", recipe("certificates-put")[1])
        self.assertNotIn("ANSIBLE_CHECK", recipe("certificates-check")[1])
        # The tests syntax-check every playbook too: without this, `make test` on a
        # fresh checkout fails, and in `make check` it races the install.
        self.assertIn("test test-changed ansible-syntax ansible-lint: certificates-collection", MAKEFILE)

    def test_the_files_alone_are_for_one_named_certificate(self):
        """Without its service, put's own check would fail and take the files away again (core#428)."""
        plays, whole = (yaml.safe_load((PLAYBOOKS / name).read_text()) for name in ("certificates-put-files.yml", "certificates-put.yml"))
        self.assertEqual(plays[:-1], whole[:-1])  # the same hosts and settings
        self.assertEqual(plays[-1]["ansible.builtin.import_playbook"], "grumpylab.cert_get_put.put")
        self.assertEqual(plays[-1]["vars"], {"cert_get_put_hosts": "cert_get_put_targets", "cert_get_put_files_only": True})
        # The collection knows the setting: a wrong name would touch the service after all.
        defaults = yaml.safe_load((ANSIBLE / "collections/ansible_collections/grumpylab/cert_get_put/roles/put/defaults/main.yml").read_text())
        self.assertIs(defaults["cert_get_put_files_only"], False)
        body = recipe("certificates-put-files")[1]
        self.assertIn("$(ANSIBLE_CHECK_ARGS)", body)
        check = next(line for line in body.splitlines() if "[[" in line).strip().removeprefix("@")
        for name, wanted in (("", 1), ("a b", 1), ("-e", 1), ("app01-page", 0)):
            done = subprocess.run(["bash", "-c", check.replace("$(CERTIFICATES_ONLY)", name).replace("$$", "$")], capture_output=True, text=True)
            self.assertEqual(done.returncode, wanted, name)

    def test_the_wrappers_import_the_collections_playbooks(self):
        expected = {"certificates-get.yml": "grumpylab.cert_get_put.get",
                    "certificates-put.yml": "grumpylab.cert_get_put.put_and_check",
                    "certificates-check.yml": "grumpylab.cert_get_put.check"}
        for name, imported in expected.items():
            with self.subTest(playbook=name):
                plays = yaml.safe_load((PLAYBOOKS / name).read_text())
                self.assertEqual(plays[-1]["ansible.builtin.import_playbook"], imported)
                if name != "certificates-get.yml":
                    self.assertEqual(plays[-1]["vars"], {"cert_get_put_hosts": "cert_get_put_targets"})

    def test_the_renewal_runbook_names_the_get_hosts_units(self):
        runbook = (ROOT / "docs/runbooks/certificate-renewal-failure.md").read_text()
        self.assertIn("cert-get-put.service", runbook)
        self.assertNotIn("cert-get-put-get.service", runbook)
        self.assertNotIn("cert-get-put-put.service", runbook)


class SettingsPlayTests(unittest.TestCase):
    """tasks/certificates-settings.yml and tasks/certificates-targets.yml in a local play."""

    LIST = [
        {"name": "dir-a-ldap", "names": ["dir-a.lab.example.net"],
         "targets": [{"hosts": ["dir-a"], "files": [{"content": "fullchain", "path": "/x"}]}]},
        {"name": "web", "names": ["web.lab.example.net"],
         "targets": [{"hosts": ["webs"], "files": [{"content": "fullchain", "path": "/y"}]}]},
        {"name": "kept", "names": ["kept.lab.example.net"]},
    ]

    def setUp(self):
        if not shutil.which("ansible-playbook"):
            self.skipTest("needs ansible-playbook")
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        self.config = self.folder / "config"
        (self.config / "metadata/config/private").mkdir(parents=True)
        # Not an example: the lookup refuses one for a run that may reach a host.
        (self.config / "grumpylab-config.yaml").write_text("example: false\n")
        (self.folder / "ansible.cfg").write_text(
            f"[defaults]\nlookup_plugins = {ANSIBLE / 'plugins/lookup'}\n")
        (self.folder / "inventory.yml").write_text(yaml.safe_dump({"all": {"children": {
            "cert_get": {"hosts": {"getter": {}}},
            "webs": {"hosts": {"web-1": {}, "web-2": {}}},
            "others": {"hosts": {"dir-a": {}, "unrelated": {}}}}}}))

    def write_settings(self, settings):
        (self.config / "metadata/config/private/certificates.yaml").write_text(yaml.safe_dump(settings))

    def run_play(self, *options, sandbox=False, targets=False):
        tasks = [{"ansible.builtin.include_tasks": str(PLAYBOOKS / "tasks/certificates-settings.yml")}]
        if targets:
            tasks.append({"ansible.builtin.include_tasks": str(PLAYBOOKS / "tasks/certificates-targets.yml")})
        tasks.append({"ansible.builtin.debug": {"msg": "RESULT {{ {'list': cert_get_put_certificates | map(attribute='name'),"
                                                       " 'hosts': cert_get_put_certificates | map(attribute='targets', default=[])"
                                                       " | flatten | map(attribute='hosts') | flatten | unique | sort,"
                                                       " 'schedule': cert_get_put_timer_schedule | default(''),"
                                                       " 'targets': groups['cert_get_put_targets'] | default([]) | sort}"
                                                       " | to_json }}"}})
        play = [{"hosts": "getter", "connection": "local", "gather_facts": False,
                 "vars": {"sandbox_guest": sandbox}, "tasks": tasks}]
        (self.folder / "play.yml").write_text(json.dumps(play))
        run = subprocess.run(["ansible-playbook", "-i", "inventory.yml", *options, "play.yml"], cwd=self.folder,
                             capture_output=True, text=True,
                             env={**os.environ, "ANSIBLE_CONFIG": str(self.folder / "ansible.cfg"),
                                  "GRUMPYLAB_CONFIG_DIR": str(self.config), "ANSIBLE_NOCOLOR": "1",
                                  "ANSIBLE_STDOUT_CALLBACK": "default", "ANSIBLE_CALLBACK_RESULT_FORMAT": "json"})
        shown = run.stdout + run.stderr
        found = re.search(r"RESULT (\{.*?\})\"", shown)
        return run.returncode, shown, json.loads(found.group(1).replace('\\"', '"')) if found else None

    def test_the_list_is_loaded_as_it_is(self):
        self.write_settings({"cert_get_put_certificates": self.LIST})
        code, shown, result = self.run_play()
        self.assertEqual(code, 0, shown)
        self.assertEqual(result["list"], ["dir-a-ldap", "web", "kept"])
        self.assertEqual(result["schedule"], "")

    def test_a_missing_list_is_refused(self):
        self.write_settings({"cert_get_put_environment": "staging"})
        code, shown, _ = self.run_play()
        self.assertNotEqual(code, 0)
        self.assertIn("must set cert_get_put_certificates", shown)

    def test_a_sandbox_guest_requests_nothing_and_its_timer_never_fires(self):
        self.write_settings({"cert_get_put_certificates": self.LIST})
        code, shown, result = self.run_play(sandbox=True)
        self.assertEqual(code, 0, shown)
        self.assertEqual(result["list"], [])
        self.assertEqual(result["schedule"], "2099-01-01 00:00:00")

    def test_the_list_keeps_its_targets_off_a_sandbox_guest(self):
        self.write_settings({"cert_get_put_certificates": self.LIST})
        code, shown, result = self.run_play()
        self.assertEqual(code, 0, shown)
        self.assertEqual(result["hosts"], ["dir-a", "webs"])

    def test_check_mode_on_a_sandbox_guest_keeps_the_list_with_the_guest_as_target(self):
        # A sandbox run's inventory holds only the guest; the collection checks every target.
        self.write_settings({"cert_get_put_certificates": self.LIST})
        code, shown, result = self.run_play("--check", sandbox=True)
        self.assertEqual(code, 0, shown)
        self.assertEqual(result["list"], ["dir-a-ldap", "web", "kept"])
        self.assertEqual(result["hosts"], ["getter"])
        self.assertEqual(result["schedule"], "2099-01-01 00:00:00")

    def test_targets_are_hosts_and_the_members_of_groups(self):
        self.write_settings({"cert_get_put_certificates": self.LIST})
        code, shown, result = self.run_play(targets=True)
        self.assertEqual(code, 0, shown)
        self.assertEqual(result["targets"], ["dir-a", "web-1", "web-2"])

    def test_a_target_the_inventory_lacks_is_refused(self):
        self.write_settings({"cert_get_put_certificates": self.LIST + [
            {"name": "typo", "names": ["t.lab.example.net"], "targets": [{"hosts": ["dir-z"], "files": []}]}]})
        code, shown, _ = self.run_play(targets=True)
        self.assertNotEqual(code, 0)
        self.assertIn("dir-z, which the inventory does not have", shown)


class DnsTokenTests(unittest.TestCase):
    """tasks/certificates-dns-token.yml in a local play: the get host's token from
    the secrets store to its credentials file."""

    TOKEN = "Zx9-fake_token_for_tests_only_0123456789"
    TASKS = PLAYBOOKS / "tasks/certificates-dns-token.yml"

    def setUp(self):
        if not shutil.which("ansible-playbook"):
            self.skipTest("needs ansible-playbook")
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        self.file = self.folder / "etc/cert_get_put/credentials"

    def run_play(self, *options, token=None, sandbox=False, plugin="dns-cloudflare", file=None, tasks=TASKS):
        variables = {"sandbox_guest": sandbox, "cert_get_put_get_become": False,
                     "cert_get_put_dns_plugin": plugin, "cert_get_put_dns_credentials_file": str(file or self.file)}
        play = [{"hosts": "localhost", "connection": "local", "gather_facts": False, "vars": variables,
                 "tasks": [{"ansible.builtin.include_tasks": str(tasks)}]}]
        (self.folder / "play.yml").write_text(json.dumps(play))
        environment = {key: value for key, value in os.environ.items() if key != "CERT_GET_PUT_DNS_TOKEN"}
        if token is not None:
            environment["CERT_GET_PUT_DNS_TOKEN"] = token
        run = subprocess.run(["ansible-playbook", "-i", "localhost,", "-v", *options, "play.yml"], cwd=self.folder,
                             capture_output=True, text=True,
                             env={**environment, "ANSIBLE_NOCOLOR": "1", "ANSIBLE_STDOUT_CALLBACK": "default",
                                  "ANSIBLE_FILTER_PLUGINS": str(PLAYBOOKS / "filter_plugins")})
        return run.returncode, run.stdout + run.stderr

    def test_a_diff_never_shows_the_token(self):
        # First that this test would see it: the same tasks without the two lines that keep it out.
        text = self.TASKS.read_text()
        self.assertEqual((text.count("      no_log: true\n"), text.count("      diff: false\n")), (1, 1))
        open_tasks = self.folder / "open.yml"
        open_tasks.write_text(text.replace("      no_log: true\n", "").replace("      diff: false\n", ""))
        self.assertIn(self.TOKEN, self.run_play("--diff", token=self.TOKEN, tasks=open_tasks)[1])
        shutil.rmtree(self.file.parent)
        for options in (("--diff", "--check"), ("--diff", "-vvvv"), ("--diff",)):  # a preview, the first write, and nothing to do
            code, shown = self.run_play(*options, token=self.TOKEN)
            self.assertEqual(code, 0, shown)
            self.assertNotIn(self.TOKEN, shown)
        self.assertIn(self.TOKEN, self.file.read_text())

    def test_a_file_directly_in_a_shared_folder_is_refused(self):
        """In check mode alone: if the refusal were gone, a real run would close that folder on the machine that runs the tests."""
        for file, folder in (("/etc/dns-token.ini", "/etc"), ("/root/token", "/root"), ("/token", "/"), ("/var/lib/token", "/var/lib"),
                             ("/etc/cert_get_put/../token", "an unclear place")):
            with self.subTest(file=file):
                code, shown = self.run_play("--check", token=self.TOKEN, file=file)
                said = " ".join(shown.split())
                self.assertNotEqual(code, 0)
                self.assertIn(f"in {folder}. Only root could use that folder afterwards: name a file in a folder of its own", said)
                self.assertNotIn("Create the credentials folder", said)

    def test_which_folders_are_shared(self):
        shared = _own_folder.shared_folder
        for file in ("/opt/token", "/tmp/token", "/srv/token", "/home/deploy/token", "/usr/local/etc/token", "/etc/ssl/private/token",
                     "/etc/systemd/system/x.service", "/var/log/token", "token", "etc/x/token"):
            self.assertTrue(shared(file), file)
        for file in ("/etc/cert_get_put/credentials", "/var/lib/cert_get_put/token", "/opt/tokens/dns", "/root/tokens/dns", "/srv/a/b/c"):
            self.assertEqual(shared(file), "", file)

    def test_the_token_is_written_for_root_only_and_never_shown(self):
        code, shown = self.run_play(token=self.TOKEN)
        self.assertEqual(code, 0, shown)
        self.assertEqual(self.file.read_text(), f"dns_cloudflare_api_token = {self.TOKEN}\n")
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.file.parent.stat().st_mode & 0o777, 0o700)
        if os.geteuid() == 0:
            self.assertEqual((self.file.stat().st_uid, self.file.stat().st_gid), (0, 0))
        self.assertNotIn(self.TOKEN, shown)
        # A second run changes nothing.
        code, shown = self.run_play(token=self.TOKEN)
        self.assertEqual(code, 0, shown)
        self.assertRegex(shown, r"changed=0\b")

    def test_a_get_host_without_a_file_refuses_a_run_without_the_token(self):
        code, shown = self.run_play()
        self.assertNotEqual(code, 0)
        self.assertIn("CERT_GET_PUT_DNS_TOKEN is empty", " ".join(shown.split()))
        self.assertFalse(self.file.exists())

    def test_a_run_without_the_token_leaves_the_file_that_is_there(self):
        """Such as make podman-deploy, which converges the container hosts first."""
        self.run_play(token=self.TOKEN)
        before = self.file.read_text()
        code, shown = self.run_play()
        self.assertEqual(code, 0, shown)
        self.assertIn("is there and stays as it is", " ".join(shown.split()))
        self.assertRegex(shown, r"changed=0\b")
        self.assertEqual(self.file.read_text(), before)

    def test_a_preview_needs_no_token_and_writes_nothing(self):
        code, shown = self.run_play("--check")
        self.assertEqual(code, 0, shown)
        self.assertIn("is missing; make podman-converge and make certificates-get write it", " ".join(shown.split()))
        self.assertFalse(self.file.exists())

    def test_a_global_key_or_a_value_with_spaces_is_refused_and_not_shown(self):
        for value, secret in (("0123456789abcdef0123456789abcdef01234", "0123456789abcdef0123456789abcdef01234"),
                              ("Qv7xSecretPart someone@example.test", "Qv7xSecretPart"),
                              ("Wm3kFirstLine\nWm3kSecondLine", "Wm3k")):
            with self.subTest(value=value):
                code, shown = self.run_play(token=value)
                self.assertNotEqual(code, 0)
                self.assertIn("must be one scoped API token", shown)
                self.assertNotIn(secret, shown)
                self.assertNotIn("someone@example.test", shown)
                self.assertFalse(self.file.exists())

    def test_a_sandbox_guest_gets_a_fake_value_through_the_same_path(self):
        code, shown = self.run_play(sandbox=True)
        self.assertEqual(code, 0, shown)
        self.assertEqual(self.file.read_text(), "dns_cloudflare_api_token = sandbox-fake-token-not-a-credential\n")

    def test_a_sandbox_guest_never_gets_a_token_from_the_environment(self):
        code, shown = self.run_play(token=self.TOKEN, sandbox=True)
        self.assertEqual(code, 0, shown)
        self.assertEqual(self.file.read_text(), "dns_cloudflare_api_token = sandbox-fake-token-not-a-credential\n")
        self.assertNotIn(self.TOKEN, self.file.read_text())
        self.assertNotIn(self.TOKEN, shown)

    def test_an_unknown_plugin_needs_its_line_named(self):
        code, shown = self.run_play(token=self.TOKEN, plugin="dns-route53")
        self.assertNotEqual(code, 0)
        self.assertIn("set certificates_dns_token_field", shown)
        self.assertNotIn(self.TOKEN, shown)

    def test_the_get_hosts_converge_places_the_token_with_the_same_task(self):
        plays = yaml.safe_load((PLAYBOOKS / "converge-podman-host.yml").read_text())
        token = [play for play in plays if "DNS token" in play.get("name", "")]
        self.assertEqual(len(token), 1)
        self.assertEqual([task["ansible.builtin.import_tasks"] for task in token[0]["tasks"]],
                         ["tasks/certificates-settings.yml", "tasks/certificates-dns-token.yml"])
        for task in token[0]["tasks"]:
            self.assertEqual(task["when"], "inventory_hostname in groups.get('cert_get', [])")
        self.assertIs(plays.index(token[0]), len(plays) - 1, "after the Podman runtime")

    def test_the_gets_and_the_converges_declare_the_token_except_for_a_preview(self):
        self.assertIn("certificates-get podman-converge site-converge: private export GRUMPYLAB_SECRETS = "
                      "$(if $(ANSIBLE_CHECK),,$(certificates_token))\n", MAKEFILE)
        self.assertIn("certificates_token = $(if $(wildcard $(CONFIG_DIR)/metadata/config/private/certificates.yaml),CERT_GET_PUT_DNS_TOKEN)\n", MAKEFILE)
        self.assertNotIn("CLOUDFLARE_TOKEN", (PLAYBOOKS / "tasks/certificates-dns-token.yml").read_text()
                         .replace("not CLOUDFLARE_TOKEN", ""))
        plays = yaml.safe_load((PLAYBOOKS / "certificates-get.yml").read_text())
        self.assertEqual(plays[0]["tasks"][1]["ansible.builtin.import_tasks"], "tasks/certificates-dns-token.yml")
        catalog = yaml.safe_load((ROOT / "tests/config/metadata/config/shared/secrets-manager-catalog.yaml")
                                 .read_text())["keys"]
        self.assertIn({"name": "CERT_GET_PUT_DNS_TOKEN", "project": "main"}, catalog)
        self.assertIn("\nCERT_GET_PUT_DNS_TOKEN=\n", (ROOT / ".env.example").read_text())


if __name__ == "__main__":
    unittest.main()
