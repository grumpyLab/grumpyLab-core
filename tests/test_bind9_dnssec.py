"""bind9_server signs zones only on a primary with a policy, and never drops signing in one step."""

from pathlib import Path
import unittest

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "orchestration/ansible/roles/bind9_server"


def render(**overrides) -> str:
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(ROLE / "templates")), undefined=jinja2.StrictUndefined)
    values = {
        "ansible_managed": "managed",
        "bind9_server_update_key": {},
        "bind9_server_transfer_key": {},
        "bind9_server_key_dir": "/etc/bind/keys",
        "bind9_server_zones": [{"name": "lab.example.net"}, {"name": "2.0.192.in-addr.arpa"}],
        "bind9_server_role": "primary",
        "bind9_server_primaries": [],
        "bind9_server_secondaries": ["192.0.2.32"],
        "bind9_server_outside_secondaries": [],
        "bind9_server_outside_notify_source": "",
        "bind9_server_zone_dir": "/var/lib/bind",
        "bind9_server_cache_dir": "/var/cache/bind",
        "bind9_server_dnssec_policy": "none",
        "bind9_server_dnssec_key_dir": "/var/lib/bind/keys",
    }
    values.update(overrides)
    return env.get_template("named.conf.local.j2").render(**values)


def tasks() -> list[dict]:
    return yaml.safe_load((ROLE / "tasks/main.yml").read_text())


class Bind9DnssecTests(unittest.TestCase):
    def test_signing_is_off_by_default(self):
        defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
        self.assertEqual(defaults["bind9_server_dnssec_policy"], "none")
        self.assertNotIn("dnssec-policy", render())
        self.assertNotIn("inline-signing", render())

    def test_a_primary_signs_every_zone_inline(self):
        text = render(bind9_server_dnssec_policy="default")
        self.assertEqual(text.count("dnssec-policy default;"), 2)
        self.assertEqual(text.count("inline-signing yes;"), 2)
        self.assertEqual(text.count('key-directory "/var/lib/bind/keys";'), 2)
        self.assertIn("dnssec-policy insecure;", render(bind9_server_dnssec_policy="insecure"))

    def test_a_secondary_never_signs(self):
        # The role refuses a policy on a secondary; the template has no place for one either.
        text = render(bind9_server_role="secondary", bind9_server_primaries=["192.0.2.31"],
                      bind9_server_dnssec_policy="default")
        self.assertIn("type secondary;", text)
        self.assertNotIn("dnssec-policy", text)
        checks = next(t for t in tasks() if t["name"] == "Validate DNS server inputs")["ansible.builtin.assert"]["that"]
        self.assertIn("bind9_server_role == 'primary' or bind9_server_dnssec_policy == 'none'", checks)
        self.assertIn("bind9_server_dnssec_policy in ['none', 'default', 'insecure']", checks)

    def test_none_is_refused_while_keys_remain(self):
        names = [t["name"] for t in tasks()]
        look, refuse = names.index("Look for signing keys left in the key directory"), \
            names.index("Refuse to stop signing without going through insecure")
        # Before anything that would hand named a configuration without signing.
        self.assertLess(look, refuse)
        self.assertLess(refuse, names.index("Declare the zones"))
        self.assertLess(refuse, names.index("Configure server options"))
        task = tasks()[refuse]
        self.assertEqual(task["when"], "bind9_server_dnssec_policy == 'none'")
        self.assertEqual(task["ansible.builtin.assert"]["that"], ["bind9_server_dnssec_left.matched == 0"])
        found = tasks()[look]["ansible.builtin.find"]
        self.assertEqual(found["patterns"], ["K*.private", "K*.key"])


if __name__ == "__main__":
    unittest.main()
