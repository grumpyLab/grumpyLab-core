import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import configuration  # noqa: E402  (the configuration the tests are given)
import ldap_ids  # noqa: E402
from ldap_ids import Account, Ldap, LdapError, lookup, managed_accounts, parse_ldif, plan_ldif  # noqa: E402

ENV = {"LDAP_URI": "ldap://ldap01.example", "LDAP_BASE_DN": "dc=example,dc=com", "LDAP_BIND_METHOD": "simple",
       "LDAP_READER_DN": "cn=reader,dc=example,dc=com", "LDAP_READER_PASSWORD": "s3cret",
       "LDAP_BIND_DN": "cn=bind,dc=example,dc=com", "LDAP_BIND_PASSWORD": "b1nd"}
USERS = """dn: uid=someone,ou=People,dc=example,dc=com
uid: someone
uidNumber: 1000
gidNumber: 1000

dn: uid=agent-ro,ou=People,dc=example,dc=com
uid: agent-ro
uidNumber: 70002
gidNumber: 70002
"""
GROUPS = """dn: cn=someone,ou=Group,dc=example,dc=com
cn: someone
gidNumber: 1000
"""


class FakeRun:
    def __init__(self, outputs):
        self.outputs, self.calls = list(outputs), []

    def __call__(self, argv, stdin):
        self.calls.append((argv, stdin))
        return subprocess.CompletedProcess(argv, 0, self.outputs.pop(0), "")


class LdapIdsTests(unittest.TestCase):
    ACCOUNTS = [Account("someone", 70100, 70100), Account("agent-ro", 70002, 70002), Account("agent-rw", 70004, 70004)]

    def test_managed_accounts_come_from_repo_data(self):
        names = {a.name: (a.uid, a.gid) for a in managed_accounts()}
        # The IDs the configuration gives the agent accounts.
        shared = yaml.safe_load(configuration.path("metadata/config/shared/defaults/agent-access.yaml").read_text())
        for account in shared["agent_access_accounts"]:
            self.assertEqual(names[account["user"]], (account["uid"], account["gid"]))
        # A retired account's UID, reserved and never used again (docs/specifications/data-specification.md).
        self.assertNotIn(70000, {uid for uid, _ in names.values()})

    def test_parse_ldif_unfolds_lines(self):
        [entry] = parse_ldif("dn: uid=a,ou=People,\n dc=x\nuid: a\n")
        self.assertEqual(entry.dn, "uid=a,ou=People,dc=x")

    def test_plan_changes_only_what_differs(self):
        run = FakeRun([USERS, GROUPS])
        users, groups = lookup(Ldap(ENV, run), self.ACCOUNTS)
        ldif, notes = plan_ldif(self.ACCOUNTS, users, groups)
        self.assertIn("dn: uid=someone,ou=People,dc=example,dc=com", ldif)
        self.assertIn("replace: uidNumber\nuidNumber: 70100\n-\nreplace: gidNumber\ngidNumber: 70100", ldif)
        self.assertIn("dn: cn=someone,ou=Group,dc=example,dc=com", ldif)
        self.assertNotIn("agent-ro,ou=People", ldif)
        self.assertTrue(any("agent-rw: no posixAccount" in n for n in notes))
        self.assertTrue(any("agent-ro: user entry already" in n for n in notes))

    def test_password_goes_on_stdin_not_argv(self):
        run = FakeRun([USERS, GROUPS])
        lookup(Ldap(ENV, run), self.ACCOUNTS)
        argv, stdin = run.calls[0]
        self.assertNotIn("s3cret", " ".join(argv))
        self.assertTrue(stdin.startswith("s3cret\n"))
        self.assertIn("-ZZ", argv[-1])
        self.assertIn("cn=reader,dc=example,dc=com", argv[-1])

    def test_tls_verification_is_on_unless_skipped(self):
        run = FakeRun([USERS, USERS])
        Ldap(ENV, run).search("(uid=x)", [])
        # Asked for by the tool itself: the jump host's own settings may ask for less.
        self.assertIn("export LDAPTLS_REQCERT=demand LDAPTLS_CACERT=/etc/ssl/certs/ca-certificates.crt; ",
                      run.calls[0][0][-1])
        Ldap(ENV, run, verify_tls=False).search("(uid=x)", [])
        self.assertIn("LDAPTLS_REQCERT=allow", run.calls[1][0][-1])
        self.assertNotIn("demand", run.calls[1][0][-1])
        self.assertIn("-ZZ", run.calls[1][0][-1])

    def test_without_the_ca_file_it_says_so_and_connects_to_nothing(self):
        """The command itself, run here; it ends before the LDAP tool, which this machine may not have."""
        def here(argv, stdin):
            return subprocess.run(["sh", "-c", argv[-1]], input=stdin, capture_output=True, text=True, timeout=30)
        with tempfile.TemporaryDirectory() as tmp:
            empty = Path(tmp) / "empty.crt"
            empty.touch()
            for path in (empty, Path(tmp) / "missing.crt"):
                with self.subTest(path=path.name), mock.patch.object(ldap_ids, "CA_FILE", str(path)):
                    with self.assertRaises(LdapError) as raised:
                        Ldap(ENV, here).search("(uid=x)", [])
                    self.assertIn(f"{path} is missing, empty or not readable on {os.uname().nodename}", str(raised.exception))
                    self.assertIn("rc 78", str(raised.exception))
                    self.assertNotIn("s3cret", str(raised.exception))

    def test_an_unclear_refusal_names_both_causes(self):
        # Over ldaps:// the LDAP tools report a refused certificate as a server that can't be contacted.
        def refused(argv, stdin):
            return subprocess.CompletedProcess(argv, 255, "", "ldap_sasl_bind(SIMPLE): Can't contact LDAP server (-1)")
        environ = {**ENV, "LDAP_URI": "ldaps://ldap01.example"}
        with self.assertRaises(LdapError) as raised:
            Ldap(environ, refused, jump="agent-ro@gate01").search("(uid=x)", [])
        self.assertIn("can't be reached from gate01, or its certificate isn't valid", str(raised.exception))
        self.assertIn(ldap_ids.CA_FILE, str(raised.exception))
        with self.assertRaises(LdapError) as raised:
            Ldap(environ, refused, jump="agent-ro@gate01", verify_tls=False).search("(uid=x)", [])
        self.assertNotIn("certificate", str(raised.exception))  # it wasn't checked

    def test_modify_uses_the_chosen_identity_and_sends_ldif(self):
        run = FakeRun(["modifying entry\n"])
        Ldap(ENV, run).modify("dn: x\nchangetype: modify\n", "bind")
        argv, stdin = run.calls[0]
        self.assertIn("ldapmodify", argv[-1])
        self.assertIn("cn=bind,dc=example,dc=com", argv[-1])
        self.assertEqual(stdin, "b1nd\ndn: x\nchangetype: modify\n")

    def test_missing_settings_and_duplicates_refused(self):
        with self.assertRaises(LdapError):
            Ldap({k: v for k, v in ENV.items() if k != "LDAP_URI"}, FakeRun([]))
        with self.assertRaises(LdapError):
            Ldap({k: v for k, v in ENV.items() if k != "LDAP_READER_PASSWORD"}, FakeRun([])).search("(uid=x)", [])
        with self.assertRaises(LdapError):
            lookup(Ldap(ENV, FakeRun([USERS + "\n" + USERS, GROUPS])), self.ACCOUNTS)
        with self.assertRaisesRegex(LdapError, "LDAP_READER_DN must be a full DN"):
            Ldap({**ENV, "LDAP_READER_DN": "directory-reader"}, FakeRun([])).search("(uid=x)", [])

    def test_failure_detail_redacts_the_password(self):
        def run(argv, stdin):
            return subprocess.CompletedProcess(argv, 49, "", "bind failed for s3cret")
        with self.assertRaises(LdapError) as ctx:
            Ldap(ENV, run).search("(uid=x)", [])
        self.assertNotIn("s3cret", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
