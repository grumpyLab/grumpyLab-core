"""The agent accounts' keys are root's to change (agent_access role; security review config-private#327, S9).

In the account's own ~/.ssh/authorized_keys the account could add a key without
from= and expiry-time=, and log in from anywhere. The role installs the keys in
/etc/ssh/authorized_keys.d/<user> and points sshd there with a Match block.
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
        removal = task("Remove the account's own authorized_keys")["ansible.builtin.file"]
        self.assertEqual((removal["path"], removal["state"]), ("{{ agent_access_home }}/.ssh/authorized_keys", "absent"))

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

    def test_sshd_is_pointed_at_the_file_and_proven_before_a_reload(self):
        names = [t.get("name") for t in tasks()]
        block = task("Point sshd at the root-owned keys, and prove it")
        inner = [t["name"] for t in block["block"]]
        self.assertEqual(inner, ["Let sshd read this account's keys only from there",
                                 "Test the whole SSH server configuration",
                                 "Show which keys file sshd uses for the account", "Require the root-owned keys file"])
        copy = block["block"][0]["ansible.builtin.copy"]
        self.assertIn("Match User {{ agent_access_user }}\n    AuthorizedKeysFile /etc/ssh/authorized_keys.d/%u",
                      copy["content"])
        self.assertEqual(block["block"][1]["ansible.builtin.command"]["argv"], ["/usr/sbin/sshd", "-t"])
        self.assertIn("-T", block["block"][2]["ansible.builtin.command"]["argv"])
        # A failure leaves sshd's settings as before this run: a rewritten drop-in is put back from
        # its backup, only a new one is removed, and an unchanged one stays (the running sshd may use it).
        self.assertTrue(block["block"][0]["ansible.builtin.copy"]["backup"])
        restore, remove, stop = block["rescue"]
        self.assertEqual(restore["ansible.builtin.copy"]["src"], "{{ agent_access_sshd_dropin.backup_file }}")
        self.assertEqual(restore["when"], "agent_access_sshd_dropin.backup_file is defined")
        self.assertEqual(remove["ansible.builtin.file"]["state"], "absent")
        self.assertIn("backup_file is not defined", remove["when"])
        self.assertIn("is changed", remove["when"])
        self.assertIn("ansible.builtin.fail", stop)
        self.assertLess(names.index("Require that sshd reads its drop-in folder"),
                        names.index("Point sshd at the root-owned keys, and prove it"))

    def test_the_old_keys_go_only_after_sshd_has_reloaded(self):
        names = [t.get("name") for t in tasks()]
        order = [names.index(name) for name in ("Point sshd at the root-owned keys, and prove it",
                                                "Reload the SSH server now, before anything is removed",
                                                "Remove the account's own authorized_keys")]
        self.assertEqual(order, sorted(order))
        reload = task("Reload the SSH server now, before anything is removed")
        self.assertIn("agent_access_old_keys.stat.exists", reload["when"])  # also after an interrupted run
        self.assertFalse((ROLE / "handlers").exists(), "no handler: a handler would run only at the play's end")

    def test_the_validation_reads_the_same_file(self):
        text = (ROOT / "orchestration/ansible/roles/agent_accounts/tasks/validate.yml").read_text()
        self.assertIn("/etc/ssh/authorized_keys.d/{{ agent_accounts_item.user }}", text)
        self.assertNotIn(".ssh/authorized_keys", text)
        self.assertIn("/usr/sbin/sshd, -T, -C", text)  # what sshd takes, not only the file


if __name__ == "__main__":
    unittest.main()
