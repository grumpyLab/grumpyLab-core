"""A setting that names a file names one inside the configuration, and a check quotes no file in an error.

Everything here is invented: a copy of the test data, and files in a temporary folder.
"""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
import configuration  # noqa: E402  (the configuration the tests are given)
sys.path.insert(0, str(ROOT / "scripts"))
import checkout_paths  # noqa: E402
import example_names  # noqa: E402
import expected_values  # noqa: E402

DNS = "metadata/config/private/dns-server.yaml"
SANDBOX = "metadata/config/private/agent-sandbox.yaml"
AGENTS = "metadata/config/private/agent-hosts.yaml"
OPERATORS = "metadata/config/private/operators.yaml"
NODES = "hosts/hypervisors/proxmox-standalone-nodes.yaml"
MARK = "invented-mark"


class Copy(unittest.TestCase):
    """A copy of the test data, and a file beside it that no check may show."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.config = self.tmp / "config"
        shutil.copytree(configuration.TEST_DATA, self.config, ignore=shutil.ignore_patterns(".terraform"))
        (self.config / OPERATORS).write_text("operators: []\n")
        self.outside = self.tmp / "outside.yaml"
        self.outside.write_text(f"{MARK}: {{type: {MARK}}}\n")

    def edit(self, name, change):
        data = yaml.safe_load((self.config / name).read_text())
        change(data)
        (self.config / name).write_text(yaml.safe_dump(data))

    def run_check(self, script):
        done = subprocess.run([sys.executable, str(ROOT / "scripts" / script)], capture_output=True, text=True, check=False,
                              env={**os.environ, checkout_paths.CONFIG_VARIABLE: str(self.config)})
        return done.returncode, done.stdout + done.stderr

    def refused(self, *texts, script="validate-config.py"):
        code, said = self.run_check(script)
        self.assertEqual(code, 1, said)
        self.assertNotIn("Traceback", said)
        self.assertNotIn(MARK, said)
        for text in texts:
            self.assertIn(text, said)


class PathTests(Copy):
    def test_only_a_file_inside(self):
        (self.config / "hosts/inner.yaml").symlink_to(self.config / DNS)
        (self.config / "hosts/outer.yaml").symlink_to(self.outside)
        named = checkout_paths.named_file
        for value in (DNS, f"./{DNS}", "hosts/inner.yaml", "hosts/not-there-yet.yaml"):
            with self.subTest(allowed=value):
                self.assertEqual(named(self.config, value, (".yaml",)), self.config / value)
        for value, text in ((str(self.outside), "inside the configuration"), ("hosts/../../outside.yaml", "inside the configuration"),
                            ("", "inside the configuration"), (None, "inside the configuration"), (["hosts"], "inside the configuration"),
                            ("hosts/outer.yaml", "through a link"), ("hosts/x.txt", "must end in .yaml"),
                            ("docs/x.yaml", "not one of the configuration's files"), ("secrets/runtime/x.yaml", "key folder"),
                            ("Secrets/Runtime/x.yaml", "key folder")):
            with self.subTest(refused=value), self.assertRaisesRegex(ValueError, text):
                named(self.config, value, (".yaml",))

    def test_links_that_lead_out_are_found(self):
        self.assertEqual(checkout_paths.outside_links(self.config), [])
        (self.config / "hosts/inner.yaml").symlink_to(self.config / DNS)
        (self.config / "hosts/outer.yaml").symlink_to(self.outside)
        (self.config / "metadata/config/private/folder").symlink_to(self.tmp)
        shutil.rmtree(self.config / "metadata/networks", ignore_errors=True)
        (self.config / "metadata/networks").symlink_to(self.tmp)
        self.assertEqual(checkout_paths.outside_links(self.config),
                         ["hosts/outer.yaml", "metadata/config/private/folder", "metadata/networks"])

    def test_a_yaml_error_says_only_the_line(self):
        try:
            yaml.safe_load(f"a: 1\nb: '{MARK}\n")
        except yaml.YAMLError as error:
            self.assertRegex(checkout_paths.yaml_problem(error), r"^not valid YAML \(line \d+\)$")


class ValidatorTests(Copy):
    def test_the_copy_passes(self):
        code, said = self.run_check("validate-config.py")
        self.assertEqual(code, 0, said)

    def test_a_zone_file(self):
        def source(value):
            return lambda data: data["zones"][0].update(source=value)

        self.edit(DNS, source(str(self.outside)))
        self.refused("zone lab.example.net: source", "inside the configuration")
        zone = "services/dns/zones/lab.example.net.yaml"
        self.edit(DNS, source(zone))
        (self.config / zone).write_text(f"a: 1\nb: '{MARK}\n")
        self.refused(f"zone lab.example.net: source '{zone}' is not valid YAML (line")

    def test_the_other_files_that_settings_name(self):
        for name, change, where in (
                (NODES, lambda data: data["hypervisors"][0].update(api_ca_file=str(self.outside)), "node01.api_ca_file"),
                (SANDBOX, lambda data: data["inner"].update(ca_file=str(self.outside)), "inner.ca_file"),
                (SANDBOX, lambda data: data["inner"].update(known_hosts=str(self.outside)), "inner.known_hosts"),
                (SANDBOX, lambda data: data["inner"].update(ssh_config="../outside.yaml"), "inner.ssh_config"),
                (AGENTS, lambda data: data.update(agent_host_managed_settings=str(self.outside)), "agent_host_managed_settings")):
            with self.subTest(where=where):
                before = (self.config / name).read_text()
                self.edit(name, change)
                self.refused(where, "inside the configuration")
                (self.config / name).write_text(before)

    def test_a_setting_that_is_not_valid_yaml(self):
        for name in (DNS, SANDBOX, NODES, AGENTS, "metadata/config/private/ldap/directory.yaml",
                     "metadata/config/shared/services.yaml", OPERATORS):
            with self.subTest(name=name):
                before = (self.config / name).read_text()
                (self.config / name).write_text(f"a: 1\nb: '{MARK}\n")
                self.refused("not valid YAML (line")
                (self.config / name).write_text(before)

    def test_a_link_stops_both_checks_before_they_read_it(self):
        (self.config / DNS).unlink()
        (self.config / DNS).symlink_to(self.outside)
        for script in ("validate-config.py", "config_check.py"):
            with self.subTest(script=script):
                self.refused(f"{DNS} is a link that leads out of the configuration", script=script)


class ListTests(Copy):
    def test_a_pin(self):
        (self.config / "hosts/outer.yaml").symlink_to(self.outside)
        for value in (str(self.outside), "../outside.yaml", "hosts/outer.yaml", "hosts/x.tfvars", "docs/x.yaml"):
            with self.subTest(file=value):
                problem = expected_values.check_pin(self.config, {"file": value, "key": [], "value": 1})
                self.assertIsNotNone(problem)
                self.assertNotIn(MARK, problem)

    def test_the_example_names(self):
        (self.tmp / "lab.md").write_text("untouched\n")
        entry = "entries:\n  - {role: Host, example: app01, name: %s}\n"
        for text in ("format: 1\n" + entry % f"{{file: {self.outside}, path: '@0'}}",
                     "format: 1\n" + entry % "{file: ../outside.yaml, path: '@0'}",
                     "format: 1\npage: ../lab.md\n" + entry % "app01",
                     f"format: 1\nexample_lab: {self.outside}\n" + entry % "app01"):
            with self.subTest(text=text):
                (self.config / "hosts/names.yaml").write_text(text)
                lines = []
                code = example_names.main(["write", "hosts/names.yaml", "--root", str(self.config)], out=lines.append, err=lines.append)
                self.assertEqual(code, 2, lines)
                self.assertNotIn(MARK, " ".join(lines))
        self.assertEqual((self.tmp / "lab.md").read_text(), "untouched\n")


if __name__ == "__main__":
    unittest.main()
