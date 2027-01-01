"""The agent accounts' keys are root's to change (agent_access role; security review config-private#327, S9).

In the account's own ~/.ssh/authorized_keys the account could add a key without
from= and expiry-time=, and log in from anywhere. The role installs the keys in
/etc/ssh/authorized_keys.d/<user> and the role sshd has sshd read only that file for them.
"""

from pathlib import Path
import unittest

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "orchestration/ansible/roles/agent_access"
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIInventedKeyForTheTestOnly0000000000000000 agent-ro@example"


def tasks():
    return yaml.safe_load((ROLE / "tasks/main.yml").read_text())


def task(name):
    [found] = [t for t in tasks() if t.get("name") == name]
    return found


class AgentKeyTests(unittest.TestCase):
    def test_no_key_goes_into_the_accounts_home(self):
        for t in tasks():
            self.assertNotIn("ansible.posix.authorized_key", t, t.get("name"))

    def test_the_keys_are_a_root_owned_file_with_their_restrictions(self):
        t = task("Install the agent keys, root-owned, accepted only from the allowed sources")
        copy = t["ansible.builtin.copy"]
        self.assertEqual((copy["dest"], copy["owner"], copy["mode"]),
                         ("/etc/ssh/authorized_keys.d/{{ agent_access_user }}", "root", "0644"))
        env = jinja2.Environment()
        variables = {"agent_access_key_sources": ["192.0.2.20"], "agent_access_key_expiry": "20270101",
                     "agent_access_public_keys": [KEY]}
        options = env.from_string(t["vars"]["_options"]).render(**variables).strip()
        text = env.from_string(copy["content"]).render(_options=options, **variables)
        self.assertEqual(text, 'from="192.0.2.20",expiry-time="20270101",no-agent-forwarding,no-X11-forwarding '
                               f"{KEY}\n")

    def test_every_playbook_that_makes_the_accounts_has_sshd_read_their_keys(self):
        """tests/test_sshd.py shows what the role sshd does with them."""
        for name in ("converge-base.yml", "bootstrap-agent-access.yml", "test-agent-accounts.yml"):
            text = (ROOT / "orchestration/ansible/playbooks" / name).read_text()
            self.assertIn("""sshd_accounts: "{{ agent_accounts_list | map(attribute='user') | list }}\"""", text, name)

    def test_the_validation_reads_the_same_file(self):
        text = (ROOT / "orchestration/ansible/roles/agent_accounts/tasks/validate.yml").read_text()
        self.assertIn("/etc/ssh/authorized_keys.d/{{ agent_accounts_item.user }}", text)
        self.assertNotIn(".ssh/authorized_keys", text)
        self.assertIn("/usr/sbin/sshd, -T, -C", text)  # what sshd takes, not only the file


if __name__ == "__main__":
    unittest.main()
