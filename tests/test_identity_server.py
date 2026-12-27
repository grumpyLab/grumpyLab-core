"""The LDAP servers: directory.yaml's validator, slapd's rendered configuration,
the export comparison, and the playbooks' Make targets."""

import base64
import contextlib
import importlib.machinery
import importlib.util
import io
import ipaddress
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import identity_server_config as config  # noqa: E402

ROLE = ROOT / "orchestration/ansible/roles/openldap_server"
COMPARE = ROLE / "files/grumpylab-ldap-compare"
# The tests' own invented configuration (tests/config), never this installation's.
CONFIG = ROOT / "tests/config"


import configuration  # noqa: E402  (the configuration the tests are given)

# Some targets here reach live systems: run them on a live copy, with fakes only.
_LIVE = contextlib.ExitStack()


def setUpModule():
    configuration.live_copy(_LIVE)


def tearDownModule():
    _LIVE.close()


def load(path: Path):
    loader = importlib.machinery.SourceFileLoader(path.name.replace("-", "_"), str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    written, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = written
    return module


class DirectoryConfigTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for path in (config.CONFIG, config.VMS, config.SEGMENTS, config.INVENTORY):
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(CONFIG / path, self.root / path)

    def edit(self, change, path=config.CONFIG):
        data = yaml.safe_load((self.root / path).read_text())
        change(data)
        (self.root / path).write_text(yaml.safe_dump(data))
        return config.validate(self.root)

    def test_test_settings_are_valid(self):
        self.assertEqual(config.validate(CONFIG)[0], [])

    @configuration.real_configuration
    def test_committed_settings_are_valid(self):
        # The validation keeps LDAP out of the DMZ: it stays on this installation's
        # own configuration until the configuration has checks of its own.
        self.assertEqual(config.validate(configuration.CONFIG)[0], [])

    def test_empty_production_values_are_pending(self):
        errors, pending = self.edit(lambda d: d["identity_server_profiles"]["production"].update(schemas=None))
        self.assertEqual(errors, [])
        self.assertEqual(len(pending), 1)

    def test_bad_values_are_errors(self):
        cases = {
            "outside RFC 1918": lambda d: d["ldap"].update(allowed_subnets=["0.0.0.0/0"]),
            "ldap.uris": lambda d: d["ldap"].update(uris=["ldap://ldap01.lab.example.net"]),
            "reader_dn": lambda d: d["identity_server"].update(reader_dn="cn=x,dc=example,dc=com"),
            "bind_dn: must be inside": lambda d: d["identity_server"].pop("bind_dn"),
            "bind_dn: must not be the reader": lambda d: d["identity_server"].update(
                bind_dn=d["identity_server"]["reader_dn"]),
            "tls_min_days": lambda d: d["identity_server"].update(tls_min_days=0),
            "reader_dn_env: not": lambda d: d["identity_server"].pop("reader_dn_env"),
            "reader_password_env: not": lambda d: d["identity_server"].update(reader_password_env="a b"),
        }
        original = (self.root / config.CONFIG).read_text()
        for expected, change in cases.items():
            with self.subTest(expected):
                (self.root / config.CONFIG).write_text(original)
                self.assertIn(expected, "\n".join(self.edit(change)[0]))

    def test_the_client_settings_are_optional_and_checked(self):
        errors, pending = self.edit(lambda d: d.pop("identity_client"))
        self.assertEqual((errors, pending), ([], []))
        errors, pending = self.edit(lambda d: d.update(identity_client={"bind_password_env": "LDAP_BIND_PASSWORD",
                                                                        "admin_group": None}))
        self.assertEqual(errors, [])
        self.assertIn("admin_group is not set (DECIDE", "\n".join(pending))
        self.assertEqual(self.edit(lambda d: d["identity_client"].update(admin_group=""))[0], [])
        for change, expected in ((dict(bind_password_env="a b"), "bind_password_env: not"),
                                 (dict(admin_group="Lab Admins"), "invalid group name")):
            with self.subTest(expected):
                errors, _ = self.edit(lambda d: d.update(identity_client={"bind_password_env": "X", "admin_group": "a",
                                                                          **change}))
                self.assertIn(expected, "\n".join(errors))
        self.assertIn("must be a mapping", "\n".join(self.edit(lambda d: d.update(identity_client="yes"))[0]))

    def test_login_groups_are_decided_and_checked(self):
        errors, pending = self.edit(lambda d: d["identity_client"].pop("login_groups"))
        self.assertEqual(errors, [])
        self.assertIn("login_groups is not set (DECIDE", "\n".join(pending))
        # An empty list is a decision: nobody from the directory logs in there.
        self.assertEqual(self.edit(lambda d: d["identity_client"].update(login_groups={"app01": []})), ([], []))
        for value, expected in (([], "map inventory groups or host names"),
                                ({"App 01": ["a"]}, "invalid inventory group or host name"),
                                ({"app01": "lab-admins"}, "login_groups.app01: must be a list"),
                                ({"app01": ["Lab Admins"]}, "login_groups.app01: must be a list")):
            with self.subTest(expected):
                errors, _ = self.edit(lambda d: d["identity_client"].update(login_groups=value))
                self.assertIn(expected, "\n".join(errors))

    def test_a_login_group_for_nobody_is_warned_about(self):
        def warnings(*keys):
            errors, _ = self.edit(lambda d: d["identity_client"].update(login_groups={key: ["lab-admins"] for key in keys}))
            self.assertEqual(errors, [])
            return config.unknown_logins(self.root)

        self.assertEqual(config.unknown_logins(CONFIG), [])
        self.assertEqual(warnings("ldap_clients", "app01"), [])
        [warning] = warnings("ldap_clients", "ap01")
        self.assertIn("login_groups.ap01: the inventory has no group or host of this name", warning)
        # Ansible never lists `all` among a host's groups, so it would cover nobody either.
        self.assertEqual(len(warnings("all")), 1)

        nested = {"all": {"hosts": {"alone01": None}, "children": {"site": {"children": {"inner": {"hosts": {"deep01": None}}}}}}}
        (self.root / config.INVENTORY).write_text(yaml.safe_dump(nested))
        self.assertEqual(warnings("alone01", "site", "inner", "deep01"), [])
        for empty in ("", "all:\n", "all:\n  children:\n    site:\n"):
            with self.subTest(empty):
                (self.root / config.INVENTORY).write_text(empty)
                self.assertEqual(len(warnings("app01")), 1)

        for client in (None, {"bind_password_env": "X"}, "yes"):  # nothing decided, or an error of its own
            with self.subTest(client):
                self.edit(lambda d: d.update(identity_client=client))
                self.assertEqual(config.unknown_logins(self.root), [])

    def test_a_full_name_is_refused_with_the_way_out(self):
        errors, _ = self.edit(lambda d: d["identity_client"].update(login_groups={"app01.lab.example.net": ["lab-admins"]}))
        self.assertEqual(len(errors), 1)
        self.assertIn("no dots; name one of the host's inventory groups instead", errors[0])

    def test_the_dmz_gets_no_ldap(self):
        # The directory takes only RFC 1918 networks: give the DMZ one, so that only its own error shows.
        self.edit(lambda d: d["network_segments"]["dmz"].update(cidr="10.20.40.0/24"), config.SEGMENTS)
        dmz = ipaddress.IPv4Network("10.20.40.0/24")
        for subnet in (dmz, f"{dmz[88]}/32", dmz.supernet(new_prefix=16)):  # the DMZ, one host in it, a wider network
            with self.subTest(str(subnet)):
                errors, _ = self.edit(lambda d: d["ldap"].update(allowed_subnets=["10.20.30.0/24", str(subnet)]))
                self.assertEqual(len(errors), 1, errors)
                self.assertIn("overlaps the DMZ", errors[0])

    def test_the_dmz_check_follows_segments_yaml(self):
        errors, _ = self.edit(lambda d: d["network_segments"]["dmz"].update(cidr="10.20.30.0/24"), config.SEGMENTS)
        self.assertIn("overlaps the DMZ", "\n".join(errors))

    def test_servers_need_different_ids(self):
        def same_octet(data):
            data["infra_vms"][1]["address"] = "203.0.113.53"
        self.assertIn("server ID", "\n".join(self.edit(same_octet, config.VMS)[0]))


class SlapdConfigTests(unittest.TestCase):
    def render(self, **overrides) -> str:
        env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(ROLE / "templates")),
                                 undefined=jinja2.StrictUndefined, trim_blocks=True)
        env.filters["b64encode"] = lambda text: base64.b64encode(text.encode()).decode()
        values = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
        values.update(ansible_managed="managed", openldap_server_base_dn="dc=example,dc=org", openldap_server_id=53,
                      openldap_server_peers=[{"name": "two.example.org", "address": "192.0.2.54"}], openldap_server_reader_dn="cn=reader,dc=example,dc=org",
                      openldap_server_reader_password='a "quoted" \\ word')
        values.update(overrides)
        return env.get_template("config.ldif.j2").render(**values)

    def syncrepl(self, text: str) -> list[str]:
        return [base64.b64decode(line.split(":: ", 1)[1]).decode()
                for line in text.splitlines() if line.startswith("olcSyncrepl::")]

    def test_access_is_never_anonymous_or_in_clear(self):
        lines = self.render().splitlines()
        self.assertIn("olcDisallows: bind_anon", lines)
        self.assertIn("olcRequires: authc", lines)
        self.assertIn("olcSecurity: simple_bind=128", lines)
        self.assertNotIn("olcRootPW", "\n".join(line for line in lines if not line.startswith("#")))
        hashes = next(line for line in lines if "attrs=userPassword" in line)
        self.assertTrue(hashes.endswith("by anonymous auth by * none"))

    def test_the_shared_client_account_is_refused_before_self(self):
        client = "cn=clients,dc=example,dc=org"
        hashes = next(line for line in self.render(openldap_server_bind_dn=client).splitlines()
                      if "attrs=userPassword" in line)
        self.assertIn(f'attrs=userPassword by dn.exact="{client}" none by self write', hashes)
        self.assertTrue(hashes.endswith("by anonymous auth by * none"))

    def test_replication_checks_the_certificate_and_never_gives_up(self):
        line, = self.syncrepl(self.render())
        self.assertIn("provider=ldaps://two.example.org:636", line)
        self.assertIn("tls_reqcert=demand", line)
        self.assertIn('retry="5 12 60 +"', line)
        self.assertIn(r'credentials="a \"quoted\" \\ word"', line)
        self.assertNotIn("quoted", self.render())

    def test_a_lone_server_does_not_replicate(self):
        text = self.render(openldap_server_peers=[])
        self.assertEqual(self.syncrepl(text), [])
        self.assertNotIn("olcMultiProvider", text)


class CompareTests(unittest.TestCase):
    ENTRY = "dn: uid=a,dc=example\nuid: a\nuserPassword:: e1NTSEF9c2VjcmV0\nentryCSN: 1\n\n"

    def run_compare(self, first: str, second: str, *options: str):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (directory / "a").write_text(first)
        (directory / "b").write_text(second)
        return subprocess.run([sys.executable, str(COMPARE), *options, str(directory / "a"), str(directory / "b")],
                              capture_output=True, text=True)

    def test_order_folding_and_context_csn_do_not_matter(self):
        other = "dn: UID=a,dc=example\nentryCSN: 1\nuserPassword:: e1NTSEF9c2Vj\n cmV0\nuid: a\ncontextCSN: 9\n\n"
        result = self.run_compare(self.ENTRY, other)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("1 with a password hash", result.stdout)

    def test_names_differences_without_values(self):
        result = self.run_compare(self.ENTRY, self.ENTRY.replace("c2VjcmV0", "b3RoZXIx"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("uid=a,dc=example: userpassword", result.stdout)
        for secret in ("c2VjcmV0", "b3RoZXIx", "secret"):
            self.assertNotIn(secret, result.stdout + result.stderr)

    def test_missing_entries_and_operational_attributes(self):
        self.assertEqual(load(COMPARE).differences(load(COMPARE).parse(self.ENTRY), {}, set()),
                         ["only in the first: uid=a,dc=example"])
        changed = self.ENTRY.replace("entryCSN: 1", "entryCSN: 2")
        self.assertEqual(self.run_compare(self.ENTRY, changed).returncode, 1)
        self.assertEqual(self.run_compare(self.ENTRY, changed, "--ignore-operational").returncode, 0)


class LiveSummaryTests(unittest.TestCase):
    """scripts/ldap-live-summary reads the live directory, so it must never show a secret."""

    def setUp(self):
        # The service accounts it keeps readable come from the test configuration.
        with mock.patch.dict(os.environ, {"GRUMPYLAB_CONFIG_DIR": str(CONFIG)}):
            self.summary = load(ROOT / "scripts/ldap-live-summary")

    def test_configuration_hides_passwords(self):
        syncrepl = 'rid=1 provider=ldap://b credentials="s3 cret" searchbase="dc=x"'
        text = ("dn: cn={4}custom,cn=schema,cn=config\ncn: {4}custom\n\n"
                "dn: olcDatabase={1}mdb,cn=config\nolcSuffix: dc=x\nolcRootPW: {SSHA}s3cret\nolcOther: s3cret\n"
                f"olcSyncrepl: {syncrepl}\nolcSyncrepl:: {base64.b64encode(syncrepl.encode()).decode()}\n")
        shown = "\n".join(self.summary.describe_config(text))
        self.assertIn("schema: {4}custom", shown)
        self.assertIn("(has an olcRootPW)", shown)
        self.assertEqual(shown.count("credentials=***"), 2)
        for secret in ("s3cret", "s3 cret", "cret"):
            self.assertNotIn(secret, shown)

    def test_directory_counts_without_values(self):
        person = ("dn: uid=a,dc=x\nobjectClass: posixAccount\nuidNumber: 1210\ngidNumber: 1210\n"
                  f"userPassword:: {base64.b64encode(b'{SSHA}s3cret').decode()}\n\n")
        clear = "dn: uid=b,dc=x\nobjectClass: posixAccount\nuidNumber: 1210\nuserPassword: s3cret\n\n"
        lines = self.summary.describe_data(person + clear)
        shown = "\n".join(lines)
        self.assertIn("{SSHA} 1", shown)
        self.assertIn("no scheme (clear text?) 1", shown)
        self.assertIn("uidnumber: 1 different, 1 outside 65536-99999, used more than once: 1", shown)
        self.assertNotIn("s3cret", shown)
        self.assertEqual(lines[1], self.summary.describe_data(clear + person)[1], "the digest ignores the order")
        self.assertNotEqual(lines[1], self.summary.describe_data(person)[1])

    def test_configuration_never_names_people(self):
        values = [
            '{0}to * by dn.exact="uid=jsmith,ou=People,dc=x" write by dn.base="cn=admin,dc=x" write by * read',
            '{1}to dn.subtree="cn=Jane Smith,ou=People,dc=x" by dn.exact=uid=jsmith,ou=People,dc=x read',
            '{2}to * by dn.exact=cn=jsmith read by dn.exact=cn=admin write by self write',
            '{3}to * by dn="cn=Smith\\, Jane+uid=jsmith,ou=People,dc=x" read',
            '{4}to filter=(uid=jsmith) by set="[uid = jsmith]" read',
            '{5}to * by dn.exact="CN=Admin Smith,dc=x" read by group.exact="cn=jsmith,ou=Groups,dc=x" read',
            '{6}to * by dn.regex="^uid=jsmith,ou=People,dc=x$" read',
        ]
        text = "dn: olcDatabase={1}mdb,cn=config\n" + "".join(f"olcAccess: {value}\n" for value in values)
        text += ('olcLimits: {0}dn.exact="uid=jsmith,ou=People,dc=x" size=unlimited\n'
                 'olcLimits: {1}dn.exact="cn=directory-reader,dc=x" size=unlimited\n'
                 'olcSyncrepl: rid=1 provider=ldap://b binddn="mail=jsmith@x.org,ou=People,dc=x" authcid=jsmith\n')
        shown = "\n".join(self.summary.describe_config(text))
        self.assertNotRegex(shown, "(?i)smith|jane")
        for kept in ('dn.exact="uid=*,ou=People,dc=x" write', 'dn.base="cn=admin,dc=x" write by * read',
                     'dn.exact="cn=directory-reader,dc=x" size=unlimited',
                     "provider=ldap://b"):
            self.assertIn(kept, shown)

    def test_our_own_access_rules_stay_readable(self):
        rule = ('{0}to * by dn.exact=gidNumber=0+uidNumber=0,cn=peercred,cn=external,cn=auth manage by * break')
        self.assertEqual(self.summary.without_names(rule), rule)
        rule = '{2}to dn.base="cn=Subschema" attrs=uid,cn by users read'
        self.assertEqual(self.summary.without_names(rule), rule)

    def test_clients_from_the_log(self):
        bind = 'conn=1 op=0 BIND dn="{}" mech=SIMPLE ssf=0\n'
        log = ('conn=1 fd=1 ACCEPT from IP=192.0.2.20:4000 (IP=0.0.0.0:389)\n'
               + bind.format("cn=service-bind,dc=x") + bind.format("uid=jsmith,ou=People,dc=x") * 2
               + bind.format("uid=ajones,ou=people,dc=x") + bind.format("cn=Smith\\, Jane,ou=People,dc=x")
               + bind.format("jsmith")
               + 'conn=2 op=0 BIND dn="cn=admin,dc=x" mech=SIMPLE bind_ssf=0 ssf=256\n')
        self.assertEqual(self.summary.describe_log(log), [
            "client 192.0.2.20: 1 connections",
            "binds without encryption: (not a DN): 1 accounts, 1 binds",
            "binds without encryption: cn=*,ou=people,dc=x: 1 accounts, 1 binds",
            "binds without encryption: cn=service-bind,dc=x: 1 accounts, 1 binds",
            "binds without encryption: uid=*,ou=people,dc=x: 2 accounts, 3 binds"])

    def test_a_failure_shows_no_value(self):
        bad = "dn: uid=jsmith,dc=x\nobjectClass: posixAccount\nuidNumber: jsmith\n"
        self.summary.run = lambda *command: bad if command[0] == "slapcat" else ""
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.summary.main()
        self.assertIn("(failed: ValueError)", output.getvalue())
        self.assertNotIn("jsmith", output.getvalue().split("== directory")[1])


class PlaybookTests(unittest.TestCase):
    def test_the_dns_firewall_rules_and_named_are_left_alone(self):
        playbook = (ROOT / "orchestration/ansible/playbooks/converge-identity-server.yml").read_text()
        plays = yaml.safe_load(playbook)
        [play] = [p for p in plays if "roles" in p]
        firewall = next(role for role in play["roles"] if role["role"] == "ufw_firewall")
        self.assertEqual(firewall["ufw_firewall_prune_comment"], "LDAP (directory.yaml)")
        self.assertEqual(play["serial"], 1)
        self.assertNotIn("bind9", "\n".join(role["role"] for role in play["roles"]))

    def test_ldap_limit_reaches_the_playbooks(self):
        for target in ("identity-server-converge", "ansible-validate-identity"):
            command = ["make", "--dry-run", "--no-print-directory", target, "LDAP_LIMIT=infra01"]
            output = subprocess.run(command, cwd=ROOT, capture_output=True, text=True).stdout
            self.assertIn("identity_server_limit=infra01", output, target)


if __name__ == "__main__":
    unittest.main()
