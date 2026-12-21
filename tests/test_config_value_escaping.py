# check-fast: slow (over 20 s in make check; make check-fast leaves it out)
"""Configuration values that go into files on hosts can't add lines or settings there
(config-private#337, security review S16).

- Git's name and address for an agent host go into /etc/gitconfig: no control
  characters (line breaks of any kind among them), quotes or backslashes.
- The directory's reader and bind DNs go into slapd's access rules and replication
  settings in quotes: a strict cn=/uid= name under the base DN.
- TXT values in a seeded zone file escape the backslash as well as the quote.
"""

from pathlib import Path
import itertools
import sys
import unittest

import jinja2
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ansible_play  # noqa: E402
from ansible_play import Templar  # noqa: E402

RECORDER = ansible_play.Recorder()
ROOT = Path(__file__).resolve().parents[1]
ROLES = ROOT / "orchestration/ansible/roles"


def checks(role: str, tasks: str, name: str) -> list[str]:
    task = next(t for t in yaml.safe_load((ROLES / role / "tasks" / tasks).read_text()) if t.get("name") == name)
    return task["ansible.builtin.assert"]["that"]


def passes(conditions: list[str], variables: dict) -> bool:
    # Read as `assert` reads its list (a condition, not {{ }}, which treats backslashes
    # differently); one condition per case, each replayed through a real play at the end.
    return RECORDER.condition(variables, "(" + ") and (".join(conditions) + ")")


@unittest.skipUnless(Templar, "ansible-core is needed")
class GitIdentityTests(unittest.TestCase):
    CHECKS = checks("agent_host", "credentials.yml", "Validate the GitHub settings")
    BASE = {
        "agent_host_github_org": "example-org",
        "agent_host_github_api_url": "https://api.github.com",
        "agent_host_github_permissions": {"contents": "write"},
    }

    HOSTS = (f"workbench{number:02d}" for number in itertools.count(1))

    def ok(self, name, email="3000001+example-agent-a[bot]@users.noreply.github.com"):
        # A host of its own per case, so the replay runs all of them in one play.
        host = next(self.HOSTS)
        identities = {host: {"name": name, "email": email}}
        return passes(self.CHECKS, {**self.BASE, "inventory_hostname": host, "agent_host_git_identities": identities})

    def test_a_plain_name_and_an_app_address_pass(self):
        self.assertTrue(self.ok("Agent A"))
        self.assertTrue(self.ok("Agent A", "agent-a@example.net"))

    def test_a_line_break_quote_or_backslash_in_the_name_is_refused(self):
        for name in ("Agent A\n[core]\n\tsshCommand = touch /tmp/x", "Agent\rA", 'Agent "A"', "Agent\\A", "Agent\tA", ""):
            with self.subTest(name=name):
                self.assertFalse(self.ok(name))

    def test_a_final_line_break_or_any_control_character_in_the_name_is_refused(self):
        for name in ("Agent A\n", "Agent\x00A", "Agent\x1bA", "Agent\x7fA", "Agent\x85A", "Agent\u2028A", "Agent\u2029A"):
            with self.subTest(name=name):
                self.assertFalse(self.ok(name))

    def test_a_name_outside_ascii_passes(self):
        self.assertTrue(self.ok("Agent Ä"))

    def test_a_quote_backslash_or_space_in_the_address_is_refused(self):
        for email in ('a"b@example.net', "a\\b@example.net", "a b@example.net", "a@exa\nmple.net", "no-at-sign",
                      "a@example.net\n", "a@example.net\u2028", "a\x85b@example.net"):
            with self.subTest(email=email):
                self.assertFalse(self.ok("Agent A", email))


@unittest.skipUnless(Templar, "ansible-core is needed")
class DirectoryDnTests(unittest.TestCase):
    CHECKS = [c for c in checks("openldap_server", "main.yml", "Validate the directory inputs") if "_dn" in c]
    BASE = {"openldap_server_base_dn": "dc=lab,dc=example,dc=net"}

    def ok(self, reader, bind=""):
        return passes(self.CHECKS, {**self.BASE, "openldap_server_reader_dn": reader, "openldap_server_bind_dn": bind})

    def test_plain_names_under_the_base_pass(self):
        self.assertTrue(self.ok("cn=directory-reader,dc=lab,dc=example,dc=net"))
        self.assertTrue(self.ok("uid=reader,dc=lab,dc=example,dc=net", "cn=service-bind,dc=lab,dc=example,dc=net"))

    def test_a_quote_line_break_or_other_base_is_refused(self):
        for dn in ('cn=a" by * write,dc=lab,dc=example,dc=net', "cn=a\nolcAccess: x,dc=lab,dc=example,dc=net",
                   "cn=a,ou=people,dc=lab,dc=example,dc=net", "cn=reader,dc=other,dc=net",
                   "cn=reader,dc=lab,dc=example,dc=net,dc=evil", "o=reader,dc=lab,dc=example,dc=net",
                   "cn=reader,dc=lab,dc=example,dc=net\n"):
            with self.subTest(dn=dn):
                self.assertFalse(self.ok(dn))
                self.assertFalse(self.ok("cn=directory-reader,dc=lab,dc=example,dc=net", dn))

    def test_the_base_dn_is_escaped_in_the_pattern(self):
        for check in self.CHECKS:
            if "openldap_server_base_dn ~" in check or "~ openldap_server_base_dn" in check:
                self.fail(f"the base DN goes into a pattern unescaped: {check}")
        self.assertEqual(sum("(openldap_server_base_dn | regex_escape)" in c for c in self.CHECKS), 2)


class TxtRecordTests(unittest.TestCase):
    def render(self, value):
        env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(ROLES / "bind9_server/templates")),
                                 undefined=jinja2.StrictUndefined)
        env.globals["now"] = lambda utc, fmt: "20260101"
        soa = {"mname": "ns1.example.test.", "rname": "hostmaster.example.test.",
               "refresh": 1, "retry": 1, "expire": 1, "minimum": 1}
        zone = {"name": "example.test", "records": {"note": {"type": "TXT", "value": value}}}
        text = env.get_template("zone.db.j2").render(zone=zone, bind9_server_soa=soa,
                                                    bind9_server_seed_serials={"example.test": 2026010104})
        # The role chooses the serial (above the secondaries'); the template only writes it.
        self.assertIn("2026010104 ; serial", text)
        return next(line for line in text.splitlines() if line.startswith("note "))

    def test_backslash_and_quote_are_escaped(self):
        self.assertEqual(self.render('a\\b "c"'), 'note 300 IN TXT "a\\\\b \\"c\\""')

    def test_a_trailing_backslash_cannot_swallow_the_closing_quote(self):
        self.assertTrue(self.render("end\\").endswith('"end\\\\"'))


def tearDownModule():
    RECORDER.check()


if __name__ == "__main__":
    unittest.main()
