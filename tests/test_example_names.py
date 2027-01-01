"""The page of example names (scripts/example_names.py). Its tests use an invented installation only."""

import os
from pathlib import Path
import sys
import tempfile
import textwrap
import unittest
import unittest.mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import config_check  # noqa: E402
import example_names as names  # noqa: E402

EXAMPLE = """\
format: 1
entries:
  - {role: Lab domain, example: lab.example.net}
  - {role: Hypervisor node 1, example: node01, address: 192.0.2.11}
  - {role: Older DNS server, example: old-dns-a, address: 192.0.2.31}
  - {role: Directory account, example: service-bind}
  - {role: Container host, example: app01, address: 203.0.113.42}
"""
# An invented installation: names and addresses are reserved for documentation.
FILES = {
    "net.yaml": "dns: {search_domain: home.example.org, resolvers: [198.51.100.7]}\n",
    "nodes.yaml": "nodes:\n  - {name: wren01, ip: 198.51.100.21}\n",
    "inventory.yaml": "all:\n  hosts:\n    thrush: {ansible_host: 198.51.100.40}\n",
    "zone.yaml": "ns1: {type: A, value: 198.51.100.7}\nrobin: {type: A, value: 198.51.100.7}\n"
                 "wren01: {type: A, value: 198.51.100.21}\n",
    "dir.yaml": "bind_dn: cn=lookup,dc=home,dc=example,dc=org\n",
    "docs/spec.md": "# Spec\n\n## Hypervisor nodes\n\n<a id=\"accounts\"></a>Text.\n",
}
CONFIG = """\
format: 1
example_lab: example-lab.yaml
page: docs/names.md
title: Lab names
entries:
  - role: Lab domain
    example: lab.example.net
    name: {file: net.yaml, path: dns.search_domain}
  - role: Hypervisor node 1
    example: node01
    name: {file: nodes.yaml, path: nodes.0.name}
    address: {file: zone.yaml, path: '{name}.value'}
    rule: docs/spec.md#hypervisor-nodes
  - role: Older DNS server
    example: old-dns-a
    address: {file: net.yaml, path: dns.resolvers.0}
    name: {file: zone.yaml, key_for: address, exclude: '^ns\\d+$'}
  - role: Directory account
    example: service-bind
    name: {file: dir.yaml, path: bind_dn, pattern: '^cn=([^,]+)'}
    rule: docs/spec.md#accounts
  - role: Container host
    example: app01
    name: {file: inventory.yaml, path: all.hosts.@0}
    address: {file: inventory.yaml, path: 'all.hosts.{name}.ansible_host'}
"""


class ExampleNamesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for name, text in {**FILES, "example-lab.yaml": EXAMPLE, "names.yaml": CONFIG}.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text)

    def tearDown(self):
        self.tmp.cleanup()

    def run_main(self, *argv):
        lines = []
        code = names.main([*argv, "--root", str(self.root)], out=lines.append, err=lines.append)
        return code, lines

    def edit(self, name, old, new):
        path = self.root / name
        self.assertIn(old, path.read_text())
        path.write_text(path.read_text().replace(old, new))

    def test_the_page_names_each_real_value_and_links_the_rule_from_its_folder(self):
        self.assertEqual(self.run_main("write", "names.yaml"), (0, ["Wrote docs/names.md."]))
        page = (self.root / "docs/names.md").read_text()
        self.assertIn("| Lab domain | `lab.example.net` | `home.example.org` |  |  |", page)
        self.assertIn("| Hypervisor node 1 | `node01` | `wren01` | `198.51.100.21` | "
                      "[spec.md#hypervisor-nodes](spec.md#hypervisor-nodes) |", page)
        self.assertIn("| Older DNS server | `old-dns-a` | `robin` | `198.51.100.7` |  |", page)
        self.assertIn("| Directory account | `service-bind` | `lookup` |  | [spec.md#accounts](spec.md#accounts) |", page)
        self.assertIn("| Container host | `app01` | `thrush` | `198.51.100.40` |  |", page)
        self.assertEqual(self.run_main("check", "names.yaml")[0], 0)

    def test_a_changed_configuration_or_page_fails_the_check(self):
        self.run_main("write", "names.yaml")
        self.edit("nodes.yaml", "wren01", "wren02")
        self.edit("zone.yaml", "wren01:", "wren02:")
        code, lines = self.run_main("check", "names.yaml")
        self.assertEqual(code, 1)
        self.assertIn("doesn't match", lines[0])
        self.run_main("write", "names.yaml")
        self.edit("docs/names.md", "wren02", "wren03")
        self.assertEqual(self.run_main("check", "names.yaml")[0], 1)

    def test_a_value_that_is_not_found_fails(self):
        cases = [
            ("nodes.yaml", "nodes:\n  - {name: wren01, ip: 198.51.100.21}\n", "nodes: []\n", "is not found"),
            ("zone.yaml", "robin:", "ns2:", "0 keys"),
            ("dir.yaml", "cn=lookup", "uid=lookup", "pattern doesn't match"),
            ("docs/spec.md", "## Hypervisor nodes", "## Nodes", "no heading #hypervisor-nodes"),
        ]
        for name, old, new, message in cases:
            with self.subTest(message=message):
                self.tearDown()
                self.setUp()
                self.run_main("write", "names.yaml")
                self.edit(name, old, new)
                code, lines = self.run_main("check", "names.yaml")
                self.assertEqual(code, 2)
                self.assertIn(message, lines[0])

    def test_an_example_name_must_be_in_the_example_lab_once(self):
        self.edit("names.yaml", "example: old-dns-a", "example: sparrow")
        code, lines = self.run_main("check", "names.yaml")
        self.assertEqual(code, 2)
        self.assertIn("sparrow is not in the example lab", lines[0])
        self.edit("names.yaml", "example: sparrow", "example: node01")
        self.assertIn("listed twice", self.run_main("check", "names.yaml")[1][0])

    def test_an_unknown_format_is_refused(self):
        self.edit("names.yaml", "format: 1", "format: 2")
        code, lines = self.run_main("write", "names.yaml")
        self.assertEqual(code, 2)
        self.assertIn("format 2", lines[0])

    def test_the_example_lab_alone_prints_its_own_names(self):
        code, lines = self.run_main("write", "example-lab.yaml")
        self.assertEqual(code, 0)
        self.assertIn("| Hypervisor node 1 | `node01` | `node01` | `192.0.2.11` |  |", lines[0])
        self.assertEqual(self.run_main("check", "example-lab.yaml"), (0, ["example-lab.yaml: every value is found."]))

    def test_anchors_follow_githubs_rules(self):
        text = textwrap.dedent("""\
            # A title
            ## 1. Accounts
            ## Ansible's login and `Rundeck`
            ## Ansible's login and `Rundeck`
            ```
            # not a heading
            ```
            """)
        self.assertEqual(names.anchors(text), {"a-title", "1-accounts", "ansibles-login-and-rundeck",
                                               "ansibles-login-and-rundeck-1"})


class ConfigurationTreeTests(unittest.TestCase):
    """After the split: the list and its page in the configuration tree, the rules and example lab in the core."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.config = Path(self.tmp.name)
        # The core's own example lab and a document of the core, so the list checks against them.
        first = yaml.safe_load((ROOT / "docs/example-lab.yaml").read_text())["entries"][0]
        files = {
            "grumpylab-config.yaml": "example: false\n",
            "metadata/networks/net.yaml": "dns: {search_domain: home.example.org}\n",
            "metadata/config/private/example-names.yaml": textwrap.dedent(f"""\
                format: 1
                example_lab: docs/example-lab.yaml
                page: docs/names.md
                entries:
                  - role: {first['role']}
                    example: {first['example']}
                    name: {{file: metadata/networks/net.yaml, path: dns.search_domain}}
                    rule: docs/example-lab.yaml
                """),
        }
        for name, text in files.items():
            (self.config / name).parent.mkdir(parents=True, exist_ok=True)
            (self.config / name).write_text(text)
        (self.config / "docs").mkdir()
        self.row = f"| {first['role']} | `{first['example']}` | `home.example.org` |  | "

    def tearDown(self):
        self.tmp.cleanup()

    def run_main(self, *argv, environ=None):
        lines = []
        with unittest.mock.patch.dict(os.environ, environ or {}):
            code = names.main(list(argv), out=lines.append, err=lines.append)
        return code, lines

    def test_grumpylab_config_dir_names_the_tree_of_the_list_and_its_page(self):
        environ = {"GRUMPYLAB_CONFIG_DIR": str(self.config)}
        code, lines = self.run_main("write", "metadata/config/private/example-names.yaml", environ=environ)
        self.assertEqual((code, lines), (0, ["Wrote docs/names.md."]))
        page = (self.config / "docs/names.md").read_text()
        self.assertFalse((ROOT / "docs/names.md").exists())
        self.assertIn("from `metadata/config/private/example-names.yaml`", page)
        self.assertIn(self.row + f"[example-lab.yaml]({names.CORE_DOCS}/docs/example-lab.yaml) |", page)
        self.assertEqual(self.run_main("check", "metadata/config/private/example-names.yaml", environ=environ)[0], 0)

    def test_config_dir_option_and_a_changed_value_fails_the_check(self):
        args = ("metadata/config/private/example-names.yaml", "--config-dir", str(self.config))
        self.assertEqual((self.run_main("write", *args)[0], config_check.names_page(self.config)), (0, []))
        net = self.config / "metadata/networks/net.yaml"
        net.write_text(net.read_text().replace("home.example.org", "away.example.org"))
        self.assertEqual(self.run_main("check", *args)[0], 1)
        self.assertIn("doesn't match", config_check.names_page(self.config)[0])  # make config-check

    def test_a_rule_is_a_document_of_the_core(self):
        self.assertTrue((ROOT / "docs/example-lab.yaml").is_file())
        listing = self.config / "metadata/config/private/example-names.yaml"
        listing.write_text(listing.read_text().replace("rule: docs/example-lab.yaml", "rule: docs/nowhere.md"))
        code, lines = self.run_main("check", "metadata/config/private/example-names.yaml", "--config-dir", str(self.config))
        self.assertEqual(code, 2)
        self.assertIn("rule docs/nowhere.md does not exist", lines[0])


class CoreExampleLabTests(unittest.TestCase):
    """The core's example lab: read by this version, one name per role, reserved addresses only."""

    def test_the_example_lab_is_format_1_with_unique_roles_and_names(self):
        data = yaml.safe_load((ROOT / "docs/example-lab.yaml").read_text())
        self.assertEqual(data["format"], 1)
        entries = data["entries"]
        self.assertEqual(len({e["role"] for e in entries}), len(entries))
        self.assertEqual(len({e["example"] for e in entries}), len(entries))
        _, table = names.rows(ROOT / "docs/example-lab.yaml", ROOT)
        self.assertEqual(len(table), len(entries))

    def test_its_addresses_are_reserved_for_documentation_or_benchmarks(self):
        import ipaddress
        reserved = [ipaddress.ip_network(n) for n in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24",
                                                     "198.18.0.0/15")]
        for entry in yaml.safe_load((ROOT / "docs/example-lab.yaml").read_text())["entries"]:
            for value in (entry["example"], entry.get("address", "")):
                try:
                    network = ipaddress.ip_network(value, strict=False)
                except ValueError:
                    continue
                self.assertTrue(any(network.subnet_of(r) for r in reserved), value)


if __name__ == "__main__":
    unittest.main()
