"""Directory logins on a Proxmox node (proxmox_access ldap-realm, set-proxmox-ldap-realm.yml), on an invented node."""

import contextlib
import copy
import importlib.util
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import proxmox_config  # noqa: E402

ROLE = ROOT / "orchestration/ansible/roles/proxmox_access"
PLAYBOOK = ROOT / "orchestration/ansible/playbooks/set-proxmox-ldap-realm.yml"
_spec = importlib.util.spec_from_file_location("ldap_realm", ROLE / "files/ldap-realm.py")
lr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lr)

INPUT = {"realm": {"name": "lab", "server1": "ldap01.lab.example.net", "server2": "ldap02.lab.example.net",
                   "base_dn": "dc=lab,dc=example,dc=net", "bind_dn": "cn=service-bind,dc=lab,dc=example,dc=net",
                   "ca": "/etc/ssl/certs/ca-certificates.crt"},
         "password": "a throwaway password", "group": "lab-admins", "role": "Administrator", "members": ["ada", "grace"]}


class Node:
    """A Proxmox node as pvesh and pveum show and change it."""

    def __init__(self, passwords):
        self.passwords = passwords
        self.domains = {"pam": {"type": "pam"}, "pve": {"type": "pve"}}
        self.groups = {}
        self.users = {"root@pam": {"enable": 1, "groups": ""}, "agent-ro@pam": {"enable": 1, "groups": ""},
                      "terraform@pve": {"enable": 1, "groups": ""}}
        self.acls = [{"path": "/", "roleid": "PVEAuditor", "type": "user", "ugid": "agent-ro@pam", "propagate": 1}]
        self.commands = []

    def run(self, argv, **_):
        answer = self.show(argv) if argv[0] == "pvesh" else self.change(argv)
        return subprocess.CompletedProcess(argv, 0, json.dumps(answer), "")

    def show(self, argv):
        assert argv[1] == "get" and argv[-2:] == ["--output-format", "json"], argv
        path = argv[2]
        if path == "/access/domains":
            return [{"realm": name, "type": value["type"]} for name, value in self.domains.items()]
        if path.startswith("/access/domains/"):
            return self.domains[path.rsplit("/", 1)[1]]
        if path == "/access/groups":
            return [{"groupid": name} for name in self.groups]
        if path == "/access/users":
            assert "--full" in argv
            return [{"userid": name, **value} for name, value in self.users.items()]
        assert path == "/access/acl", path
        return self.acls

    def change(self, argv):
        self.commands.append(argv)
        _, kind, what, name, *rest = argv
        options = dict(zip([key[2:] for key in rest[::2]], rest[1::2]))
        assert len(rest) % 2 == 0, argv
        if kind == "realm":
            if what == "add":  # Proxmox then removes a stored password, unless it is given one
                (self.passwords / f"{name}.pw").unlink(missing_ok=True)
            values = self.domains.setdefault(name, {})
            for key in options.pop("delete", "").split(","):
                values.pop(key, None)
            values.update(options)
        elif kind == "group":
            self.groups[name] = options
        elif kind == "acl":
            self.acls.append({"path": name, "roleid": options["roles"], "type": "group", "ugid": options["groups"], "propagate": 1})
        elif what == "add":
            assert name not in self.users
            self.users[name] = {"enable": 1, "groups": options["groups"]}
        else:
            user = self.users[name]
            if options.get("append"):
                options["groups"] = ",".join(filter(None, [user["groups"], options["groups"]]))
            user.update({key: options[key] for key in ("enable", "groups") if key in options})
        return ""


class RealmTests(unittest.TestCase):
    def setUp(self):
        self.passwords = Path(self.enterContext(tempfile.TemporaryDirectory())) / "realm"
        self.node, self.data = Node(self.passwords), copy.deepcopy(INPUT)
        self.enterContext(mock.patch.object(lr.subprocess, "run", self.node.run))

    def run_main(self, mode="apply"):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = lr.main([mode], io.StringIO(json.dumps(self.data)), self.passwords)
        self.assertNotIn(INPUT["password"], out.getvalue() + err.getvalue())
        return code, json.loads(out.getvalue()) if code == 0 else err.getvalue()

    def admins(self):
        return {name for name, user in self.node.users.items() if "lab-admins" in user["groups"].split(",") and int(user["enable"])}

    def test_the_group_s_members_become_admins_and_a_second_run_changes_nothing(self):
        before = copy.deepcopy(self.node.users)
        code, first = self.run_main()
        self.assertEqual(code, 0, first)
        self.assertEqual(self.admins(), {"ada@lab", "grace@lab"})
        self.assertIn({"path": "/", "roleid": "Administrator", "type": "group", "ugid": "lab-admins", "propagate": 1}, self.node.acls)
        realm = self.node.domains["lab"]
        self.assertEqual({key: realm[key] for key in ("type", "mode", "verify", "server1", "server2", "capath")},
                         {"type": "ldap", "mode": "ldaps", "verify": "1", "server1": "ldap01.lab.example.net",
                          "server2": "ldap02.lab.example.net", "capath": "/etc/ssl/certs/ca-certificates.crt"})
        self.assertNotIn("default", realm)
        self.assertEqual((self.passwords / "lab.pw").read_text(), INPUT["password"])
        for name, user in before.items():  # nobody else was touched
            self.assertEqual(self.node.users[name], user)
        self.node.commands.clear()
        self.assertEqual(self.run_main(), (0, {"changes": [], "notes": []}))
        self.assertEqual(self.node.commands, [])

    def test_the_preview_changes_nothing(self):
        code, shown = self.run_main("plan")
        self.assertEqual((code, self.node.commands, self.passwords.exists()), (0, [], False))
        self.assertIn("user add ada@lab", shown["changes"])
        self.assertIn("password of the realm lab", shown["changes"][:2])

    def test_no_command_holds_the_password(self):
        self.run_main()
        self.assertNotIn(INPUT["password"], json.dumps(self.node.commands))

    def test_who_leaves_is_out_and_switched_off_and_can_come_back(self):
        self.run_main()
        self.node.users["ada@lab"]["groups"] = "lab-admins,others"
        self.data["members"] = ["grace"]
        self.assertIn("user out of lab-admins and switched off: ada@lab", self.run_main()[1]["changes"])
        self.assertEqual(self.admins(), {"grace@lab"})
        self.assertEqual((self.node.users["ada@lab"]["enable"], self.node.users["ada@lab"]["groups"]), ("0", "others"))
        self.assertEqual(self.run_main()[1], {"changes": [], "notes": []})
        self.data["members"] = ["ada", "grace"]
        self.assertIn("user back in lab-admins: ada@lab", self.run_main()[1]["changes"])
        self.assertEqual(self.admins(), {"ada@lab", "grace@lab"})
        self.assertEqual(self.node.users["ada@lab"]["groups"], "others,lab-admins")

    def test_what_was_done_by_hand_stays_and_is_said(self):
        self.run_main()
        self.node.users["ada@lab"]["enable"] = 0
        self.node.users["guest@lab"] = {"enable": 1, "groups": ""}
        self.node.users["root@pam"]["groups"] = "lab-admins"
        self.node.domains["lab"]["default"] = 1
        self.node.acls.append({"path": "/vms", "roleid": "PVEVMAdmin", "type": "group", "ugid": "lab-admins", "propagate": 1})
        self.node.commands.clear()
        _, done = self.run_main()
        self.assertEqual((done["changes"], self.node.commands), ([], []))
        for text in ("ada@lab is in the directory group, but was switched off by hand", "guest@lab is not in the directory group",
                     "root@pam is in the group lab-admins", "is the default on the login page", "also has PVEVMAdmin on /vms"):
            self.assertTrue(any(text in note for note in done["notes"]), (text, done["notes"]))

    def test_a_changed_setting_is_set_back(self):
        self.run_main()
        self.node.domains["lab"].update(verify="0", mode="ldap")
        self.data["realm"]["server2"] = ""
        self.data["password"] = "another throwaway"
        _, done = self.run_main()
        self.assertEqual(done["changes"], ["password of the realm lab", "realm change lab: mode, verify, server2"])
        self.assertEqual((self.node.domains["lab"]["verify"], self.node.domains["lab"]["mode"]), ("1", "ldaps"))
        self.assertNotIn("server2", self.node.domains["lab"])
        self.assertEqual((self.passwords / "lab.pw").read_text(), "another throwaway")

    def test_what_is_refused_changes_nothing(self):
        self.node.domains["other"] = {"type": "ad"}
        cases = ({"members": []}, {"members": ["ada", "x y"]}, {"members": ["a@pam"]}, {"members": ["--groups"]}, {"password": ""},
                 {"group": "Bad Group"}, {"role": "--x"}, {"realm": {**INPUT["realm"], "name": "pam"}},
                 {"realm": {**INPUT["realm"], "name": "other"}}, {"realm": {}}, {"members": None})
        for change in cases:
            with self.subTest(change):
                self.data = {**copy.deepcopy(INPUT), **change}
                code, said = self.run_main()
                self.assertEqual((code, self.node.commands, self.passwords.exists()), (2, [], False), said)

    def test_a_refusal_by_proxmox_stops_and_says_which_command(self):
        real = self.node.run

        def run(argv, **more):
            if argv[:3] == ["pveum", "group", "add"]:
                return subprocess.CompletedProcess(argv, 255, "", "no such thing\n")
            return real(argv, **more)

        with mock.patch.object(lr.subprocess, "run", run):
            code, said = self.run_main()
        self.assertEqual(code, 2)
        self.assertIn("pveum group add lab-admins: no such thing", said)
        self.assertEqual(self.admins(), set())


class DirectoryTests(unittest.TestCase):
    """The program that asks the directory. It runs in the sandbox trial; here only what must never change."""

    def test_the_certificate_is_always_verified(self):
        text = (ROLE / "files/ldap-group.pl").read_text()
        self.assertIn('"ldaps://$name"', text)
        self.assertIn("verify => 'require'", text)
        self.assertNotRegex(text, r"verify\s*=>\s*'(none|optional)'|start_tls|ldap://")

    def test_it_ends_early_only_with_an_error(self):
        code = (ROLE / "files/ldap-group.pl").read_text().split("use strict;")[1]
        self.assertEqual(re.findall(r"\bexit\b[^}]*", code), ["exit 2 "])  # in stop()


class PlaybookTests(unittest.TestCase):
    def setUp(self):
        self.plays = yaml.safe_load(PLAYBOOK.read_text())
        self.tasks = yaml.safe_load((ROLE / "tasks/ldap-realm.yml").read_text())

    def test_the_checked_connection_comes_first(self):
        self.assertEqual(self.plays[1]["ansible.builtin.import_playbook"], "validate-proxmox-connection.yml")
        self.assertEqual((self.plays[2]["hosts"], self.plays[2]["serial"], self.plays[2]["any_errors_fatal"]), ("proxmox", 1, True))
        self.assertEqual(self.plays[2]["tasks"][0]["name"], "Take one node only")

    def test_every_task_with_the_password_is_silent(self):
        def flat(items):
            for item in items:
                yield item
                yield from flat(item.get("block", []))
        found = 0
        for task in flat(self.plays[2]["tasks"] + self.tasks):
            text = yaml.safe_dump({key: value for key, value in task.items() if key != "block"})
            if "proxmox_access_realm_password" in text:
                found += 1
                with self.subTest(task["name"]):
                    self.assertIs(task.get("no_log"), True)
        self.assertEqual(found, 6)

    def test_the_directory_and_the_plan_are_read_in_a_preview_too(self):
        by_name = {task["name"]: task for task in self.tasks}
        for name in ("Read who is in the directory group", "Work out what differs"):
            self.assertIs(by_name[name]["check_mode"], False)
        self.assertNotIn("check_mode", by_name["Set the realm, the group and its members"])

    def test_the_bootstrap_does_not_need_the_directory(self):
        self.assertNotIn("ldap", (ROLE / "tasks/main.yml").read_text())


class SettingTests(unittest.TestCase):
    GOOD = {"name": "lab", "group": "lab-admins", "directory_group": "lab-admins", "role": "Administrator"}

    def test_a_good_setting_and_each_wrong_one(self):
        self.assertEqual(proxmox_config.realm_errors(self.GOOD, {}), [])
        self.assertEqual(proxmox_config.realm_errors({**self.GOOD, "role": "GrumpylabX"}, {"GrumpylabX": []}), [])
        for change in ({"name": "pam"}, {"name": "Lab"}, {"group": "a b"}, {"directory_group": "x,y"}, {"role": "Root"},
                       {"password": "x"}):
            with self.subTest(change):
                self.assertEqual(len(proxmox_config.realm_errors({**self.GOOD, **change}, {})), 1)
        self.assertEqual(len(proxmox_config.realm_errors(None, {})), 1)


if __name__ == "__main__":
    unittest.main()
