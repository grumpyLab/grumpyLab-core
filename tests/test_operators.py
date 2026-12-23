"""The operators: the list's checks, who gets a login where, and what the role and its playbooks do with it."""

import contextlib
import io
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
import configuration  # noqa: E402  (the configuration the tests are given)
import checkout_paths  # noqa: E402  (on the path through configuration)
import operators_config  # noqa: E402

ANSIBLE = ROOT / "orchestration/ansible"
sys.path.insert(0, str(ANSIBLE / "playbooks/filter_plugins"))
import operators as operators_filter  # noqa: E402

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKuT5hZZMuxwYPcptulctJ6KyeJNrsy7XivQLM1c1Tum someone@example"  # made for this test
ONE = {"name": "opone", "uid": 2001, "gid": 2001, "shell": "/bin/bash", "groups": ["sudo", "adm"],
       "public_keys": [KEY], "hosts": ["infra01", "infra02"]}


class OwnConfigurationTests(unittest.TestCase):
    @configuration.real_configuration
    def test_the_installations_operators_are_valid(self):
        self.assertEqual(operators_config.validate(checkout_paths.tree(ROOT, configuration.CONFIG)), [])


class ListTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        for path in (operators_config.CONFIG, operators_config.INVENTORY):
            (self.root / path).parent.mkdir(parents=True)
        inventory = yaml.safe_load((ROOT / "tests/config" / operators_config.INVENTORY).read_text())
        # Ansible's login for all, for a group (oldadmin, already there) and for one host.
        inventory["all"]["children"]["managed_linux"]["hosts"]["infra02"]["ansible_user"] = "onehost"
        (self.root / operators_config.INVENTORY).write_text(yaml.safe_dump(inventory))

    def errors(self, *entries):
        (self.root / operators_config.CONFIG).write_text(yaml.safe_dump({"operators": list(entries)}))
        return operators_config.validate(self.root)

    def test_good_lists(self):
        self.assertEqual(operators_config.validate(self.root), [])  # no file yet
        self.assertEqual(self.errors(), [])
        self.assertEqual(self.errors(ONE), [])
        self.assertEqual(self.errors({**ONE, "hosts": ["proxmox"], "uid": 70100, "gid": 70100}), [])
        gone = {"name": "old", "uid": 2009, "gid": 2009, "state": "absent", "hosts": ["managed_linux"]}
        self.assertEqual(self.errors(ONE, gone), [])

    def test_each_mistake_is_named(self):
        private = "-----BEGIN OPENSSH " + "PRIVATE KEY-----"  # in two parts, so that no scan takes it for a key
        for change, text in (
                ({"name": "root"}, "never a person's"), ({"name": "agent-ro"}, "never a person's"),
                ({"name": "deploy"}, "never a person's"), ({"name": "oldadmin"}, "never a person's"), ({"name": "onehost"}, "never a person's"),
                ({"name": "Bad Name"}, "plain login name"),
                ({"password": "hunter2hunter2"}, "unknown fields password"), ({"state": "maybe"}, "present or absent"),
                ({"uid": 1000}, "uid: must be in"), ({"uid": 100001}, "uid: must be in"), ({"gid": True}, "gid: must be in"),
                ({"uid": "2001"}, "uid: must be in"), ({"shell": "bash"}, "full path"),
                ({"groups": ["sudo", "docker"]}, "docker gives root"), ({"groups": ["lxd"]}, "lxd gives root"),
                ({"groups": "sudo"}, "list of group names"), ({"public_keys": []}, "at least one public key"),
                ({"public_keys": [private]}, "is not a public key"), ({"public_keys": ["command=\"x\" " + KEY]}, "no options"),
                ({"public_keys": [KEY[:40]]}, "damaged"), ({"hosts": []}, "list inventory hosts"),
                ({"hosts": ["nowhere"]}, "nowhere is not in the inventory"), ({"hosts": ["nas01"]}, "not in managed_linux"),
                ({"hosts": ["agent_hosts"]}, "no person logs in on an agent host")):
            with self.subTest(change=change):
                found = "\n".join(self.errors({**ONE, **change}))
                self.assertIn(text, found)
                self.assertNotIn("hunter2", found)
                self.assertNotIn("PRIVATE", found)
        self.assertIn("2001 is used twice", "\n".join(self.errors(ONE, {**ONE, "name": "optwo", "gid": 2002})))
        (self.root / operators_config.CONFIG).write_text("opone: {}\n")
        self.assertIn("expected one list", operators_config.validate(self.root)[0])

    def test_hosts_nobody_can_log_in_on_are_named(self):
        self.errors(ONE)
        missing = operators_config.without_operator(self.root)
        self.assertIn("node01", missing)
        self.assertNotIn("infra01", missing)
        self.assertNotIn("workbench01", missing)  # agent hosts have no person
        self.errors({**ONE, "state": "absent"})
        self.assertIn("infra01", operators_config.without_operator(self.root))

    def test_the_command_warns_and_fails(self):
        for entry, code, text in ((ONE, 0, "WARNING: no person can log in on"), ({**ONE, "uid": 5}, 1, "uid: must be")):
            self.errors(entry)
            out = io.StringIO()
            with mock.patch.object(operators_config, "tree", return_value=self.root), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                self.assertEqual(operators_config.main(), code)
            self.assertIn(text, out.getvalue())

    def test_config_check_and_config_validate_run_it(self):
        self.assertRegex((ROOT / "Makefile").read_text(), r"\nconfig-check:\n(\t.*\n)*\tpython3 scripts/operators_config\.py\n")
        self.assertIn("operators_config.validate(root)", (ROOT / "scripts/validate-config.py").read_text())


class HostTests(unittest.TestCase):
    def test_an_entry_applies_by_host_and_by_group(self):
        by_group = {**ONE, "name": "optwo", "hosts": ["proxmox"]}
        pick = lambda host, groups: [o["name"] for o in operators_filter.operators_for_host([ONE, by_group], host, groups)]
        self.assertEqual(pick("infra01", ["managed_linux"]), ["opone"])
        self.assertEqual(pick("node01", ["managed_linux", "proxmox"]), ["optwo"])
        self.assertEqual(pick("sbx-test", []), [])
        self.assertEqual(operators_filter.operators_for_host([], "infra01", []), [])
        for nothing in (None, "", {}):  # `operators:` with nothing after it
            with self.assertRaisesRegex(ValueError, "must be a list"):
                operators_filter.operators_for_host(nothing, "infra01", [])
        [entry] = operators_filter.operators_for_host([ONE], "infra01", [])
        self.assertEqual((entry["group_id"], entry["home"], entry["state"]), (2001, "/home/opone", "present"))

    def test_the_base_passes_them_to_the_role(self):
        [play] = yaml.safe_load((ANSIBLE / "playbooks/converge-base.yml").read_text())
        role = next(r for r in play["roles"] if r["role"] == "local_users")
        self.assertIn("operators_for_host(inventory_hostname, group_names)", role["local_users_operators"])
        self.assertIn("if base_operators_file is exists else none", role["local_users_operators"])  # no file: nobody said
        self.assertIsNone(yaml.safe_load((ANSIBLE / "roles/local_users/defaults/main.yml").read_text())["local_users_operators"])


class RoleTests(unittest.TestCase):
    def tasks(self, name):
        return yaml.safe_load((ANSIBLE / "roles/local_users/tasks" / name).read_text())

    def test_removal_comes_first_and_the_record_before_any_account(self):
        names = [t["name"] for t in self.tasks("main.yml")]
        self.assertLess(names.index("Remove operators who are absent or no longer in the list"),
                        names.index("Ensure managed local users exist"))
        steps = self.tasks("operators-removed.yml")
        self.assertEqual(steps[-1]["name"], "Record the operators on this host")
        # Both refusals come before the first step that can change something.
        reads = ("ansible.builtin.slurp", "ansible.builtin.command", "ansible.builtin.assert", "ansible.builtin.set_fact")
        first_change = next(i for i, t in enumerate(steps) if not any(m in t for m in reads))
        for name in ("Refuse to guess who the operators are", "Refuse an entry for an account that is not this person's"):
            self.assertLess([t["name"] for t in steps].index(name), first_change)

    def test_a_removed_operator_keeps_nothing_that_lets_them_in(self):
        task = next(t for t in self.tasks("operators-removed.yml") if t["name"].startswith("Take their groups"))
        user = task["ansible.builtin.user"]
        self.assertEqual((user["groups"], user["append"], user["password"], user["expires"]), ("", False, "!", 86400))
        self.assertNotIn("state", user)  # the account and its UID stay

    def test_nothing_that_holds_a_hash_is_shown(self):
        for name in ("operators-keys.yml", "operators-removed.yml", "main.yml"):
            for task in self.tasks(name):
                if "shadow" in str(task.get("ansible.builtin.command", "")) or "local_users_shadow" in str(task.get("loop", "")):
                    self.assertTrue(task["no_log"], task["name"])

    def test_the_password_is_typed_hashed_and_hidden(self):
        first, play = yaml.safe_load((ANSIBLE / "playbooks/set-operator-password.yml").read_text())
        self.assertNotIn("vars_prompt", first)
        [prompt] = play["vars_prompt"]
        self.assertEqual((prompt["private"], prompt["confirm"]), (True, True))
        users = [t for t in play["tasks"] if "operator_password" in str(t)]
        self.assertEqual(len(users), 2)
        self.assertTrue(users[0]["no_log"])
        self.assertIn("password_hash('sha512')", users[1]["vars"]["local_users_password_hash"])
        [step] = self.tasks("password.yml")
        self.assertTrue(step["no_log"])
        self.assertNotIn("hash", str(step["ansible.builtin.command"]["argv"]))  # it goes in on standard input
        order = [t["name"] for t in play["tasks"]]
        self.assertLess(order.index("Require that SSH takes no password for it"), order.index("Set it"))


@unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-core is needed")
class PasswordHostsTests(unittest.TestCase):
    """A name that fits no host must fail before the question, not set nothing and pass."""

    def test_wrong_hosts_fail_before_the_prompt(self):
        inventory = Path(self.enterContext(tempfile.TemporaryDirectory())) / "hosts.yml"
        inventory.write_text(yaml.safe_dump({"all": {"children": {
            "managed_linux": {"hosts": {"infra01": None, "workbench01": None}}, "agent_hosts": {"hosts": {"workbench01": None}}}}}))
        for hosts in ("", "nowhere", "infra01,nowhere", "workbench01", "all"):
            result = subprocess.run(["ansible-playbook", "-i", str(inventory), str(ANSIBLE / "playbooks/set-operator-password.yml"),
                                     "-e", f"operator_hosts={hosts}", "-e", "operator_name=opone"],
                                    capture_output=True, text=True, stdin=subprocess.DEVNULL, check=False)
            output = result.stdout + result.stderr
            self.assertNotEqual(result.returncode, 0, hosts)
            self.assertIn("Give OPERATOR", output)
            self.assertNotIn("PLAY [Set an operator", output)


if __name__ == "__main__":
    unittest.main()
