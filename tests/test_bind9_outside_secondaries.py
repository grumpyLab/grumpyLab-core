"""Outside secondaries (dns-server.yaml) may transfer from, and are sent NOTIFY by,
every DNS server, primary or secondary, and pass its firewall."""

from pathlib import Path
import re
import unittest

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "orchestration/ansible/roles/bind9_server"
PLAYBOOKS = ROOT / "orchestration/ansible/playbooks"
OUTSIDE = "198.51.100.13"


def render(template: str, **overrides) -> str:
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(ROLE / "templates")), undefined=jinja2.StrictUndefined)
    env.filters["bool"] = bool
    values = {
        "ansible_managed": "managed",
        "ansible_facts": {"os_family": "Debian"},
        "bind9_server_update_key": {},
        "bind9_server_transfer_key": {},
        "bind9_server_zones": [{"name": "lab.example.net"}, {"name": "2.0.192.in-addr.arpa"}],
        "bind9_server_role": "primary",
        "bind9_server_primaries": [],
        "bind9_server_secondaries": ["192.0.2.32"],
        "bind9_server_outside_secondaries": [OUTSIDE],
        "bind9_server_outside_notify_source": "",
        "bind9_server_zone_dir": "/var/lib/bind",
        "bind9_server_cache_dir": "/var/cache/bind",
        "bind9_server_dnssec_policy": "none",
        "bind9_server_dnssec_key_dir": "/var/lib/bind/keys",
        "bind9_server_key_dir": "/etc/bind/keys",
        "bind9_server_query_sources": ["192.0.2.0/24"],
        "bind9_server_recursion": False,
        "bind9_server_forwarders": [],
        "bind9_server_listen_on": ["any"],
        "bind9_server_listen_on_v6": ["none"],
        "bind9_server_max_cache_size": "64M",
        "bind9_server_query_ipv6": False,
    }
    values.update(overrides)
    return env.get_template(template).render(**values)


def acl(text: str, name: str) -> list[str]:
    body = re.search(r'acl "%s" \{(.*?)\};' % re.escape(name), text, re.S).group(1)
    return [line.strip().rstrip(";") for line in body.splitlines() if line.strip()]


class OutsideSecondaryTests(unittest.TestCase):
    def test_none_by_default(self):
        defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
        self.assertEqual(defaults["bind9_server_outside_secondaries"], [])
        text = render("named.conf.options.j2", bind9_server_outside_secondaries=[])
        self.assertEqual(acl(text, "grumpylab-outside-secondaries"), ["none"])
        secondary = render("named.conf.local.j2", bind9_server_role="secondary",
                           bind9_server_primaries=["192.0.2.31"], bind9_server_outside_secondaries=[])
        self.assertNotIn("also-notify", secondary)

    def test_the_acl_lists_them(self):
        text = render("named.conf.options.j2")
        self.assertEqual(acl(text, "grumpylab-outside-secondaries"), [OUTSIDE])
        self.assertEqual(acl(text, "grumpylab-secondaries"), ["192.0.2.32"])

    def test_they_may_query_the_soa(self):
        # Outside query_sources too: a refused SOA query means the zone is never refreshed.
        for role, primaries in (("primary", []), ("secondary", ["192.0.2.31"])):
            text = render("named.conf.options.j2", bind9_server_role=role, bind9_server_primaries=primaries)
            self.assertIn(OUTSIDE, acl(text, "grumpylab-query"), role)
        text = render("named.conf.options.j2", bind9_server_outside_secondaries=[])
        self.assertEqual(acl(text, "grumpylab-query"), ["localhost", "192.0.2.0/24"])

    def test_a_primary_allows_and_notifies_them(self):
        for key in ({}, {"name": "update-key", "algorithm": "hmac-sha256", "secret": "x"}):
            text = render("named.conf.local.j2", bind9_server_update_key=key)
            self.assertEqual(text.count("grumpylab-outside-secondaries;"), 2, key)
            self.assertEqual(text.count(f"also-notify {{ 192.0.2.32; {OUTSIDE}; }};"), 2)

    def test_a_secondary_allows_and_notifies_them_only(self):
        text = render("named.conf.local.j2", bind9_server_role="secondary", bind9_server_primaries=["192.0.2.31"])
        self.assertEqual(text.count("allow-transfer { localhost; grumpylab-outside-secondaries; };"), 2)
        self.assertEqual(text.count(f"also-notify {{ {OUTSIDE}; }};"), 2)
        self.assertNotIn("192.0.2.32", text)

    def test_a_primary_notifies_them_from_its_service_address(self):
        own = "192.0.2.53"
        text = render("named.conf.local.j2", bind9_server_outside_notify_source=own)
        # Per server: the installation's own secondaries expect the host's own address.
        self.assertEqual(re.findall(r"(?m)^server .*$", text), [f"server {OUTSIDE} {{ notify-source {own}; }};"])
        self.assertLess(text.index("server "), text.index("zone "))
        for without in ({}, {"bind9_server_outside_notify_source": own, "bind9_server_outside_secondaries": []},
                        {"bind9_server_outside_notify_source": own, "bind9_server_role": "secondary", "bind9_server_primaries": ["192.0.2.31"]}):
            self.assertNotIn("notify-source", render("named.conf.local.j2", **without))
        self.assertEqual(yaml.safe_load((ROLE / "defaults/main.yml").read_text())["bind9_server_outside_notify_source"], "")

    def test_the_seed_reads_their_serials(self):
        tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        read = next(t for t in tasks if t["name"] == "Read each secondary's serial for a zone to seed")
        self.assertIn("product(bind9_server_secondaries + bind9_server_outside_secondaries)", read["loop"])

    def test_the_playbooks_pass_them_to_the_role_and_firewall(self):
        settings = (PLAYBOOKS / "tasks/dns-server-settings.yml").read_text()
        self.assertIn("dns_server_outside_secondaries: \"{{ outside_secondaries | default([], true)", settings)
        self.assertIn("(dns_server_outside_secondary_list | default(''))", settings)  # the sandbox: none unless named
        converge = yaml.safe_load((PLAYBOOKS / "converge-dns-server.yml").read_text())
        rules = next(t for t in converge[1]["pre_tasks"] if t["name"] == "Allow DNS from each query source and peer")
        self.assertIn("dns_server_outside_secondaries", rules["loop"])
        role = next(r for r in converge[-1]["roles"] if r["role"] == "bind9_server")
        self.assertEqual(role["bind9_server_outside_secondaries"], "{{ dns_server_outside_secondaries }}")
        self.assertEqual(role["bind9_server_outside_notify_source"], "{{ dns_server_service_addresses | first | default('') }}")
        names = [r["role"] for r in converge[-1]["roles"]]
        self.assertLess(names.index("service_addresses"), names.index("bind9_server"))  # named needs the address


if __name__ == "__main__":
    unittest.main()
