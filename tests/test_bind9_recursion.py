"""The bind9_server options template keeps recursion to the query ACL."""

from pathlib import Path
import re
import unittest

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "orchestration/ansible/roles/bind9_server"


def render(**overrides) -> str:
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(ROLE / "templates")), undefined=jinja2.StrictUndefined)
    env.filters["bool"] = bool  # Ansible's filter; the values here are real booleans.
    values = {
        "ansible_managed": "managed",
        "ansible_facts": {"os_family": "Debian"},
        "bind9_server_query_sources": ["192.0.2.0/24", "203.0.113.0/24"],
        "bind9_server_role": "primary",
        "bind9_server_primaries": [],
        "bind9_server_secondaries": [],
        "bind9_server_outside_secondaries": [],
        "bind9_server_cache_dir": "/var/cache/bind",
        "bind9_server_listen_on": ["any"],
        "bind9_server_listen_on_v6": ["none"],
        "bind9_server_recursion": True,
        "bind9_server_forwarders": [],
        "bind9_server_query_ipv6": False,
        "bind9_server_max_cache_size": "512m",
    }
    values.update(overrides)
    return env.get_template("named.conf.options.j2").render(**values)


class Bind9RecursionTests(unittest.TestCase):
    def test_recursion_only_for_the_query_acl(self):
        text = render()
        self.assertIn("recursion yes;", text)
        self.assertIn("allow-recursion { grumpylab-query; };", text)
        self.assertIn("allow-query-cache { grumpylab-query; };", text)
        acl = text.split('acl "grumpylab-query" {', 1)[1].split("};", 1)[0]
        self.assertEqual(acl.split(), ["localhost;", "192.0.2.0/24;", "203.0.113.0/24;"])
        self.assertNotIn("forwarders", text)

    def test_a_secondary_answers_its_primaries(self):
        # A rebuilt primary reads the secondary's serial before seeding a zone.
        def acl(text):
            return text.split('acl "grumpylab-query" {', 1)[1].split("};", 1)[0]
        secondary = acl(render(bind9_server_role="secondary", bind9_server_primaries=["198.51.100.1"]))
        self.assertIn("198.51.100.1;", secondary.split())
        primary = acl(render(bind9_server_primaries=["198.51.100.1"]))
        self.assertNotIn("198.51.100.1;", primary.split())

    def test_the_validation_asks_as_a_stranger_too(self):
        plays = yaml.safe_load((ROOT / "orchestration/ansible/playbooks/validate-dns-server.yml").read_text())
        server = next(play["tasks"] for play in plays if play["name"] == "Validate the DNS server on the host")
        names = [task["name"] for task in server]
        ask = server[names.index("Ask from an address that is not in query_sources")]
        verdict = server[names.index("Assert that it gets nothing")]
        self.assertIn("dig -b 127.0.0.2 @127.0.0.1", ask["ansible.builtin.command"])
        self.assertEqual([item.split()[0] for item in ask["loop"]], ["+recurse", "+norecurse", "+norecurse"])
        self.assertEqual(ask["when"], verdict["when"])
        # After the outside names, so that the cache holds the name it asks for.
        self.assertGreater(names.index(ask["name"]), names.index("Check outside names and DNSSEC validation"))
        condition = jinja2.Environment().compile_expression(verdict["ansible.builtin.assert"]["that"])
        for answer, passes in ((";; ->>HEADER<<- opcode: QUERY, status: REFUSED, id: 1", True), ("status: NOERROR", False), ("", False)):
            self.assertEqual(condition(item={"stdout": answer}), passes, answer)

    def test_forwarders_and_authoritative_only(self):
        self.assertIn("forwarders { 192.0.2.1; };", render(bind9_server_forwarders=["192.0.2.1"]))
        text = render(bind9_server_recursion=False)
        self.assertIn("recursion no;", text)
        self.assertIn("allow-recursion { none; };", text)

    def test_recursion_asks_over_ipv4_only_unless_the_host_has_ipv6(self):
        setting = "query-source-v6 none;"
        self.assertIn(setting, render())
        self.assertNotIn(setting, render(bind9_server_query_ipv6=True))
        self.assertNotIn(setting, render(bind9_server_recursion=False))
        defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
        self.assertIs(defaults["bind9_server_query_ipv6"], False)

    def test_on_redhat_named_s_own_option_does_it(self):
        # BIND 9.18 there doesn't know query-source-v6 none, and named would refuse to start.
        text = render(ansible_facts={"os_family": "RedHat"})
        self.assertNotIn("query-source-v6", text)
        self.assertIn('include "/etc/crypto-policies/back-ends/bind.config";', text)
        self.assertNotIn("crypto-policies", render())
        [task] = [task for task in yaml.safe_load((ROLE / "tasks/main.yml").read_text())
                  if task["name"] == "Keep named off IPv6 when it recurses (RedHat)"]
        line = jinja2.Environment()
        line.filters["bool"] = bool
        for recursion, ipv6, wanted in ((True, False, 'OPTIONS="-4"'), (True, True, 'OPTIONS=""'), (False, False, 'OPTIONS=""')):
            self.assertEqual(line.from_string(task["ansible.builtin.lineinfile"]["line"]).render(
                bind9_server_recursion=recursion, bind9_server_query_ipv6=ipv6), wanted)
        self.assertEqual(task["notify"], "Restart named")  # a reload doesn't read it

    def test_recursion_limits_the_cache(self):
        self.assertIn("max-cache-size 512m;", render())
        self.assertIn("max-cache-size 1g;", render(bind9_server_max_cache_size="1g"))
        # Without recursion, named's own default is already only 2 MB.
        self.assertNotIn("max-cache-size", render(bind9_server_recursion=False))
        defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
        self.assertEqual(defaults["bind9_server_max_cache_size"], "512m")

    def test_role_refuses_recursion_for_public_sources(self):
        tasks = (ROLE / "tasks/main.yml").read_text()
        self.assertIn("never an open resolver", tasks)
        pattern = re.search(r"reject\('match', '([^']+)'\)", tasks).group(1)
        for cidr in ("10.10.0.0/24", "172.20.2.0/24", "172.31.0.0/16", "192.168.1.0/24"):
            self.assertTrue(re.match(pattern, cidr), cidr)
        for cidr in ("0.0.0.0/0", "8.8.8.0/24", "172.32.0.0/16", "192.169.0.0/16"):
            self.assertFalse(re.match(pattern, cidr), cidr)


if __name__ == "__main__":
    unittest.main()
