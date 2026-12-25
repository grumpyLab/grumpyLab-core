"""No firewall rule reaches a host from a shared settings file, and no firewall comes on without SSH (core#423)."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ANSIBLE = ROOT / "orchestration/ansible"
SHARED = "metadata/config/shared/defaults/legacy-baseline.yaml"
sys.path.insert(0, str(ROOT / "scripts"))
import config_check  # noqa: E402

SSH = {"name": "OpenSSH", "rule": "allow"}


class SharedFile(unittest.TestCase):
    def errors(self, settings):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / SHARED
            path.parent.mkdir(parents=True)
            path.write_text(yaml.safe_dump(settings))
            return config_check.check(Path(folder), layout=[(SHARED, True, config_check.pattern(SHARED))])

    def test_rules_in_the_shared_file_are_refused(self):
        self.assertEqual(self.errors({"timezone_name": "Etc/UTC", "ufw_logging": "low"}), [])
        for key in ("ufw_rules", "ufw_application_rules"):
            for value in ([{"port": 80}], []):
                [error] = self.errors({key: value})
                self.assertIn(f"legacy-baseline.yaml: {key}: remove it", error)

    def test_the_test_data_passes(self):
        self.assertEqual(config_check.shared_firewall_rules(ROOT / "tests/config"), [])


class Playbooks(unittest.TestCase):
    def test_every_use_of_the_role_names_its_own_rules(self):
        """A role parameter wins over the shared file, which the playbooks load for its other settings."""
        found = 0
        for path in sorted((ANSIBLE / "playbooks").glob("*.yml")):
            for play in yaml.safe_load(path.read_text()) or []:
                for role in play.get("roles") or []:
                    if isinstance(role, dict) and role.get("role") == "ufw_firewall":
                        found += 1
                        self.assertIn("ufw_rules", role, path.name)
                        self.assertIn("OpenSSH", [rule["name"] for rule in role["ufw_application_rules"]], path.name)
                    self.assertNotEqual(role, "ufw_firewall", path.name)
        self.assertGreaterEqual(found, 3)

    def test_only_container_hosts_get_one_with_the_mounts(self):
        play = yaml.safe_load((ANSIBLE / "playbooks/converge-firewall-and-mounts.yml").read_text())[-1]
        firewall = next(role for role in play["roles"] if isinstance(role, dict))
        self.assertEqual(firewall["when"], "'podman_hosts' in group_names")
        self.assertIn("autofs_client", play["roles"])


class WithoutSsh(unittest.TestCase):
    """The role's own refusal, run by Ansible itself with the task alone."""

    def test_the_firewall_needs_a_rule_for_ssh(self):
        tasks = yaml.safe_load((ANSIBLE / "roles/ufw_firewall/tasks/main.yml").read_text())
        names = [task["name"] for task in tasks]
        refusal = tasks[names.index("Refuse to turn the firewall on without a rule for SSH")]
        self.assertLess(names.index(refusal["name"]), names.index("Install UFW packages"))
        cases = {
            "nothing": ([], [], True, False),
            "OpenSSH": ([SSH], [], True, True),
            "OpenSSH without a word": ([{"name": "OpenSSH"}], [], True, True),
            "OpenSSH refused": ([{"name": "OpenSSH", "rule": "deny"}], [], True, False),
            "port 22": ([], [{"port": 22, "from_ip": "192.0.2.0/24"}], True, True),
            "port 22 as text, limited": ([], [{"port": "22", "rule": "limit"}], True, True),
            "port 22 for UDP only": ([], [{"port": 22, "proto": "udp"}], True, False),
            "port 22 for TCP": ([], [{"port": 22, "proto": "tcp"}], True, True),
            "port 22 refused": ([], [{"port": 22, "rule": "deny"}], True, False),
            "another port, and a rule without one": ([], [{"port": 80}, {"from_ip": "192.0.2.1"}], True, False),
            "the firewall stays off": ([], [], False, True),
        }
        plays = [{"hosts": "localhost", "gather_facts": False, "tasks": [
            {"name": name, "vars": {"ufw_application_rules": application, "ufw_rules": rules, "ufw_firewall_enabled": enabled},
             "block": [{key: value for key, value in refusal.items() if key != "name"}], "rescue": [{"ansible.builtin.debug": {"msg": f"REFUSED<{name}>"}}]}
            for name, (application, rules, enabled, _) in cases.items()]}]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "play.yml"
            path.write_text(json.dumps(plays))
            settings = Path(folder) / "ansible.cfg"
            settings.write_text("[defaults]\n")
            run = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", str(path)], capture_output=True, text=True, cwd=folder,
                                 env={**os.environ, "ANSIBLE_CONFIG": str(settings), "ANSIBLE_NOCOLOR": "1"})
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        for name, (*_, passes) in cases.items():
            self.assertEqual(f"REFUSED<{name}>" in run.stdout, not passes, name)


if __name__ == "__main__":
    unittest.main()
