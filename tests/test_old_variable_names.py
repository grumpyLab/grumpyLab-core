"""A setting by a role variable's old name is refused before a run and at its start (core#38): the role wouldn't see it."""

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import config_check  # noqa: E402

ANSIBLE = ROOT / "orchestration/ansible"
OLD = yaml.safe_load(config_check.OLD_NAMES.read_text())


class OldNames(unittest.TestCase):
    def test_each_new_name_is_a_roles_own_and_no_old_one_is_left(self):
        defaults = {name for file in (ANSIBLE / "roles").glob("*/defaults/main.yml") for name in yaml.safe_load(file.read_text()) or {}}
        self.assertGreater(len(OLD), 30)
        self.assertLessEqual(set(OLD.values()), defaults)
        self.assertEqual(set(OLD) & defaults, set())
        word = re.compile(r"(?<![\w/])(?:" + "|".join(OLD) + r")(?![\w.])")
        for file in {*ANSIBLE.glob("playbooks/**/*.yml"), *ANSIBLE.glob("roles/**/*.yml"), *ANSIBLE.glob("roles/**/*.j2")} - {config_check.OLD_NAMES}:
            # The mark on the rules that hosts have already: with another one the role wouldn't know them as its own.
            text = file.read_text().replace("containers (ufw_container_networks)", "")
            self.assertEqual(sorted(set(word.findall(text))), [], file.name)

    def test_the_mark_on_existing_firewall_rules_stays(self):
        self.assertIn('COMMENT = "containers (ufw_container_networks)"', (ANSIBLE / "roles/ufw_firewall/filter_plugins/ufw_containers.py").read_text())
        self.assertIn("comment: containers (ufw_container_networks)", (ANSIBLE / "roles/ufw_firewall/tasks/main.yml").read_text())

    def test_config_check_names_the_file_and_the_new_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            shutil.copytree(ROOT / "tests/config", config)
            self.assertEqual(config_check.old_variable_names(config), [])
            for path, name in (("metadata/config/shared/defaults/legacy-baseline.yaml", "udhcpd_profiles"), ("metadata/config/private/podman/services.yaml", "podman_quadlet_services")):
                file = config / path
                file.write_text(file.read_text() + f"\n{name}: {{}}\n")
                self.assertIn(f"{path}: {name} is called {OLD[name]} now", config_check.check(config))
            inventory = config / "metadata/inventory/private/hosts.yml"
            data = yaml.safe_load(inventory.read_text())
            data["all"]["children"]["podman_hosts"]["hosts"]["app01"]["ufw_ipv6"] = True
            inventory.write_text(yaml.safe_dump(data))
            self.assertIn("metadata/inventory/private/hosts.yml: ufw_ipv6 is called ufw_firewall_ipv6 now", config_check.old_variable_names(config))

    def test_a_file_with_two_documents_and_a_folder_named_like_a_file_are_read_too(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp)
            (config / "metadata/config/private/notes.yaml").mkdir(parents=True)
            (config / "metadata/config/private/two.yaml").write_text("---\nfine: 1\n---\nufw_ipv6: true\n")
            self.assertEqual(config_check.old_variable_names(config), ["metadata/config/private/two.yaml: ufw_ipv6 is called ufw_firewall_ipv6 now"])

    @unittest.skipUnless(shutil.which("ansible-playbook"), "needs ansible-playbook")
    def test_a_run_stops_before_it_changes_anything(self):
        tasks = yaml.safe_load((ANSIBLE / "playbooks/tasks/refuse-old-names.yml").read_text())
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "files").mkdir()
            shutil.copy(config_check.OLD_NAMES, Path(tmp) / "files")
            play = Path(tmp) / "play.yml"
            for settings, status, says in (({"udhcpd_server_profiles": {}}, 0, "ok=1"), ({"udhcpd_profiles": {}, "ufw_ipv6": True}, 2,
                                           "udhcpd_profiles is called udhcpd_server_profiles now; ufw_ipv6 is called ufw_firewall_ipv6 now. Rename it")):
                play.write_text(yaml.safe_dump([{"hosts": "all", "gather_facts": False, "vars": settings, "tasks": tasks}]))
                done = subprocess.run(["ansible-playbook", "-i", "here,", "-c", "local", str(play)], capture_output=True, text=True, check=False,
                                      env={**os.environ, "ANSIBLE_CONFIG": str(ANSIBLE / "ansible.cfg"), "ANSIBLE_NOCOLOR": "1"})
                self.assertEqual(done.returncode, status, done.stdout + done.stderr)
                self.assertIn(says, " ".join(done.stdout.split()))

    def test_every_playbook_with_shared_settings_refuses_them(self):
        """The base does it for the playbooks that import it; the others do it themselves."""
        for file in (ANSIBLE / "playbooks").glob("*.yml"):
            text = file.read_text()
            if re.search(r"defaults/(legacy-baseline|podman)[.]yaml", text):
                self.assertTrue("tasks/refuse-old-names.yml" in text or "import_playbook: converge-base.yml" in text, file.name)


if __name__ == "__main__":
    unittest.main()
