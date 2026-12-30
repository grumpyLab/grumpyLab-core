"""scripts/ldap_group.py: one group in the directory, with a small directory in place of the real one."""

import contextlib
import io
from pathlib import Path
import re
import subprocess
import sys
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import configuration  # noqa: E402, F401  (it finds the scripts)
import checkout_paths  # noqa: E402
import ldap_group  # noqa: E402
from ldap_ids import Account, LdapError  # noqa: E402

TREE = checkout_paths.tree(ROOT, ROOT / "tests/config")
SETTINGS = yaml.safe_load((TREE / ldap_group.DIRECTORY).read_text())["ldap"]
BASE, URIS = SETTINGS["base_dn"], SETTINGS["uris"]
ENV = {"LDAP_BIND_DN": f"cn=lookup,{BASE}", "LDAP_BIND_PASSWORD": "b1nd-secret", "LDAP_ADMIN_DN": f"cn=admin,{BASE}", "LDAP_ADMIN_PASSWORD": "adm1n-secret"}


class Directory:
    """Answers as ldapsearch and ldapmodify on the jump host do, for every server."""

    def __init__(self):
        self.people, self.numbers, self.place = ["one", "two", "three"], {1000}, True
        self.groups = {uri: {} for uri in URIS}
        self.replicates, self.calls = True, []
        self.others = []  # (dn, objectClass) of entries of another kind with the group's name
        self.silent = lambda uri, writes: False  # no answer within the time
        self.lost = False  # the change is made, but its answer doesn't come
        self.refuses = {}  # {"search" or "modify" as the admin: the LDAP tool's end}
        self.spelled = {}  # {name: as the directory has it}

    def __call__(self, argv, stdin):
        script = argv[-1]
        self.calls.append((script, stdin))
        uri = next(uri for uri in URIS if uri in script)
        writes = "ldapmodify" in script
        if self.silent(uri, writes):
            raise subprocess.TimeoutExpired(argv, 120)
        code = self.refuses.get("modify" if writes else "search") if stdin.startswith("adm1n-secret") else None
        if code:
            return subprocess.CompletedProcess(argv, code, "", f"ldap_bind: refused ({code})")
        if writes:
            self.write(uri, stdin.split("\n", 1)[1])
            if self.lost:
                raise subprocess.TimeoutExpired(argv, 120)
            return subprocess.CompletedProcess(argv, 0, "", "")
        out = ""
        if "(|(cn=" in script:
            out = "\n".join(f"dn: {dn}\nobjectClass: {kind}\n" for dn, kind in self.others)
        elif "organizationalUnit" in script:
            out = f"dn: ou=Groups,{BASE}\nou: Groups\n" if self.place else ""
        elif "posixAccount" in script:
            asked = re.findall(r"\(uid=([^)]+)\)", script)
            out = "\n".join(f"dn: uid={name},ou=People,{BASE}\nuid: {name}\n" for name in self.people if name.lower() in [a.lower() for a in asked])
        elif "uidNumber=" in script:
            number = int(re.search(r"uidNumber=(\d+)", script)[1])
            used = self.numbers | {gid for groups in self.groups.values() for gid, _ in groups.values()}
            out = f"dn: uid=somebody,ou=People,{BASE}\nobjectClass: posixAccount\n" if number in used else ""
        elif "(cn=" not in script:
            out = "\n".join(f"dn: cn={name},ou=Groups,{BASE}\ncn: {name}\n" for name in self.groups[uri])
        else:
            name = re.search(r"\(cn=([^)]+)\)", script)[1]
            if name in self.groups[uri]:
                gid, members = self.groups[uri][name]
                out = f"dn: cn={name},ou=Groups,{BASE}\ncn: {self.spelled.get(name, name)}\ngidNumber: {gid}\n" + "".join(f"memberUid: {m}\n" for m in members)
        return subprocess.CompletedProcess(argv, 0, out, "")

    def write(self, uri, ldif):
        name = re.search(r"^dn: cn=([^,]+),ou=Groups,", ldif)[1]
        for server in URIS if self.replicates else [uri]:
            if "changetype: add" in ldif:
                self.groups[server][name] = (int(re.search(r"gidNumber: (\d+)", ldif)[1]), re.findall(r"^memberUid: (.+)$", ldif, re.M))
            else:
                gid, members = self.groups[server][name]
                for part in ldif.split("\n-\n"):
                    names = re.findall(r"^memberUid: (.+)$", part, re.M)
                    members = members + names if "add: memberUid" in part else [m for m in members if m not in names]
                self.groups[server][name] = (gid, members)


class GroupTests(unittest.TestCase):
    def setUp(self):
        self.directory = Directory()
        self.enterContext(mock.patch.object(ldap_group, "tree", return_value=TREE))
        self.enterContext(mock.patch("ldap_ids.default_jump", return_value="agent-ro@bastion01"))

    def run_it(self, command, *members, gid=70010, answer="lab-admins\n", name="lab-admins"):
        args = ldap_group.argparse.Namespace(command=command, name=name, gid=gid, member=list(members))
        out = self.said = io.StringIO()
        self.asked = []
        with contextlib.redirect_stdout(out):
            code = ldap_group.run(args, environ=ENV, runner=self.directory, asking=lambda text: self.asked.append(text) or answer, wait=lambda seconds: None)
        return code, out.getvalue()

    def writes(self):
        return [stdin for script, stdin in self.directory.calls if "ldapmodify" in script]

    def refused(self, text, *arguments, **options):
        with self.assertRaisesRegex(LdapError, text) as caught:
            self.run_it(*arguments, **options)
        self.assertIn("Nothing was changed", str(caught.exception))
        self.assertEqual(self.writes(), [])

    def test_a_server_that_does_not_answer_before_the_write(self):
        for uri in URIS:
            with self.subTest(uri=uri):
                self.directory.silent = lambda asked, writes, uri=uri: asked == uri
                self.refused(re.escape(uri) + ".*no answer.*120 seconds", "set", "one")

    def test_no_answer_to_the_write(self):
        self.run_it("set", "one", "two")
        self.directory.lost = True
        with self.assertRaisesRegex(LdapError, "may have been made on " + re.escape(URIS[0]) + "(.|\n)*command again"):
            self.run_it("set", "one")
        self.assertIn("Somebody left", self.said.getvalue())
        self.directory.lost = False
        self.assertIn("Nothing to change", self.run_it("set", "one")[1])

    def test_a_server_that_does_not_answer_after_the_write(self):
        self.run_it("set", "one", "two")
        for uri in URIS:
            with self.subTest(uri=uri):
                self.directory.calls.clear()
                self.directory.silent = lambda asked, writes, uri=uri: asked == uri and not writes and self.writes()
                members = ["one"] if uri == URIS[0] else ["two"]
                with self.assertRaisesRegex(LdapError, re.escape(uri) + "(.|\n)*was made on " + re.escape(URIS[0]) + "(.|\n)*command again"):
                    self.run_it("set", *members)
                self.assertIn("Somebody left", self.said.getvalue())
                self.assertEqual([f"{other} has it" in self.said.getvalue() for other in URIS], [other != uri for other in URIS])

    def test_accounts_that_are_no_persons(self):
        self.directory.people += ["agent", "agent-ro"]
        with mock.patch.object(ldap_group, "managed_accounts", return_value=[Account("agent-ro", 70002, 70002)]):
            for name in ("agent", "agent-ro"):
                self.refused(f"no person's account, so no member: {name}\n", "set", "one", name)
                self.refused("of their own", "set", "one", name=name)

    def test_the_admins_login_is_tried_before_the_question(self):
        self.run_it("set", "one", "two")
        self.directory.calls.clear()
        self.directory.refuses = {"search": 49}
        self.refused("refuses the login of its admin: LDAP_ADMIN_DN or LDAP_ADMIN_PASSWORD is wrong", "set", "one")
        self.assertEqual(self.asked, [])
        self.assertNotIn("Somebody left", self.said.getvalue())
        self.assertEqual(self.run_it("plan", "one")[0], 0)  # a preview needs no admin
        self.directory.refuses = {}
        with mock.patch.dict(ENV, {"LDAP_ADMIN_PASSWORD": ""}):
            self.refused("LDAP_ADMIN_DN and LDAP_ADMIN_PASSWORD must be set", "set", "one")
        self.assertEqual(self.asked, [])

    def test_a_write_that_was_surely_refused_says_so(self):
        self.run_it("set", "one", "two")
        for code in (49, 50, 78):
            with self.subTest(code=code):
                self.directory.refuses = {"modify": code}
                with self.assertRaisesRegex(LdapError, "refused the change(.|\n)*Nothing was changed") as caught:
                    self.run_it("set", "one")
                self.assertNotIn("may have been made", str(caught.exception))
                self.assertNotIn("Somebody left", self.said.getvalue())
        self.directory.refuses = {"modify": 255}  # the way there broke off: nobody knows
        with self.assertRaisesRegex(LdapError, "may have been made"):
            self.run_it("set", "one")
        self.assertIn("Somebody left", self.said.getvalue())

    def test_ctrl_c_at_the_question(self):
        args = ldap_group.argparse.Namespace(command="set", name="lab-admins", gid=70010, member=["one"])
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(LdapError, r"^stopped\. Nothing was changed\.$"):
            ldap_group.run(args, environ=ENV, runner=self.directory, asking=mock.Mock(side_effect=KeyboardInterrupt))
        self.assertEqual(self.writes(), [])

    def test_another_spelling_and_a_persons_own_group(self):
        self.run_it("set", "one")
        self.directory.calls.clear()
        self.directory.spelled = {"lab-admins": "Lab-Admins"}
        self.refused("spells this group Lab-Admins, and hosts that look for lab-admins don't find it", "set", "one")
        self.directory.spelled = {}
        for groups in self.directory.groups.values():
            groups["two"] = (70022, ["two"])
        for name, gid in (("two", 70022), ("three", 70030)):  # one that is there, and a new one
            self.refused(f"{name} is a person's login in the directory, so a group of that name is theirs", "set", "one", name=name, gid=gid)

    def test_a_name_that_may_be_misspelt(self):
        self.run_it("set", "one")
        said = self.run_it("plan", "one", name="lab-admin", gid=70011)[1]
        self.assertIn("lab-admin would be a new group. Groups with a similar name are there: lab-admins.", said)
        self.assertNotIn("similar", self.run_it("plan", "one", name="printers", gid=70011)[1])
        self.assertNotIn("similar", self.run_it("plan", "one", "two")[1])

    def test_ansibles_login_is_named_and_not_refused(self):
        login = ldap_group.ansible_login(TREE)
        self.assertTrue(login)
        self.directory.people.append(login)
        for command in ("plan", "set", "plan"):  # the last one has nothing to change
            code, said = self.run_it(command, "one", login)
            self.assertEqual(code, 0)
            self.assertIn(f"Note: {login} is Ansible's login on the hosts", said.splitlines()[0])
        self.assertNotIn("Ansible's login", self.run_it("plan", "one")[1])

    def test_names_that_belong_to_something_else(self):
        for name in ("root", "sudo", "wheel", "systemd-journal"):
            self.refused("of their own", "plan", "one", name=name)
        self.directory.others = [(f"cn=lab-admins,ou=Groups,{BASE}", "groupOfNames")]
        self.refused(r"another kind of entry \(groupOfNames\)", "plan", "one")
        self.directory.others = [(f"cn=lab-admins,ou=Rules,{BASE}", "sudoRole")]
        self.assertIn(f"also belongs to cn=lab-admins,ou=Rules,{BASE} (sudoRole)", self.run_it("plan", "one")[1])

    def test_a_preview_writes_nothing_and_asks_nothing(self):
        code, said = self.run_it("plan", "one", "two")
        self.assertEqual((code, self.writes(), self.asked), (0, [], []))
        for text in ("new group lab-admins, number 70010", "+ one", "+ two", "objectClass: posixGroup", "nothing was changed"):
            self.assertIn(text, said)

    def test_a_new_group_reaches_every_server(self):
        code, said = self.run_it("set", "two", "one", "two")
        self.assertEqual(code, 0)
        self.assertEqual([groups["lab-admins"] for groups in self.directory.groups.values()], [(70010, ["one", "two"])] * len(URIS))
        self.assertEqual([f"{uri} has it" in said for uri in URIS], [True] * len(URIS))
        self.assertEqual(self.run_it("set", "one", "two")[0], 0)  # again
        self.assertEqual((len(self.writes()), self.asked), (1, []))

    def test_members_come_and_go(self):
        self.run_it("set", "one", "two")
        code, said = self.run_it("set", "one", "three")
        self.assertEqual({groups["lab-admins"][0] for groups in self.directory.groups.values()}, {70010})
        self.assertEqual(sorted(self.directory.groups[URIS[0]]["lab-admins"][1]), ["one", "three"])
        self.assertIn("- two", said)
        self.assertIn("proxmox-ldap-realm", said)
        self.assertNotIn("Somebody left", self.run_it("set", "one", "three", "two")[1])

    def test_what_is_wrong_writes_nothing(self):
        for text, members, options in (
                ("no person with the login nobody", ["one", "nobody"], {}), ("no person with the login ONE", ["ONE"], {}),
                ("at least one member", [], {}), (r"no name for a group or a login: a\)\(uid=\*", ["a)(uid=*"], {}),
                ("no name for a group", ["one"], {"name": "Lab Admins"}), ("in use in the directory", ["one"], {"gid": 70020}),
                ("isn't in the managed block", ["one"], {"gid": 1000}), ("containers' range", ["one"], {"gid": 70500}),
                ("not confirmed", ["one"], {"answer": "yes\n"}), ("not confirmed", ["one"], {"answer": None})):
            with self.subTest(text=text):
                self.directory.numbers.add(70020)
                self.refused(text, "set", *members, **options)
        self.directory.people.append("one")
        self.refused("more than one person with the login one", "set", "one")

    def test_a_number_of_an_agent_account_is_refused(self):
        with mock.patch.object(ldap_group, "managed_accounts", return_value=[Account("agent-ro", 70002, 70002)]):
            self.assertIn("belongs to an account of the configuration", ldap_group.number_errors(70002, TREE)[0])
            self.assertEqual(ldap_group.number_errors(70010, TREE), [])

    def test_a_group_that_is_there_keeps_its_number(self):
        self.run_it("set", "one")
        self.directory.calls.clear()
        self.refused("is there with the number 70010, not 70011", "set", "one", gid=70011)

    def test_without_the_folder_for_groups(self):
        self.directory.place = False
        self.refused("no ou=Groups", "set", "one")

    @unittest.skipIf(len(URIS) < 2, "the test configuration has one server")
    def test_servers_that_differ(self):
        self.directory.groups[URIS[1]]["lab-admins"] = (70010, ["one"])
        self.refused("don't have the same group now", "set", "one", "two")
        self.directory.groups[URIS[1]].clear()
        self.directory.replicates = False
        with self.assertRaisesRegex(LdapError, re.escape(URIS[1]) + " doesn't have it"):
            self.run_it("set", "one")

    def test_passwords_and_accounts_go_the_right_way(self):
        self.run_it("set", "one")
        for script, stdin in self.directory.calls:
            self.assertNotIn("secret", script)
            admin = f"cn=admin,{BASE}" in script  # for the write, and for one look whether its login works
            self.assertEqual(stdin.split("\n")[0], "adm1n-secret" if admin else "b1nd-secret")
            self.assertTrue(admin or "ldapmodify" not in script)
            self.assertIn("LDAPTLS_REQCERT=demand", script)
        self.assertNotIn("userPassword", str(self.directory.calls))


if __name__ == "__main__":
    unittest.main()
