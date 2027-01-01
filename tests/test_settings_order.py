"""The more specific setting wins (docs/specifications/data-specification.md#inheritance-and-override-order)."""

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ANSIBLE = ROOT / "orchestration/ansible"
sys.path.insert(0, str(ROOT / "scripts"))
import settings_files  # noqa: E402

SHARED, SCOPE = "metadata/config/shared/defaults/podman.yaml", "metadata/config/private/podman/services.yaml"
GROUPS, HOSTS = "metadata/config/private/groups", "metadata/config/private/hosts"
INVENTORY = {"all": {"vars": {"said_all": "inventory"}, "children": {
    "outer_group": {"children": {"inner_group": {"vars": {"said_group": "inventory"}, "hosts": {"one": None, "two": None}}}},
    "alone": {"hosts": {"three": {"said_host": "inventory"}}}}}}


class Tree(unittest.TestCase):
    def setUp(self):
        self.config = Path(self.enterContext(tempfile.TemporaryDirectory())) / "config"
        self.write("grumpylab-config.yaml", {"example": False})
        self.write("metadata/inventory/private/hosts.yml", INVENTORY)

    def write(self, name, content):
        path = self.config / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(content))


class ProblemTests(Tree):
    def problems(self):
        return settings_files.problems(self.config)

    def test_a_scope_wins_over_the_shared_file_and_that_is_no_problem(self):
        self.write(SHARED, {"podman_size": 1})
        self.write(SCOPE, {"podman_size": 2})
        self.write(f"{GROUPS}/inner_group.yaml", {"podman_size": 3})
        self.write(f"{HOSTS}/one.yaml", {"podman_size": 4, "ansible_port": 2222})
        self.assertEqual(self.problems(), [])

    def test_a_name_in_two_files_of_one_level_is_refused(self):
        self.write(SCOPE, {"podman_size": 2})
        self.write("metadata/config/private/dns-server.yaml", {"podman_size": 2})
        self.assertEqual(len(self.problems()), 1)
        self.assertIn(f"{SCOPE}: podman_size is set in metadata/config/private/dns-server.yaml too", self.problems()[0])

    def test_a_file_without_the_mark_counts_for_nothing(self):
        self.write(SCOPE, {"podman_size": 2})
        self.write("metadata/config/private/github.yaml", {"podman_size": 2, "environment": 1})
        self.assertEqual(self.problems(), [])

    def test_a_word_of_ansibles_own_is_refused(self):
        self.write(SCOPE, {"environment": {}, "ansible_user": "x"})
        self.write(f"{HOSTS}/one.yaml", {"become": True})
        self.assertEqual([re.search(r": (\w+) is a word of Ansible's own", problem)[1] for problem in self.problems()],
                         ["ansible_user", "environment", "become"])

    def test_a_file_that_no_host_would_get_is_refused(self):
        self.write(SHARED, {"podman_size": 1})
        for name in ("one.yaml", "inner_grop.yaml", "all.yaml", "outer_group.yml"):
            self.write(f"{GROUPS}/{name}", {"podman_size": 3})
        self.write(f"{HOSTS}/inner_group.yaml", {"podman_size": 3})
        self.assertEqual([problem.split(":")[0].removeprefix("metadata/config/private/") for problem in self.problems()],
                         ["groups/all.yaml", "groups/inner_grop.yaml", "groups/one.yaml", "groups/outer_group.yml", "hosts/inner_group.yaml"])

    def test_a_name_that_only_a_host_sets_may_be_a_wrong_one(self):
        self.write(SHARED, {"podman_size": 1})
        self.write(f"{HOSTS}/one.yaml", {"podman_sise": 3})
        self.assertIn("podman_sise is in no file for all hosts", self.problems()[0])

    def test_a_file_that_is_no_list_of_names_or_no_yaml_is_said_without_its_text(self):
        self.write(SCOPE, {})
        for text, said in (("- a value\n", "isn't a list of names with values"), ("a: [a value\nb: 1\n", "is not valid YAML"),
                           ("a: 1\n---\nb: a value\n", "is not valid YAML"), ("a: 2026-02-31\n", "is not valid YAML")):
            with self.subTest(text=text):
                (self.config / SCOPE).write_text(text)
                run = subprocess.run([sys.executable, str(ROOT / "scripts/settings_files.py"), "check", str(self.config)], capture_output=True, text=True)
                self.assertEqual(run.returncode, 1)
                self.assertRegex(run.stderr, rf"\Asettings: {re.escape(SCOPE)} {re.escape(said)}( \(line \d\))?\n\Z")

    def test_a_name_that_stands_twice_in_one_file_is_refused(self):
        self.write(SCOPE, {})
        (self.config / SCOPE).write_text("podman_size: 1\nother_one: 2\npodman_size: 3\n")
        self.assertEqual(self.problems(), [f"{SCOPE}: podman_size is there 2 times, and only the last one would count"])

    @unittest.skipUnless(shutil.which("ansible-playbook"), "needs Ansible (run in the toolbox)")
    def test_ansibles_own_list_of_its_words_is_used(self):
        self.assertLessEqual({"become_method", "check_mode", "delegate_to", "no_log"}, settings_files.reserved())
        self.write(SCOPE, {"check_mode": True})
        self.assertIn("check_mode is a word of Ansible's own", self.problems()[0])

    def test_the_tests_own_configuration_has_none(self):
        self.assertEqual(settings_files.problems(ROOT / "tests/config"), [])


@unittest.skipUnless(shutil.which("ansible-playbook"), "needs Ansible (run in the toolbox)")
class OrderTests(Tree):
    """Ansible itself, with the real ansible.cfg: three invented hosts, and nothing is contacted."""

    def ask(self, *names):
        """{host: {name: value}}"""
        shown = " ".join(f"{name}={{{{ {name} | default('none') }}}}" for name in names)
        code, said = self.play(f"SAID {{{{ inventory_hostname }}}} {shown}")
        self.assertEqual(code, 0, said)
        return {host: dict(pair.split("=") for pair in rest.split()) for host, rest in re.findall(r"SAID (\w+) (.*?)'?\n", said)}

    def play(self, message, **environment):
        folder = self.config.parent
        (folder / "play.yml").write_text(yaml.safe_dump([{"hosts": "all", "gather_facts": False, "tasks": [{"ansible.builtin.debug": {"msg": message}}]}]))
        done = subprocess.run(["ansible-playbook", "play.yml"], cwd=folder, capture_output=True, text=True, check=False,
                              env={**os.environ, "ANSIBLE_CONFIG": str(ANSIBLE / "ansible.cfg"), "GRUMPYLAB_CONFIG_DIR": str(self.config),
                                   "ANSIBLE_VARS_ENABLED": "grumpylab_settings", "ANSIBLE_NOCOLOR": "1", **environment})
        return done.returncode, done.stdout + done.stderr

    def test_a_run_never_goes_on_without_the_loader(self):
        """A variable that somebody has exported wins over ansible.cfg. Ansible would only leave the settings out."""
        self.write(SHARED, {"a_shared": "shared"})
        for name, value in (("ANSIBLE_VARS_ENABLED", "host_group_vars"), ("ANSIBLE_VARS_PLUGINS", str(self.config)),
                            ("ANSIBLE_PRECEDENCE", "all_inventory,groups_inventory,all_plugins_inventory,all_plugins_play"),
                            ("ANSIBLE_PRECEDENCE", "all_inventory,all_plugins_inventory,all_plugins_play,groups_inventory")):  # without a group's own file
            with self.subTest(name=name, value=value):
                code, said = self.play("SAID {{ a_shared | default('none') }}", **{name: value})
                self.assertNotEqual(code, 0, said)
                self.assertNotIn("SAID", said)
                self.assertIn(f"Is {name} or ANSIBLE_CONFIG set?", " ".join(said.split()))
        self.write(SCOPE, {"b_scope": "scope"})
        self.assertIn("SAID scope", self.play("SAID {{ b_scope | default('none') }}", GRUMPYLAB_SETTINGS_SCOPE="public")[1])

    def test_each_step_wins_over_the_ones_before_it(self):
        names = ["a_shared", "b_scope", "c_outer", "d_inner", "e_host"]
        steps = [(SHARED, "shared"), (SCOPE, "scope"), (f"{GROUPS}/outer_group.yaml", "outer"), (f"{GROUPS}/inner_group.yaml", "inner"), (f"{HOSTS}/one.yaml", "host")]
        for number, (path, value) in enumerate(steps):
            self.write(path, {name: value for name in names[number:]})
        said = self.ask(*names)
        self.assertEqual(list(said["one"].values()), ["shared", "scope", "outer", "inner", "host"])
        self.assertEqual(list(said["two"].values()), ["shared", "scope", "outer", "inner", "inner"])
        self.assertEqual(list(said["three"].values()), ["shared", "scope", "scope", "scope", "scope"])

    def test_what_the_inventory_says_about_a_group_or_a_host_wins_over_the_shared_settings(self):
        self.write(SHARED, {"said_all": "shared", "said_group": "shared", "said_host": "shared"})
        said = self.ask("said_all", "said_group", "said_host")
        self.assertEqual(said["one"], {"said_all": "shared", "said_group": "inventory", "said_host": "shared"})
        self.assertEqual(said["three"], {"said_all": "shared", "said_group": "shared", "said_host": "inventory"})

    def test_a_missing_file_stops_every_play_while_a_host_needs_it(self):
        for host, stops in (({}, True), ({"sandbox_guest": True}, False)):
            with self.subTest(host=host):
                self.write("metadata/inventory/private/hosts.yml", {"all": {"children": {"outer": {"children": {"podman_hosts": {"hosts": {"one": host}}}}}}})
                code, said = self.play("SAID it")
                self.assertEqual((code != 0, "SAID" not in said, f"{SCOPE} is missing" in " ".join(said.split())), (stops, stops, stops), said)
        self.assertIn(f"{SCOPE} is missing", settings_files.problems(self.config)[0])
        self.write("metadata/inventory/private/hosts.yml", {"all": {"children": {"podman_hosts": {"children": {"inner": None}}, "inner": {"hosts": {"one": {}}}}}})
        self.assertIn(f"{SCOPE} is missing", settings_files.problems(self.config)[0])
        self.assertIn("package-cache.yaml is missing", settings_files.missing(self.config, {"package_cache"}.__contains__)[0])
        self.write(SCOPE, {"podman_pod_services": []})
        self.assertEqual((self.play("SAID it")[0], settings_files.problems(self.config)), (0, []))

    def test_a_file_that_the_configuration_names_has_to_be_there(self):
        sshd = "metadata/config/private/sshd.yaml"
        self.write(sshd, {})
        self.assertIn(f"{sshd} is there, and grumpylab-config.yaml doesn't name it", settings_files.problems(self.config)[0])
        self.write("grumpylab-config.yaml", {"example": False, "files": [sshd]})
        self.assertEqual((self.play("SAID it")[0], settings_files.problems(self.config)), (0, []))
        (self.config / sshd).unlink()
        code, said = self.play("SAID it")
        self.assertEqual((code != 0, "SAID" in said, f"{sshd} is missing, and grumpylab-config.yaml names it" in " ".join(said.split())), (True, False, True), said)
        self.assertIn(f"{sshd} is missing", settings_files.problems(self.config)[0])
        for wrong, words in ((None, "write a list of paths"), (["/etc/hosts"], "is not the path of a file inside"), ([7], "is not the path of a file inside"),
                             (["scripts/x.py"], "is not one of the configuration's files")):
            with self.subTest(files=wrong):
                self.write("grumpylab-config.yaml", {"example": False, "files": wrong})
                self.assertIn(words, settings_files.problems(self.config)[0])

    def test_a_setting_may_name_another_one(self):
        self.write(SHARED, {"base": "shared", "built": "{{ base }}-x"})
        self.write(f"{HOSTS}/one.yaml", {"base": "host"})
        said = self.ask("built")
        self.assertEqual((said["one"]["built"], said["two"]["built"]), ("host-x", "shared-x"))


if __name__ == "__main__":
    unittest.main()
