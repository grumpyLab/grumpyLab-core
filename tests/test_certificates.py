"""Certificates through the cert_get_put collection (grumpyLab-core#180).

The wiring only: the collection's own tests cover what it does. Nothing here
reaches a certificate authority or a DNS provider."""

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


if __name__ == "__main__":
    unittest.main()
