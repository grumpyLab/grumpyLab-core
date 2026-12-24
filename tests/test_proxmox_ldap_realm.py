"""Directory logins on a Proxmox node (proxmox_access ldap-realm, set-proxmox-ldap-realm.yml), on an invented node."""

import contextlib
import copy
import importlib.util
import io
import json
from pathlib import Path
import os
import re
import shutil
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
        elif kind == "acl" and what == "delete":
            gone = {"path": name, "roleid": options["roles"], "type": "group", "ugid": options["groups"], "propagate": 1}
            self.acls.remove(gone)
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

    def rights(self, group="lab-admins"):
        return {(acl["path"], acl["roleid"]) for acl in self.node.acls if acl["type"] == "group" and acl["ugid"] == group}

    def test_a_lowered_role_takes_the_old_one_away(self):
        self.run_main()
        others = [acl for acl in self.node.acls if acl["ugid"] != "lab-admins"]
        self.node.acls.append({"path": "/", "roleid": "Administrator", "type": "group", "ugid": "others", "propagate": 1})
        self.data["role"] = "PVEAuditor"
        want = ["acl / PVEAuditor -> group lab-admins", "acl / Administrator taken away from group lab-admins"]
        self.node.commands.clear()
        self.assertEqual(self.run_main("plan"), (0, {"changes": want, "notes": []}))
        self.assertEqual((self.node.commands, self.rights()), ([], {("/", "Administrator")}))
        self.assertEqual(self.run_main(), (0, {"changes": want, "notes": []}))
        self.assertEqual(self.rights(), {("/", "PVEAuditor")})
        self.assertEqual(self.rights("others"), {("/", "Administrator")})
        self.assertEqual([acl for acl in self.node.acls if acl["ugid"] == "agent-ro@pam"], others)
        self.assertEqual(self.run_main(), (0, {"changes": [], "notes": []}))

    def test_a_second_role_set_by_hand_on_everything_goes_too(self):
        self.run_main()
        self.node.acls.append({"path": "/", "roleid": "PVEVMAdmin", "type": "group", "ugid": "lab-admins", "propagate": 1})
        self.assertEqual(self.run_main()[1], {"changes": ["acl / PVEVMAdmin taken away from group lab-admins"], "notes": []})
        self.assertEqual(self.rights(), {("/", "Administrator")})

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


# Stand-ins for the two Perl modules that Proxmox has and the toolbox doesn't. What the directory answers is in $ANSWER.
FAKE_LDAP = """package Net::LDAP; use strict; use warnings;
sub new { my ($class, $url, %how) = @_; return undef if $ENV{ANSWER} eq 'down'; return bless {}, $class }
sub bind { return Net::LDAP::Reply->new($ENV{ANSWER} eq 'refused' ? 49 : 0) }
sub search { return Net::LDAP::Reply->new($ENV{ANSWER} eq 'missing' ? 32 : 0, $ENV{ANSWER} eq 'empty' ? 0 : 1) }
sub unbind { }
package Net::LDAP::Reply;
sub new { my ($class, $code, $count) = @_; return bless { code => $code, count => $count }, $class }
sub code { $_[0]{code} } sub count { $_[0]{count} } sub error_name { "LDAP_CODE_$_[0]{code}" } sub entry { $_[0] }
sub get_value { return ('grace', 'ada') }
1;
"""
FAKE_JSON = "package JSON; use JSON::PP (); use Exporter 'import'; our @EXPORT = qw(encode_json decode_json);\n" \
            "sub encode_json { JSON::PP::encode_json($_[0]) } sub decode_json { JSON::PP::decode_json($_[0]) } 1;\n"


@unittest.skipUnless(shutil.which("perl"), "needs perl")
class DirectoryAnswerTests(unittest.TestCase):
    """ldap-group.pl itself, with a stand-in for the LDAP library."""

    def ask(self, answer):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (folder / "Net").mkdir()
        (folder / "Net/LDAP.pm").write_text(FAKE_LDAP)
        (folder / "JSON.pm").write_text(FAKE_JSON)
        question = {"servers": ["ldap01.lab.example.net"], "ca": "/ca.pem", "bind_dn": "cn=service-bind", "password": "a throwaway password",
                    "group_dn": "cn=lab-admins"}
        done = subprocess.run(["perl", "-e", (ROLE / "files/ldap-group.pl").read_text()], input=json.dumps(question), text=True,
                              capture_output=True, check=False, env={**os.environ, "PERL5LIB": str(folder), "ANSWER": answer})
        self.assertNotIn(question["password"], done.stdout + done.stderr)
        return done

    def test_the_members_are_given_in_order(self):
        done = self.ask("good")
        self.assertEqual((done.returncode, json.loads(done.stdout)), (0, {"server": "ldap01.lab.example.net", "members": ["ada", "grace"]}))

    def test_no_answer_is_never_an_empty_group(self):
        for answer, said in (("down", "no server can be reached"), ("refused", "refuses the login of cn=service-bind: LDAP_CODE_49"),
                             ("missing", "has no group cn=lab-admins: LDAP_CODE_32"), ("empty", "has no posixGroup cn=lab-admins")):
            with self.subTest(answer):
                done = self.ask(answer)
                self.assertEqual((done.returncode, done.stdout), (2, ""))
                self.assertIn(said, done.stderr)


@unittest.skipUnless(shutil.which("ansible-playbook"), "needs ansible-playbook")
class RealPlayTests(unittest.TestCase):
    """The play's own checks, run for real on this machine up to the role, which is left out."""

    REALM = {"name": "lab", "group": "lab-admins", "directory_group": "lab-admins", "role": "Administrator"}

    def play(self, nodes=("node01",), client=True, realm=True, password="a throwaway password"):
        play = yaml.safe_load(PLAYBOOK.read_text())[2]
        del play["vars_files"]
        play.update(become=False, connection="local")
        self.assertEqual(play["tasks"][-1]["name"], "Set the realm and its admins")
        play["tasks"][-1] = {"name": "The role's turn", "ansible.builtin.debug": {"msg": "{{ proxmox_access_realm }}"}}
        play["vars"].update({"pve_access_targets": {name: {"ldap_realm": self.REALM} if realm else {} for name in nodes},
                             "ldap": {"uris": ["ldaps://ldap01.lab.example.net", "ldaps://ldap02.lab.example.net"], "base_dn": "dc=lab"},
                             "identity_server": {"bind_dn": "cn=service-bind,dc=lab"}})
        if client is not False:
            play["vars"]["identity_client"] = {"bind_password_env": "LDAP_BIND_PASSWORD"} if client is True else client
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (folder / "play.yml").write_text(yaml.safe_dump([play], sort_keys=False))
        (folder / "hosts.json").write_text(json.dumps({"proxmox": {"hosts": dict.fromkeys(nodes, {})}}))
        done = subprocess.run(["ansible-playbook", "-i", str(folder / "hosts.json"), str(folder / "play.yml")], cwd=ROOT, text=True,
                              capture_output=True, timeout=300, check=False,
                              env={**os.environ, "ANSIBLE_CONFIG": str(ROOT / "orchestration/ansible/ansible.cfg"), "ANSIBLE_NOCOLOR": "1",
                                   "LDAP_BIND_PASSWORD": password})
        text = " ".join((done.stdout + done.stderr).split())
        if password:
            self.assertNotIn(password, text)
        return done.returncode, text

    def test_complete_settings_reach_the_role(self):
        code, said = self.play()
        self.assertEqual(code, 0, said)
        for text in ("The role's turn", "cn=lab-admins,ou=Groups,dc=lab", "ldap02.lab.example.net"):
            self.assertIn(text, said)

    def test_what_is_missing_is_said_plainly(self):
        no_login = "directory.yaml names no variable with the bind account's password"
        for settings, want in (({"client": False}, no_login), ({"client": None}, no_login), ({"client": {"admin_group": "x"}}, no_login),
                               ({"realm": False}, "node01 has no ldap_realm in proxmox-access.yaml"),
                               ({"nodes": ("node01", "node02")}, "Name one node")):
            with self.subTest(settings):
                code, said = self.play(**settings)
                self.assertNotEqual(code, 0)
                self.assertIn(want, said)
                self.assertNotIn("The role's turn", said)
                self.assertNotIn("undefined", said)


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
