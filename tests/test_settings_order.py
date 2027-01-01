"""The more specific setting wins (docs/specifications/data-specification.md#inheritance-and-override-order), and what a switch would change."""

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
import settings_compare  # noqa: E402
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
        """As it will be once the plugin is enabled."""
        return settings_files.problems(self.config, plugin=True)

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

    def test_a_groups_or_hosts_own_file_is_refused_in_each_scope_while_nobody_reads_it(self):
        self.write(SHARED, {"podman_size": 1})
        paths = [f"metadata/config/{scope}/{kind}/x.yaml" for scope in ("private", "public", "hybrid") for kind in ("groups", "hosts")]
        for path in paths:
            self.write(path, {"podman_size": 2})
        self.assertFalse(settings_files.enabled())
        self.assertEqual([problem.split(": nobody reads")[0] for problem in settings_files.problems(self.config)], paths)

    @unittest.skipUnless(shutil.which("ansible-playbook"), "needs Ansible (run in the toolbox)")
    def test_ansibles_own_list_of_its_words_is_used(self):
        self.assertLessEqual({"become_method", "check_mode", "delegate_to", "no_log"}, settings_files.reserved())
        self.write(SCOPE, {"check_mode": True})
        self.assertIn("check_mode is a word of Ansible's own", self.problems()[0])

    def test_the_tests_own_configuration_has_none(self):
        self.assertEqual(settings_files.problems(ROOT / "tests/config"), [])


class MarkTests(unittest.TestCase):
    def test_every_settings_file_that_a_playbook_loads_is_marked(self):
        marked, loaded = settings_files.patterns(), set()
        for path in (ANSIBLE / "playbooks").rglob("*.yml"):
            text = path.read_text()
            for block in re.findall(r"vars_files:\n((?:\s+(?:- |#).*\n)+)", text) + re.findall(r"include_vars:(.*(?:\n\s+file:.*)?)", text):
                loaded |= {name for name in re.findall(r"grumpylab_path', '([^']+)'", block) if name.startswith("metadata/config/")}
        self.assertGreater(len(loaded), 10)
        self.assertEqual({name for name in loaded if not any(regex.match(name) for regex in marked)}, set())

    def test_the_plugin_is_not_enabled_while_playbooks_load_the_same_files(self):
        """vars_files win over a plugin, so with both a host's own value would still be lost, and nobody would see why."""
        self.assertNotIn("grumpylab_settings", (ANSIBLE / "ansible.cfg").read_text())


@unittest.skipUnless(shutil.which("ansible-playbook"), "needs Ansible (run in the toolbox)")
class OrderTests(Tree):
    """Ansible itself, with the plugin enabled: three invented hosts, and nothing is contacted."""

    def ask(self, *names, enabled=True):
        """{host: {name: value}}"""
        folder = self.config.parent
        (folder / "ansible.cfg").write_text(
            f"[defaults]\ninventory = {ANSIBLE}/inventory.yml\ninventory_plugins = {ANSIBLE}/plugins/inventory\nlookup_plugins = {ANSIBLE}/plugins/lookup\n"
            f"vars_plugins = {ANSIBLE}/plugins/vars\nprecedence = {settings_files.PRECEDENCE}\ncallback_result_format = yaml\n"
            + ("vars_plugins_enabled = grumpylab_settings\n" if enabled else "") + "[inventory]\nenable_plugins = grumpylab_config\n")
        shown = " ".join(f"{name}={{{{ {name} | default('none') }}}}" for name in names)
        (folder / "play.yml").write_text(yaml.safe_dump([{"hosts": "all", "gather_facts": False, "tasks": [
            {"ansible.builtin.debug": {"msg": f"SAID {{{{ inventory_hostname }}}} {shown}"}}]}]))
        done = subprocess.run(["ansible-playbook", "play.yml"], cwd=folder, capture_output=True, text=True, check=False,
                              env={**os.environ, "ANSIBLE_CONFIG": str(folder / "ansible.cfg"), "GRUMPYLAB_CONFIG_DIR": str(self.config), "ANSIBLE_NOCOLOR": "1"})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return {host: dict(pair.split("=") for pair in rest.split()) for host, rest in re.findall(r"SAID (\w+) (.*?)'?\n", done.stdout)}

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

    def test_a_setting_may_name_another_one(self):
        self.write(SHARED, {"base": "shared", "built": "{{ base }}-x"})
        self.write(f"{HOSTS}/one.yaml", {"base": "host"})
        said = self.ask("built")
        self.assertEqual((said["one"]["built"], said["two"]["built"]), ("host-x", "shared-x"))

    def test_it_does_nothing_where_it_is_not_enabled(self):
        self.write(SHARED, {"a_shared": "shared"})
        self.assertEqual(self.ask("a_shared", enabled=False)["one"], {"a_shared": "none"})


class CompareTests(unittest.TestCase):
    def test_only_a_variable_counts_as_used(self):
        text = "a: '{{ used + other.attribute }}'\nb: \"{{ lookup('x', 'metadata/config/shared/defaults/podman.yaml') }}\"\nwhen: bare is defined\nkey: 1\n"
        text += "fail_msg: Name it in told\nmsg: \"{{ 'told (told)' ~ [1] }}{% for made in used %}{{ made }}{% endfor %}\"\n"
        role = {"ansible.builtin.include_role": {"name": "x"}, "vars": {"given": "{{ used }}"}, "when": "given"}
        passed = set()
        self.assertEqual(settings_compare.in_tasks([yaml.safe_load(text), role], passed) - {"lookup", "is", "defined", "in", "for", "endfor"}, {"used", "other", "bare", "given"})
        self.assertEqual(passed, {"given"})  # what a role is given by name wins over every setting

    def test_each_kind_of_change_is_named_with_its_hosts(self):
        play = {"playbook": "p.yml", "number": 1, "play": "P", "source": str(ANSIBLE / "playbooks/none.yml"), "text": "when: seen\n", "roles": []}
        before = [{**play, "hosts": {"one": {"same": "1", "other": "1", "gone": "1"}, "two": {"same": "1", "other": "1"}}}]
        after = [{**play, "hosts": {"one": {"same": "1", "other": "2", "seen": "1", "unseen": "1"}, "two": {"same": "1", "other": "2"}}}]
        self.assertEqual(settings_compare.compare(before, after), [
            "APPEARS: p.yml, play 1 (P): seen, on one", "CHANGES: p.yml, play 1 (P): other, on one, two", "GOES: p.yml, play 1 (P): gone, on one"])
        self.assertEqual(settings_compare.compare(before, before), [])

    @unittest.skipUnless(shutil.which("ansible-playbook"), "needs Ansible (run in the toolbox)")
    def test_an_invented_playbook_shows_what_it_uses_without_loading_it(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        task = [{"ansible.builtin.debug": {"msg": "{{ podman_container_ports }} {{ zones | default([]) }}"}}]
        loads = ["{{ lookup('grumpylab_path', 'metadata/config/private/podman/services.yaml') }}"]
        (folder / "invented.yml").write_text(yaml.safe_dump([
            {"name": "Loads one of two", "hosts": "podman_hosts", "vars_files": loads, "tasks": task},
            {"name": "Has a value of its own", "hosts": "podman_hosts", "vars": {"podman_container_ports": []}, "vars_files": loads, "tasks": []},
            {"name": "Uses nothing", "hosts": "podman_hosts", "tasks": []}]))
        done = subprocess.run([sys.executable, str(ROOT / "scripts/settings_compare.py"), str(folder / "invented.yml")], capture_output=True, text=True,
                              check=False, env={**os.environ, "GRUMPYLAB_CONFIG_DIR": str(ROOT / "tests/config")})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([line.split("invented.yml, ")[-1] for line in done.stdout.splitlines()], [
            "play 1 (Loads one of two): zones, on app01", "play 2 (Has a value of its own): podman_container_ports, on app01",
            "settings-compare: 1 playbooks; 1 APPEARS, 1 CHANGES"])


if __name__ == "__main__":
    unittest.main()
