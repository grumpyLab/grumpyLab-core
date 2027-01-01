"""Playbooks and roles find their configuration through one lookup.

The grumpylab_path lookup and the grumpylab_config inventory plugin in
orchestration/ansible/plugins resolve paths with scripts/checkout_paths.py, so
GRUMPYLAB_CONFIG_DIR decides where the configuration is
(docs/specifications/data-specification.md#configuration-tree).
"""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
ANSIBLE = ROOT / "orchestration/ansible"
import configuration  # noqa: E402  (the configuration the tests are given)
PLAYBOOKS = ANSIBLE / "playbooks"
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ANSIBLE / "plugins"))

from checkout_paths import CONFIG_PATHS, MARKER  # noqa: E402
import env_set  # noqa: E402
import settings_files  # noqa: E402

try:
    from ansible import context
    from ansible.errors import AnsibleError
    from ansible.module_utils.common.collections import ImmutableDict
    import grumpylab_paths
except ImportError:  # the host's Python; the toolbox has Ansible
    grumpylab_paths = None

HAS_ANSIBLE = grumpylab_paths is not None and shutil.which("ansible-playbook") is not None

# Fixed paths that would tie a playbook or role to this checkout's layout.
FIXED = [
    (re.compile(r"\.\./"), "a path that climbs out of the folder"),
    (re.compile(r"\brole_path\b"), "role_path: a role is given its paths"),
    (re.compile(r"\binventory_dir\b"), "inventory_dir"),
    # Allowed is one form only: the program, run on a host for what its containers mount (validate-podman-services.yml).
    (re.compile(r"(?<!')\brealpath\b|'realpath(?!', '--canonicalize-missing', '--'\])"), "realpath on a repository path"),
    (re.compile(r"\bplaybook_dir\b(?!\s*~\s*'/files/)"), "playbook_dir outside the playbook's own files/"),
    (re.compile(r"grumpylab_path', *'secrets\b"), "the core's side for a secret: take folder='keys'"),
]
# A configuration path that is read, not only named in a message.
READS = re.compile(r"^\s*(-\s+|file:\s*|src:\s*)['\"]?(" + "|".join(re.escape(p) for p in CONFIG_PATHS) + r")/")


def yaml_files():
    for folder in (PLAYBOOKS, ANSIBLE / "roles"):
        yield from sorted(p for p in folder.rglob("*") if p.suffix in (".yml", ".yaml", ".j2") and p.is_file())


def code_lines(path: Path):
    for number, line in enumerate(path.read_text().splitlines(), 1):
        if not line.lstrip().startswith("#"):
            yield number, line


def mark(folder: Path, example: bool) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / MARKER).write_text(f"example: {'true' if example else 'false'}\n")
    return folder


def copy_configuration(target: Path) -> Path:
    """The configuration given, in a separate folder; never the Terraform roots.

    This checkout's own: the configuration files Git knows. In a core alone: its test data.
    """
    if not configuration.OWN:
        shutil.copytree(configuration.TEST_DATA, target, ignore=shutil.ignore_patterns("iac", MARKER))
        return mark(target, example=False)
    prefixes = [p for p in CONFIG_PATHS if p not in (MARKER, "iac/terraform/environments")]
    listed = subprocess.run(["git", "-c", f"safe.directory={ROOT}", "ls-files", "-z", "--", *prefixes],
                            cwd=ROOT, capture_output=True, text=True, check=True).stdout
    for name in filter(None, listed.split("\0")):
        (target / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, target / name)
    return mark(target, example=False)


class NoFixedPathTests(unittest.TestCase):
    def test_no_playbook_or_role_has_a_fixed_path(self):
        found = []
        for path in yaml_files():
            for number, line in code_lines(path):
                found += [f"{path.relative_to(ROOT)}:{number}: {why}" for pattern, why in FIXED if pattern.search(line)]
                if READS.search(line) and "grumpylab_path" not in line:
                    found.append(f"{path.relative_to(ROOT)}:{number}: a configuration path without the lookup")
        self.assertEqual(found, [])

    def test_which_realpath_is_refused(self):
        [pattern] = [pattern for pattern, why in FIXED if why.startswith("realpath")]
        for line in ("x: \"{{ files | map('realpath') | list }}\"", "x: \"{{ lookup('pipe', 'realpath roles/x') }}\"", "argv: ['realpath', 'metadata/x']", "x: \"{{ path | realpath }}\"",
                     "argv: [realpath, metadata/x]", "cmd: realpath metadata/x", "argv: ['realpath', '--canonicalize-missing', 'metadata/x']"):
            self.assertRegex(line, pattern)
        self.assertNotRegex("argv: \"{{ ['realpath', '--canonicalize-missing', '--'] + _sources }}\"", pattern)

    def test_a_playbook_looks_up_a_file_and_not_its_folder(self):
        """The lookup judges where a path leads; a name added to a folder afterwards would go past it."""
        found = []
        for path in yaml_files():
            for number, line in code_lines(path):
                for term in re.findall(r"grumpylab_path', *'([^']+)'\)", line):
                    if any(term == p or term.startswith(f"{p}/") or p.startswith(f"{term}/") for p in CONFIG_PATHS) and not (Path(term).suffix or term.endswith("/known_hosts")):
                        found.append(f"{path.relative_to(ROOT)}:{number}: {term}")
        self.assertEqual(found, [])

    def test_every_vars_file_goes_through_the_lookup(self):
        found = []
        for path in sorted(PLAYBOOKS.rglob("*.yml")):
            inside = False
            for number, line in code_lines(path):
                if re.match(r"^\s*vars_files:", line):
                    inside, indent = True, len(line) - len(line.lstrip())
                elif inside and line.strip() and len(line) - len(line.lstrip()) <= indent:
                    inside = False
                if inside and line.lstrip().startswith("- ") and "lookup('grumpylab_path'" not in line:
                    found.append(f"{path.relative_to(ROOT)}:{number}")
        self.assertEqual(found, [])

    def test_no_playbook_or_role_loads_a_settings_file(self):
        """The vars plugin gives them (ansible-specification.md#settings). The ones that are still looked up go with grumpyLab-core#36."""
        left = {f"metadata/config/{name}.yaml" for name in ("shared/defaults/agent-access", "private/agent-access", "private/package-cache", "private/dns-server")}
        named, loaded = set(), []
        for path in yaml_files():
            text = "\n".join(line for _, line in code_lines(path))
            named |= {name for name in re.findall(r"grumpylab_path', *'([^']+)'", text) if any(regex.match(name) for regex in settings_files.patterns())}
            loaded += [f"{path.relative_to(ROOT)}: {name}" for block in re.findall(r"vars_files:\n((?:\s+- .*\n?)+)|include_vars:(.*(?:\n\s+file:.*)?)", text)
                       for name in re.findall(r"metadata/config/[^']+", "".join(block))]
        self.assertEqual((loaded, named), ([], left))

    def test_ansible_cfg_names_no_configuration_path(self):
        text = (ANSIBLE / "ansible.cfg").read_text()
        self.assertIn("inventory = inventory.yml", text)
        self.assertIn("any_unparsed_is_failed = True", text)
        self.assertNotIn("metadata/", text)


@unittest.skipUnless(HAS_ANSIBLE, "needs Ansible (run in the toolbox)")
class LookupTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name).resolve()

    def lookup(self, *terms, offline=False, **kwargs):
        from ansible.plugins.loader import lookup_loader
        lookup_loader.add_directory(str(ANSIBLE / "plugins/lookup"))
        plugin = lookup_loader.get("grumpylab_path")
        # This process has the tests' own settings, without the loader; that a run stops then is for test_settings_order.py.
        with mock.patch.object(context, "CLIARGS", ImmutableDict(syntax=offline)), mock.patch.object(grumpylab_paths, "require_loader"):
            return plugin.run(list(terms), variables={}, **kwargs)

    @configuration.own_checkout
    def test_unset_is_this_checkout(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("GRUMPYLAB_CONFIG_DIR", None)
            self.assertEqual(self.lookup("metadata/config/private/agent-sandbox.yaml", "scripts/agent-guard"),
                             [str(ROOT / "metadata/config/private/agent-sandbox.yaml"), str(ROOT / "scripts/agent-guard")])
            self.assertEqual(self.lookup(folder="core"), [str(ROOT)])
            self.assertEqual(self.lookup(folder="config"), [str(ROOT)])

    def test_a_separate_folder_takes_the_configuration_side_only(self):
        config = mark(self.tmp / "config", example=False)
        with mock.patch.dict(os.environ, {"GRUMPYLAB_CONFIG_DIR": str(config)}):
            self.assertEqual(self.lookup("hosts/agents/agent-vms.yaml", "services/containers/podman/quadlets"),
                             [str(config / "hosts/agents/agent-vms.yaml"),
                              str(ROOT / "services/containers/podman/quadlets")])
            self.assertEqual(self.lookup(folder="config"), [str(config)])

    def test_a_new_proxmox_tokens_file_has_one_folder(self):
        config = mark(self.tmp / "config", example=False)
        with mock.patch.dict(os.environ, {"GRUMPYLAB_CONFIG_DIR": str(config)}):
            from test_sandbox_rebuild import REBUILD
            written = Path(self.lookup(folder="keys")[0]) / "proxmox-tokens"
            self.assertEqual(env_set.parse_args(["from-token", "--identity", "agent", "sandbox"]).token_dir, written)
            self.assertEqual({name for step in REBUILD.steps() for name in (step.only_if, step.not_if) if name}, {str(written / "sandbox-agent.json")})
        self.assertTrue(written.is_relative_to(config))
        for name in ("bootstrap-proxmox-access", "converge-sandbox-host"):
            self.assertEqual((PLAYBOOKS / f"{name}.yml").read_text().count(": \"{{ lookup('grumpylab_path', folder='keys') }}/proxmox-tokens\""), 2, name)

    def test_wrong_relative_and_empty_values_stop(self):
        (self.tmp / "plain").mkdir()
        for value, reason in ((str(self.tmp / "missing"), "is not a folder"), ("config", "is relative"),
                              ("", "set but empty"), (str(self.tmp / "plain"), f"has no {MARKER}")):
            with self.subTest(value=value), mock.patch.dict(os.environ, {"GRUMPYLAB_CONFIG_DIR": value}):
                with self.assertRaisesRegex(AnsibleError, reason):
                    self.lookup("metadata/config/private/agent-sandbox.yaml")

    def test_an_example_reaches_no_host(self):
        example = mark(self.tmp / "example", example=True)
        with mock.patch.dict(os.environ, {"GRUMPYLAB_CONFIG_DIR": str(example)}):
            with self.assertRaisesRegex(AnsibleError, "is an example"):
                self.lookup("metadata/config/private/agent-sandbox.yaml")
            self.assertEqual(self.lookup("hosts/a.yaml", offline=True), [str(example / "hosts/a.yaml")])

    def test_a_path_outside_or_across_both_sides_is_refused(self):
        for term in ("../x", "/etc/hosts", "metadata"):
            with self.subTest(term=term), self.assertRaises(AnsibleError):
                self.lookup(term)
        with self.assertRaisesRegex(AnsibleError, "not both"):
            self.lookup("hosts/a.yaml", folder="core")

    def test_a_link_leads_to_one_of_the_configurations_files_or_is_refused(self):
        config = mark(self.tmp / "config", example=False)
        for name in ("hosts/real.yaml", "hosts/notes.txt", "metadata/config/private/ca/one.pem", "secrets/runtime/key.yaml", "other.yaml"):
            (config / name).parent.mkdir(parents=True, exist_ok=True)
            (config / name).write_text("INVENTED: 1\n")
        (self.tmp / "away.yaml").write_text("INVENTED: 1\n")
        for name, target in (("good.yaml", "real.yaml"), ("twice.yaml", "good.yaml"), ("away.yaml", self.tmp / "away.yaml"), ("away2.yaml", "away.yaml"),
                             ("key.yaml", "../secrets/runtime/key.yaml"), ("top.yaml", "../other.yaml"), ("ending.yaml", "notes.txt"), ("folder", self.tmp)):
            (config / "hosts" / name).symlink_to(target)
        (config / "metadata/config/private/linked").symlink_to("ca")
        with mock.patch.dict(os.environ, {"GRUMPYLAB_CONFIG_DIR": str(config)}):
            for name in ("hosts/real.yaml", "hosts/good.yaml", "hosts/twice.yaml", "hosts/not-there.yaml", "metadata/config/private/linked/one.pem",
                         "metadata/config/private/ca/"):
                self.assertEqual(self.lookup(name), [str(config / name)])
            for name in ("away.yaml", "away2.yaml", "key.yaml", "top.yaml", "ending.yaml", "folder/away.yaml"):
                with self.subTest(name=name), self.assertRaisesRegex(AnsibleError, f"hosts/{name} is a link that doesn't lead to one of the "):
                    self.lookup(f"hosts/{name}")

    def test_a_configuration_whose_own_folder_is_a_link_is_used(self):
        config = mark(self.tmp / "config", example=False)
        (self.tmp / "linked").symlink_to(config)
        with mock.patch.dict(os.environ, {"GRUMPYLAB_CONFIG_DIR": str(self.tmp / "linked")}):
            self.assertEqual(len(self.lookup("hosts/a.yaml", "metadata/config")), 2)


@unittest.skipUnless(HAS_ANSIBLE, "needs Ansible (run in the toolbox)")
class AnsibleRunTests(unittest.TestCase):
    """ansible-playbook --syntax-check and ansible-inventory; neither contacts a host."""

    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.separate = copy_configuration(Path(cls.directory.name).resolve() / "separate")

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def run_ansible(self, argv, config=None):
        env = {key: value for key, value in os.environ.items() if key != "GRUMPYLAB_CONFIG_DIR"}
        env["ANSIBLE_CONFIG"] = str(ANSIBLE / "ansible.cfg")
        env["ANSIBLE_VARS_ENABLED"] = "grumpylab_settings"
        if config is not None:
            env["GRUMPYLAB_CONFIG_DIR"] = str(config)
        return subprocess.run(argv, cwd=ROOT, env=env, capture_output=True, text=True, check=False)

    def inventory(self, source="orchestration/ansible/inventory.yml", config=None):
        result = self.run_ansible(["ansible-inventory", "-i", source, "--list"], config)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    @configuration.own_checkout
    def test_the_inventory_is_the_same_as_before(self):
        before = self.inventory("metadata/inventory/private/hosts.yml")
        self.assertEqual(self.inventory(), before)
        self.assertEqual(self.inventory(config=self.separate), before)
        # ansible.cfg's default is the same file.
        result = self.run_ansible(["ansible-inventory", "--list"])
        self.assertEqual(json.loads(result.stdout), before, result.stderr)

    def test_a_wrong_value_stops_the_inventory(self):
        result = self.run_ansible(["ansible-inventory", "--list"], Path("/nonexistent/config"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("is not a folder", result.stdout + result.stderr)

    def test_every_playbook_passes_the_syntax_check_with_a_separate_configuration(self):
        playbooks = [str(p) for p in sorted(PLAYBOOKS.glob("*.yml"))]
        argv = ["ansible-playbook", "-i", "orchestration/ansible/inventory.yml", "--syntax-check", *playbooks]
        for config in ((None,) if configuration.OWN else ()) + (self.separate,):
            with self.subTest(config=config):
                result = self.run_ansible(argv, config)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @configuration.own_checkout
    def test_the_syntax_check_reads_the_separate_folder(self):
        # A playbook with fixed hosts, whose vars_files the syntax check loads: Ansible's
        # warnings about their keys name the file each value came from.
        argv = ["ansible-playbook", "-i", "orchestration/ansible/inventory.yml", "--syntax-check",
                str(PLAYBOOKS / "configure-synology.yml")]
        here, there = self.run_ansible(argv), self.run_ansible(argv, self.separate)
        self.assertEqual((here.returncode, there.returncode), (0, 0), here.stderr + there.stderr)
        self.assertIn(f"Origin: {ROOT}/hosts/", here.stdout + here.stderr)
        self.assertIn(f"Origin: {self.separate}/hosts/", there.stdout + there.stderr)
        self.assertNotIn(f"Origin: {ROOT}/hosts/", there.stdout + there.stderr)

class MakefileTests(unittest.TestCase):
    """PRIVATE_INVENTORY and AGENT_KNOWN_HOSTS follow the configuration tree."""

    def print_vars(self, **extra):
        with tempfile.TemporaryDirectory() as tmp:
            extra_mk = Path(tmp) / "print.mk"
            extra_mk.write_text("print-ansible:\n\t@echo '$(PRIVATE_INVENTORY)'\n\t@echo '$(abspath $(AGENT_KNOWN_HOSTS))'\n")
            env = {**configuration.tested_core(Path(extra.get("GRUMPYLAB_CONFIG_DIR", ROOT))),
                   "HOME": "/nonexistent", "GRUMPYLAB_TOOLBOX": "1", **extra}
            result = subprocess.run(["make", "--no-print-directory", "-f", "Makefile", "-f", str(extra_mk),
                                     "print-ansible"], cwd=ROOT, env=env, capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.split()

    @configuration.own_checkout
    def test_unset_gives_the_same_files_as_before(self):
        self.assertEqual(self.print_vars(), ["orchestration/ansible/inventory.yml",
                                             str(ROOT / "metadata/config/private/ssh/known_hosts")])

    def test_a_separate_configuration_gives_its_known_hosts(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = mark(Path(tmp).resolve() / "config", example=False)
            self.assertEqual(self.print_vars(GRUMPYLAB_CONFIG_DIR=str(config))[1],
                             str(config / "metadata/config/private/ssh/known_hosts"))


if __name__ == "__main__":
    unittest.main()
