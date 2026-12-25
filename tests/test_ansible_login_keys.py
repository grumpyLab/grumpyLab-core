"""Extra keys for Ansible's login, each accepted from its own address only (grumpyLab-core#416)."""

import contextlib
import io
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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import ansible_login_keys as check  # noqa: E402

ANSIBLE = ROOT / "orchestration/ansible"
ROLE = ANSIBLE / "roles/ansible_login_keys"
# Made for this test.
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKuT5hZZMuxwYPcptulctJ6KyeJNrsy7XivQLM1c1Tum someone@example"
FIRST = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA first"
OTHER = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAB other"
ONE = {"name": "auto01", "public_key": KEY, "address": "192.0.2.19"}
TWO = {"name": "auto02", "public_key": OTHER, "address": "192.0.2.20"}


class ListTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / check.CONFIG).parent.mkdir(parents=True)

    def errors(self, *entries):
        (self.root / check.CONFIG).write_text(yaml.safe_dump({"ansible_login_keys": list(entries)}))
        return check.validate(self.root)

    def test_good_lists(self):
        self.assertEqual(check.validate(self.root), [])  # no file
        self.assertEqual(self.errors(), [])
        self.assertEqual(self.errors(ONE, TWO), [])
        self.assertEqual(self.errors(ONE, {**TWO, "address": ONE["address"]}), [])  # a new key beside the old one

    def test_each_mistake_is_named_and_no_key_is_shown(self):
        private = "-----BEGIN OPENSSH {0}-----\nc2VjcmV0\n-----END OPENSSH {0}-----".format("PRIVATE" + " KEY")  # as the scans never see it
        for entries, text in (
                ([{**ONE, "address": None}], "exactly one IPv4 address"), ([{k: v for k, v in ONE.items() if k != "address"}], "exactly one IPv4 address"),
                ([{**ONE, "address": "192.0.2.0/24"}], "exactly one IPv4 address"), ([{**ONE, "address": "192.0.2.19,192.0.2.20"}], "exactly one IPv4 address"),
                ([{**ONE, "address": ["192.0.2.19"]}], "exactly one IPv4 address"), ([{**ONE, "address": "*"}], "exactly one IPv4 address"),
                ([{**ONE, "address": '192.0.2.19",command="x'}], "exactly one IPv4 address"), ([{**ONE, "address": "0.0.0.0"}], "a host's own address"),
                ([{**ONE, "address": "127.0.0.1"}], "a host's own address"), ([ONE, {**TWO, "public_key": KEY}], "the key is listed twice"),
                ([ONE, {**TWO, "public_key": KEY.rsplit(" ", 1)[0]}], "the key is listed twice"), ([ONE, {**TWO, "name": "auto01"}], "auto01 is listed twice"),
                ([{**ONE, "public_key": private}], "is not a public key"), ([{**ONE, "public_key": f'from="192.0.2.1" {KEY}'}], "no options before it"),
                ([{**ONE, "public_key": f"{KEY}\n{OTHER}"}], "is not a public key"), ([{**ONE, "public_key": KEY[:40]}], "is damaged"),
                ([{**ONE, "options": "no-pty"}], "too many"), ([{**ONE, "name": "a b"}], "plain name"), (["auto01"], "must be a mapping")):
            with self.subTest(text=text, entries=entries):
                found = self.errors(*entries)
                self.assertTrue(any(text in error for error in found), found)
                self.assertNotIn("c2VjcmV0", "".join(found))
        for text in ("ansible_login_keys:\n", "keys: []\n", "ansible_login_keys: {}\n"):
            (self.root / check.CONFIG).write_text(text)
            self.assertIn("expected one list", check.validate(self.root)[0])

    def test_the_command_and_both_checks_run_it(self):
        self.errors({**ONE, "address": "*"})
        with mock.patch.object(check, "tree", return_value=self.root), contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual(check.main(), 1)
        self.assertIn("exactly one IPv4 address", said.getvalue())
        self.assertIn("\tpython3 scripts/ansible_login_keys.py\n", (ROOT / "Makefile").read_text())
        self.assertIn("ansible_login_keys.validate(root)", (ROOT / "scripts/validate-config.py").read_text())


class RoleTests(unittest.TestCase):
    """The role itself, on a login whose home is a folder of this test, with a stand-in for sshd."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = self.root / "home/.ssh/authorized_keys"
        self.file.parent.mkdir(parents=True)
        self.file.write_text(f"# from cloud-init\n{FIRST}\n")
        self.file.chmod(0o600)
        self.reads(".ssh/authorized_keys .ssh/authorized_keys2")
        self.environment = {}

    def reads(self, files):
        (self.root / "sshd").write_text(f'#!/bin/sh\necho "$*" >> {self.root}/asked\necho "port 22"\necho "authorizedkeysfile {files}"\n')
        (self.root / "sshd").chmod(0o755)

    def run_role(self, keys, login="deploy", *extra):
        tasks = yaml.safe_load((ROLE / "tasks/keys.yml").read_text().replace("/usr/sbin/sshd", str(self.root / "sshd")))
        # The test can't make a login, so getent's answer is given.
        find = next(task for task in tasks if "ansible.builtin.getent" in task)
        find.clear()
        find["ansible.builtin.set_fact"] = {"test_passwd": {login or self.environment.get("SUDO_USER", "x"): ["x", "1", "1", "", str(self.root / "home"), "/bin/sh"]}}
        role = self.root / "roles/ansible_login_keys"
        shutil.rmtree(role, ignore_errors=True)
        shutil.copytree(ROLE, role)
        (role / "tasks/keys.yml").write_text(yaml.safe_dump(tasks).replace("ansible_facts.getent_passwd", "test_passwd"))
        play = [{"hosts": "all", "gather_facts": False, "connection": "local", "roles": ["ansible_login_keys"]}]
        (self.root / "play.yml").write_text(yaml.safe_dump(play))
        values = {"ansible_login_keys": keys, "ansible_login_keys_user": login}
        run = subprocess.run(["ansible-playbook", "-i", "app01,", str(self.root / "play.yml"), "-e", json.dumps(values), *extra],
                             cwd=ANSIBLE, capture_output=True, text=True, env={**{k: v for k, v in os.environ.items() if k != "SUDO_USER"}, **self.environment,
                                                                      "ANSIBLE_ROLES_PATH": str(self.root / "roles")})
        return run.returncode, " ".join((run.stdout + run.stderr).split())

    def test_each_key_only_from_its_address_and_the_first_stays(self):
        code, said = self.run_role([ONE, TWO])
        self.assertEqual(code, 0, said)
        text = self.file.read_text()
        self.assertTrue(text.startswith(f"# from cloud-init\n{FIRST}\n"), text)
        blob = [key["public_key"].split()[1] for key in (ONE, TWO)]
        self.assertIn(f'\nfrom="192.0.2.19" ssh-ed25519 {blob[0]} auto01\nfrom="192.0.2.20" ssh-ed25519 {blob[1]} auto02\n', text)
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        self.assertIn("-C user=deploy,host=192.0.2.19,addr=192.0.2.19", (self.root / "asked").read_text())
        self.assertIn("changed=0", self.run_role([ONE, TWO])[1])
        # One leaves the list, then the last one.
        self.assertEqual(self.run_role([TWO])[0], 0)
        self.assertNotIn(blob[0], self.file.read_text())
        self.assertIn(blob[1], self.file.read_text())
        self.assertEqual(self.run_role([])[0], 0)
        self.assertEqual(self.file.read_text().strip(), f"# from cloud-init\n{FIRST}")

    def test_an_empty_list_changes_nothing_on_a_host_that_had_none(self):
        before = self.file.read_text()
        code, said = self.run_role([])
        self.assertEqual((code, self.file.read_text()), (0, before), said)
        self.assertIn("changed=0", said)
        self.file.unlink()
        self.assertEqual(self.run_role([])[0], 0)
        self.assertFalse(self.file.exists())

    def test_no_file_in_the_configuration_or_another_login_says_nothing(self):
        self.assertEqual(self.run_role([ONE])[0], 0)
        before = self.file.read_text()
        for keys, login, why in ((None, "deploy", "the configuration has no ansible-login-keys.yaml"), ([], "agent-rw", "logs in as agent-rw"),
                                 ([TWO], "root", "logs in as root"), ([], "", "logs in as nobody it names")):  # as root without sudo
            with self.subTest(login=login, keys=keys):
                code, said = self.run_role(keys, login)
                self.assertEqual((code, self.file.read_text()), (0, before), said)
                self.assertIn(why, said)

    def test_without_a_name_in_the_inventory_it_asks_which_login_the_run_uses(self):
        self.environment = {"SUDO_USER": "x"}
        code, said = self.run_role([ONE], "")
        self.assertEqual(code, 0, said)
        self.assertIn('from="192.0.2.19"', self.file.read_text())

    def test_refusals_change_nothing(self):
        alone = f"# nothing\n{ONE['public_key']}\n"
        for text, files, why in ((f"{FIRST}\n{KEY}\n", ".ssh/authorized_keys", "already has auto01 outside the block"),
                                 (alone, ".ssh/authorized_keys", "already has auto01"), ("# nothing\n", ".ssh/authorized_keys", "has no key of its own"),
                                 (f"{FIRST}\n", "/etc/ssh/authorized_keys.d/%u", "doesn't read"), (f"{FIRST}\n", "none", "doesn't read")):
            with self.subTest(why=why, files=files):
                self.file.write_text(text)
                self.reads(files)
                code, said = self.run_role([ONE])
                self.assertNotEqual(code, 0)
                self.assertIn(why, said)
                self.assertIn("Nothing was changed", said)
                self.assertEqual(self.file.read_text(), text)

    def test_other_ways_to_name_the_same_file(self):
        for files in ("%h/.ssh/authorized_keys", "/etc/ssh/keys/%u .ssh/authorized_keys", f"{self.root}/home/.ssh/authorized_keys"):
            with self.subTest(files=files):
                self.reads(files)
                self.assertEqual(self.run_role([ONE])[0], 0)

    def test_check_mode_changes_nothing(self):
        before = self.file.read_text()
        code, said = self.run_role([ONE], "deploy", "--check")
        self.assertEqual((code, self.file.read_text()), (0, before), said)
        self.assertIn("changed=1", said)


class BaseTests(unittest.TestCase):
    def test_the_base_passes_the_list_and_leaves_the_nodes_out(self):
        [play] = yaml.safe_load((ANSIBLE / "playbooks/converge-base.yml").read_text())
        role = next(role for role in play["roles"] if role["role"] == "ansible_login_keys")
        self.assertEqual(role["when"], "'proxmox' not in group_names")
        self.assertIn("else none", role["ansible_login_keys"])
        self.assertIn("ansible-login-keys.yaml", play["vars"]["base_login_keys_file"])


if __name__ == "__main__":
    unittest.main()
