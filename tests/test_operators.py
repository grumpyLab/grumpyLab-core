# check-fast: slow (405 s)
"""The operators: the list's checks, who gets a login where, and what the role and its playbooks do with it."""

import contextlib
import io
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
        pick = lambda host, groups: [o["name"] for o in operators_filter.operators_for_host([ONE, by_group], host, groups, "/home")]
        self.assertEqual(pick("infra01", ["managed_linux"]), ["opone"])
        self.assertEqual(pick("node01", ["managed_linux", "proxmox"]), ["optwo"])
        self.assertEqual(pick("sbx-test", []), [])
        self.assertEqual(operators_filter.operators_for_host([], "infra01", [], "/home"), [])
        for nothing in (None, "", {}):  # `operators:` with nothing after it
            with self.assertRaisesRegex(ValueError, "must be a list"):
                operators_filter.operators_for_host(nothing, "infra01", [], "/home")
        [entry] = operators_filter.operators_for_host([ONE], "infra01", [], "/srv/people/")
        self.assertEqual((entry["group_id"], entry["home"], entry["state"]), (2001, "/srv/people/opone", "present"))

    def test_the_base_passes_them_to_the_role(self):
        [play] = yaml.safe_load((ANSIBLE / "playbooks/converge-base.yml").read_text())
        role = next(r for r in play["roles"] if r["role"] == "local_users")
        self.assertEqual(role["local_users_operators"].strip(), "{{ operators | operators_for_host(inventory_hostname, group_names, agent_access_home_base)"
                                                                " if operators is defined else none }}")
        self.assertIsNone(yaml.safe_load((ANSIBLE / "roles/local_users/defaults/main.yml").read_text())["local_users_operators"])


    @unittest.skipUnless(shutil.which("ansible-playbook"), "Ansible is in the toolbox")
    def test_without_the_setting_nobody_said_which_is_not_none_of_them(self):
        """An empty list takes every operator away. Ansible computes the base's own expression."""
        [play] = yaml.safe_load((ANSIBLE / "playbooks/converge-base.yml").read_text())
        passed = next(r for r in play["roles"] if r["role"] == "local_users")["local_users_operators"]
        for settings, wanted in (({}, "nobody said"), ({"operators": []}, "none of them"), ({"operators": None}, None)):
            with self.subTest(settings=settings), tempfile.TemporaryDirectory() as folder:
                file = Path(folder) / "play.yml"
                file.write_text(yaml.safe_dump([{
                    "hosts": "localhost", "gather_facts": False, "vars": {**settings, "agent_access_home_base": "/home"}, "tasks": [
                        {"ansible.builtin.debug": {"msg": "{{ 'nobody said' if passed is none else 'none of them' if passed == [] else passed }}"},
                         "vars": {"passed": passed}}]}]))
                run = subprocess.run(["ansible-playbook", "-i", "localhost,", str(file)], cwd=ANSIBLE, capture_output=True, text=True,
                                     env={**os.environ, "ANSIBLE_FILTER_PLUGINS": str(ANSIBLE / "playbooks/filter_plugins")})
                said = run.stdout + run.stderr
                self.assertEqual(run.returncode == 0, wanted is not None, said)
                self.assertIn(wanted or "must be a list", said)


class RoleTests(unittest.TestCase):
    def tasks(self, name):
        return yaml.safe_load((ANSIBLE / "roles/local_users/tasks" / name).read_text())

    def test_every_refusal_comes_before_the_first_change(self):
        names = [t["name"] for t in self.tasks("main.yml")]
        order = [names.index(name) for name in ("Check that every account can be made, before anything changes",
                                                "Remove operators who are absent or no longer in the list", "Ensure managed local users exist")]
        self.assertEqual(order, sorted(order))
        checks = self.tasks("checks.yml")
        reads = {"ansible.builtin.slurp", "ansible.builtin.command", "ansible.builtin.script", "ansible.builtin.assert", "ansible.builtin.set_fact"}
        for task in checks:
            self.assertTrue(reads & set(task), task["name"])
            if {"ansible.builtin.command", "ansible.builtin.script"} & set(task):
                self.assertEqual((task["changed_when"], task["check_mode"]), (False, False), task["name"])
        for name in ("Refuse to guess who the operators are", "Refuse an entry for an account that is not this person's",
                     "Refuse an operator who already comes from the directory here", "Refuse UID or GID collisions",
                     "Refuse a primary group that is there with another GID", "Refuse a supplementary group that the host lacks",
                     "Refuse new accounts while the directory gives no answer"):
            self.assertIn(name, [t["name"] for t in checks])
        # The directory's silence shows only after somebody asked it.
        self.assertLess(max(i for i, t in enumerate(checks) if "getent, passwd" in str(t).replace("'", "") or "getent, group" in str(t).replace("'", "")),
                        [t["name"] for t in checks].index("Ask whether this host's directory answers"))
        # Nothing is refused later, half-way through; the one assertion about the OS family comes first of all.
        self.assertNotIn("ansible.builtin.assert", str(self.tasks("operators-keys.yml")))
        for name in ("operators-removed.yml", "main.yml"):
            self.assertEqual([t["name"] for t in self.tasks(name) if "ansible.builtin.assert" in t],
                             ["Require a supported OS family"] if name == "main.yml" else [])

    def test_the_record_comes_before_any_account(self):
        # And the old record goes last, when the new one has the names (core#556).
        self.assertEqual([t["name"] for t in self.tasks("operators-removed.yml")][-2:], ["Record the operators on this host", "Remove the record from its old place"])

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


class DirectoryAnswersTests(unittest.TestCase):
    """directory-answers.sh, with a stand-in for sssctl."""

    def silent(self, nsswitch, conf=True, sssctl="echo directory", online="Online status: Online", code=0):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            if nsswitch is not None:
                (root / "nsswitch.conf").write_text(nsswitch)
            (root / "sssd/conf.d").mkdir(parents=True)
            if conf:
                (root / "sssd/sssd.conf").touch()
            (root / "bin").mkdir()
            if sssctl:
                (root / "bin/sssctl").write_text(f'#!/bin/sh\n[ "$1" = domain-list ] && {{ {sssctl}; exit; }}\necho "{online}"\necho\n')
                (root / "bin/sssctl").chmod(0o755)
            run = subprocess.run(["bash", str(ANSIBLE / "roles/local_users/files/directory-answers.sh"), str(root / "nsswitch.conf"), str(root / "sssd")],
                                 env={"PATH": f"{root / 'bin'}:/usr/bin:/bin"}, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual((run.returncode, run.stderr == ""), (code, code == 0), run.stderr)
        return run.stdout.splitlines()

    SSSD = "passwd: files sss\ngroup:  files [NOTFOUND=continue] sss\nhosts: files dns\n"

    def test_a_host_without_a_directory(self):
        self.assertEqual(self.silent("passwd: files systemd\ngroup: compat\nhosts: files dns\n", sssctl=None), [])

    def test_red_hats_default_names_sss_where_nothing_is_set_up(self):
        self.assertEqual(self.silent("passwd: sss files systemd\ngroup: sss files systemd\n", conf=False, sssctl=None), [])

    def test_sssd_whose_directory_answers_or_does_not(self):
        self.assertEqual(self.silent(self.SSSD), [])
        self.assertEqual(self.silent(self.SSSD, online="Online status: Offline"), ["sssd, domain directory"])
        self.assertEqual(self.silent(self.SSSD, sssctl="echo one; echo two", online=""), ["sssd, domain one", "sssd, domain two"])

    def test_an_answer_whose_last_lines_come_late_is_an_answer(self):
        self.assertEqual(self.silent(self.SSSD, online='Online status: Online"; sleep 0.3; echo "Active servers:'), [])

    def test_sssd_that_is_stopped_or_cannot_be_asked(self):
        self.assertEqual(self.silent(self.SSSD, sssctl="exit 1"), ["sssd"])
        self.assertEqual(self.silent(self.SSSD, sssctl=None), ["sssd"])

    def test_another_kind_of_directory_never_passes(self):
        self.assertEqual(self.silent("passwd: files ldap\ngroup: files ldap\n"), ["ldap, which can't be asked"])
        self.assertEqual(self.silent("  passwd: files ldap\n\tgroup:\tfiles\n"), ["ldap, which can't be asked"])

    def test_a_host_without_the_settings_file_never_passes(self):
        self.silent(None, code=1)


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
