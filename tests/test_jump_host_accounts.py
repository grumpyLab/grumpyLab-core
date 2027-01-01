"""A jump host takes the agents' keys from the agents' networks, every other host from the jump hosts (#306).

Ansible itself evaluates the role's and the base's expressions, on local connections.
"""

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import agent_access_config  # noqa: E402
ROLES = ROOT / "orchestration/ansible/roles"
JUMPS = "agent_access_jump_hosts: [bastion01.lab.example.net, bastion02.lab.example.net]\n"
SOURCES = ("agent_access_jump_host_sources:\n"
           "  agent-ro: [198.51.100.0/24]\n"
           "  agent-rw: [198.51.100.0/24, 192.0.2.10/32]\n")


def named(tasks, name):
    return next(task for task in tasks if task.get("name") == name)


@unittest.skipUnless(shutil.which("ansible-playbook"), "Ansible is in the toolbox")
class JumpHostAccountsTests(unittest.TestCase):
    def evaluate(self, private, *hosts, key_sources="[192.0.2.20, 192.0.2.21]"):
        """Per host: is it a jump host, each account's sources, and the addresses sshd never penalizes."""
        tasks = yaml.safe_load((ROLES / "agent_accounts/tasks/main.yml").read_text())
        apply = named(tasks, "Apply agent access for each account")
        [base] = [play for play in yaml.safe_load((ROOT / "orchestration/ansible/playbooks/converge-base.yml").read_text())
                  if "roles" in play]
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            (folder / "config/private").mkdir(parents=True)
            (folder / "config/shared/defaults").mkdir(parents=True)
            (folder / "config/private/agent-access.yaml").write_text(
                f"agent_access_key_sources: {key_sources}\nagent_access_public_keys: {{agent-ro: [{{key: ro1}}, {{key: ro2}}], agent-rw: [{{key: rw1}}]}}\n"
                "agent_access_withheld: {}\n" + private)
            shutil.copy(ROOT / "tests/config/metadata/config/shared/defaults/agent-access.yaml",
                        folder / "config/shared/defaults/agent-access.yaml")
            play = [{
                "hosts": "all", "gather_facts": False, "connection": "local",
                "vars": {**yaml.safe_load((ROLES / "agent_accounts/defaults/main.yml").read_text()),
                         "exempt": base["vars"]["sshd_penalty_exempt"]},
                # In place of the vars plugin: also weaker than what the role passes on under the same names.
                "vars_files": [str(folder / "config/shared/defaults/agent-access.yaml"), str(folder / "config/private/agent-access.yaml")],
                "tasks": [
                    named(tasks, "Require a list of networks that each account's key is accepted from"),
                    {"ansible.builtin.set_fact": {"exempt_now": "{{ exempt }}"}},  # the role sshd reads it, where no account's own list hides the setting
                    named(tasks, "Put each account together with its keys and the addresses these are accepted from"),
                    {"ansible.builtin.copy": {
                        "dest": f"{folder}/{{{{ inventory_hostname }}}}-{{{{ agent_accounts_item.0.user }}}}",
                        "content": "{{ {'jump': agent_accounts_is_jump_host | bool, 'sources': agent_access_key_sources, 'keys': agent_access_public_keys, 'exempt': exempt_now} | to_json }}"},
                     "vars": {name: apply["vars"][name] for name in ("agent_access_key_sources", "agent_access_public_keys")},
                     "loop": apply["loop"], "loop_control": {"loop_var": "agent_accounts_item"}}]}]
            (folder / "play.yml").write_text(yaml.safe_dump(play))
            (folder / "none.cfg").touch()
            result = subprocess.run(["ansible-playbook", "-i", ",".join(hosts) + ",", str(folder / "play.yml")],
                                    capture_output=True, text=True, env={**os.environ, "ANSIBLE_CONFIG": str(folder / "none.cfg"),
                                                                       "ANSIBLE_FILTER_PLUGINS": str(ROLES / "agent_accounts/filter_plugins")})
            found = {path.name: json.loads(path.read_text()) for path in folder.glob("*-agent-r?")}
            return result, found

    def test_a_jump_host_uses_each_accounts_own_list(self):
        result, found = self.evaluate(JUMPS + SOURCES, "bastion02", "infra01")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(found["bastion02-agent-ro"]["sources"], ["198.51.100.0/24"])
        self.assertEqual(found["bastion02-agent-rw"]["sources"], ["198.51.100.0/24", "192.0.2.10/32"])
        self.assertEqual([found[f"infra01-{user}"]["keys"] for user in ("agent-ro", "agent-rw")], [["ro1", "ro2"], ["rw1"]])
        self.assertEqual(found["bastion02-agent-ro"]["exempt"],
                         ["192.0.2.20", "192.0.2.21", "198.51.100.0/24", "192.0.2.10/32"])
        for user in ("agent-ro", "agent-rw"):
            other = found[f"infra01-{user}"]
            self.assertEqual((other["jump"], other["sources"], other["exempt"]),
                             (False, ["192.0.2.20", "192.0.2.21"], ["192.0.2.20", "192.0.2.21"]))

    def test_the_setting_for_one_jump_host_counts_too(self):
        result, found = self.evaluate("agent_access_jump_host: bastion01.lab.example.net\n" + SOURCES, "bastion01", "bastion02")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(found["bastion01-agent-ro"]["jump"])
        self.assertFalse(found["bastion02-agent-ro"]["jump"])

    def test_a_jump_host_without_the_lists_stops_and_says_what_is_missing(self):
        for private in (JUMPS, JUMPS + "agent_access_jump_host_sources:\n  agent-ro: [198.51.100.0/24]\n"):
            with self.subTest(private=private):
                result, found = self.evaluate(private, "bastion01")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("agent_access_jump_host_sources", result.stdout)
                self.assertEqual(found, {})
        # Hosts behind the jump hosts don't need them.
        result, _ = self.evaluate(JUMPS, "infra01")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_wrong_entry_stops_before_any_key_is_written(self):
        """Also when it is only the second account's: agent-ro's key must not be written first."""
        for value, message in (("192.0.2.10/32", "not a list"), ("[198.51.100.0/24, 192.0.2.10/24]", "192.0.2.10/24 is not a network"),
                               ("[192.0.2.0/255.255.255.0]", "is not a network"), ("[192.0.2.10]", "needs a prefix")):
            with self.subTest(value=value):
                result, found = self.evaluate(
                    JUMPS + f"agent_access_jump_host_sources:\n  agent-ro: [198.51.100.0/24]\n  agent-rw: {value}\n", "bastion01")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, " ".join(result.stdout.split()))
                self.assertEqual(found, {})
        for value in ("192.0.2.20", "[192.0.2.20, 192.0.2.21/24]", "[]"):
            with self.subTest(key_sources=value):
                result, found = self.evaluate(JUMPS + SOURCES, "infra01", key_sources=value)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("agent_access_key_sources", result.stdout)
                self.assertEqual(found, {})
        tasks = yaml.safe_load((ROLES / "agent_accounts/tasks/main.yml").read_text())
        names = [task["name"] for task in tasks]
        self.assertLess(names.index("Require a list of networks that each account's key is accepted from"),
                        names.index("Apply agent access for each account"))

    def test_the_role_and_the_configurations_check_agree(self):
        spec = importlib.util.spec_from_file_location("agent_networks", ROLES / "agent_accounts/filter_plugins/agent_networks.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for value in ([], "192.0.2.10/32", None, ["192.0.2.10/32"], ["192.0.2.10"], ["192.0.2.10/24"], ["192.0.2.300/32"],
                      ["198.51.100.0/24", "x"], ["2001:db8::/32"], ["2001:db8::1/32"], ["192.0.2.0/255.255.255.0"],
                      ["192.0.2.0/0.0.0.255"], ["fe80::1%eth0/128"], ["192.0.2.0/024"], ["192.0.2.10/32, 198.51.100.0/24"],
                      ["198.51.100.0/24", "192.0.2.10/32"], ["0.0.0.0/0"]):
            with self.subTest(value=value):
                try:
                    agent_access_config.jump_host_sources({"agent_access_jump_host_sources": {"agent-rw": value}}, "agent-rw")
                    accepted = True
                except ValueError:
                    accepted = False
                self.assertEqual(module.network_faults(value, prefix=True) == [], accepted)
                try:
                    agent_access_config.key_sources({"agent_access_key_sources": value})
                    accepted = True
                except ValueError:
                    accepted = False
                self.assertEqual(module.network_faults(value) == [], accepted)
        self.assertEqual(module.network_faults(["198.51.100.0/24", "192.0.2.10/32"], prefix=True), [])
        for refused in ("192.0.2.0/255.255.255.0", "192.0.2.0/0.0.0.255", "192.0.2.0/024", "fe80::1%eth0/128"):
            self.assertTrue(module.network_faults([refused]), refused)


if __name__ == "__main__":
    unittest.main()
