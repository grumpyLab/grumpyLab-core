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
import proxmox_config  # noqa: E402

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

    def test_the_rules_hold_for_where_a_link_leads(self):
        key = self.config / checkout_paths.RUNTIME / "x.yaml"
        for target in (key, self.config / ".env", self.config / "iac/terraform/environments/private/terraform.tfvars",
                       self.config / "docs/x.yaml"):
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(f"{MARK}: {{type: {MARK}}}\n")
        for name, target, text in (("key.yaml", key, "key folder"), ("env.yaml", self.config / ".env", "must end in .yaml"),
                                   ("vars.yaml", self.config / "iac/terraform/environments/private/terraform.tfvars", "must end in .yaml"),
                                   ("docs.yaml", self.config / "docs/x.yaml", "not one of the configuration's files"),
                                   ("folder/x.yaml", key.parent, "key folder")):
            link = self.config / "hosts" / name.partition("/")[0]
            link.symlink_to(target)
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, text):
                    checkout_paths.named_file(self.config, f"hosts/{name}", (".yaml",))
                self.assertEqual(checkout_paths.outside_links(self.config), [f"hosts/{link.name}"])
                self.edit(DNS, lambda data, name=name: data["zones"][0].update(source=f"hosts/{name}"))
                for script in ("validate-config.py", "config_check.py"):
                    self.refused(f"hosts/{link.name} is a link", script=script)
            link.unlink()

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

    def test_only_ansibles_own_tags_are_named(self):
        """Any other tag is text of the file, which no error shows."""
        for tag, says in (("!vault", "not supported: it uses Ansible's tag !vault (line 2)"), ("!unsafe", "not supported: it uses Ansible's tag !unsafe (line 2)"),
                          (f"!{MARK}", "not valid YAML (line 2)"), (f"!vault{MARK}", "not valid YAML (line 2)")):
            with self.subTest(tag=tag):
                with self.assertRaises(yaml.YAMLError) as caught:
                    yaml.safe_load(f"a: 1\nb: {tag} {MARK}\n")
                said = checkout_paths.yaml_problem(caught.exception)
                self.assertTrue(said.startswith(says), said)
                self.assertNotIn(MARK, said)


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
        self.refused(f"{zone} is not valid YAML (line")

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
                     "metadata/config/shared/services.yaml", OPERATORS, "metadata/config/private/agent-access.yaml",
                     "metadata/inventory/private/hosts.yml"):
            with self.subTest(name=name):
                before = (self.config / name).read_text()
                (self.config / name).write_text(f"a: 1\nb: '{MARK}\n")
                for script in ("validate-config.py", "config_check.py"):
                    self.refused(f"{name} is not valid YAML (line", script=script)
                if name == OPERATORS:  # config-check's second step, also when it runs alone
                    self.refused("not valid YAML (line", script="operators_config.py")
                (self.config / name).write_text(before)

    def test_a_setting_with_one_of_ansibles_tags_is_not_called_a_mistake(self):
        """The vault text is invented and decrypts to nothing."""
        name = "metadata/config/shared/services.yaml"
        before = (self.config / name).read_text()
        for tag, value, advice in (("!vault", f"|\n  $ANSIBLE_VAULT;1.1;AES256\n  {MARK}\n", "a secret belongs in the secrets store"),
                                   ("!unsafe", f'"{MARK} {{{{ not a template }}}}"\n', "write the value without it")):
            (self.config / name).write_text(f"{before}\ninvented_setting: {tag} {value}")
            line = len(before.splitlines()) + 2
            for script in ("validate-config.py", "config_check.py"):
                with self.subTest(tag=tag, script=script):
                    self.refused(f"{name} is not supported: it uses Ansible's tag {tag} (line {line}), which only Ansible can read; {advice}", script=script)
                    self.assertNotIn("not valid YAML", self.run_check(script)[1])

    def test_a_link_stops_both_checks_before_they_read_it(self):
        (self.config / DNS).unlink()
        (self.config / DNS).symlink_to(self.outside)
        for script in ("validate-config.py", "config_check.py"):
            with self.subTest(script=script):
                self.refused(f"{DNS} is a link that doesn't lead to one of the configuration's files", script=script)

    def test_the_playbook_of_a_derived_image(self):
        config = proxmox_config.Config(ROOT, self.config)
        [image] = [image for image in config.images().values() if image.get("base")][:1]
        self.assertTrue(config.build_playbook(image).is_file())
        for value in (str(self.outside), "../outside.yaml", "scripts/pve-template"):
            with self.subTest(value=value):
                image["build_playbook"] = value
                self.assertRaisesRegex(proxmox_config.ConfigError, "build_playbook", config.build_playbook, image)
                self.assertTrue(any("build_playbook" in error for error in config.validate()[0]))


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
