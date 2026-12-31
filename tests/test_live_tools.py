"""Every tool that reaches a live system refuses an example configuration (docs/specifications/technical-specification.md, core#446).

The refusal itself is `require_live` in scripts/checkout_paths.py, which has its own tests. Here every program under
scripts/ is read, not started: from its start, through the functions it uses, to that refusal. One that never gets there
has to be in WITHOUT, with the reason. So a new tool is in the test by itself, and a tool that loses its refusal fails it.
"""

import ast
from functools import cache
import os
from pathlib import Path
import re
import subprocess
import unittest

import configuration

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
GATE = "require_live"
SHELL_GATE = re.compile(r"^[^#\n]*(grumpylab_live_config_dir|live-config-dir)", re.M)

READS_FILES = "reads or writes files on this machine only"
ON_THE_HOST = "runs on the host it changes, and is given no configuration"
MAKE = "starts make targets only, and make refuses the example before each of them"
PUBLIC = "asks public servers of others, without a login; no system of an installation"
# Tools that never get to the refusal, and why that is right.
WITHOUT = {
    "address_plan.py": READS_FILES,
    "pod_layout_config.py": READS_FILES,
    "storage_config.py": READS_FILES,
    "agent-access-sudo-grant.sh": ON_THE_HOST,
    "agent-guard": "judges a command as text and starts none of them",
    "agent-jump": "is started by ssh alone, with the settings of agent-ssh or ssh_env, which refuse",
    "agent-key-expiry": READS_FILES,
    "agent_access_config.py": READS_FILES,
    "agent_secrets.py": ON_THE_HOST,
    "ansible_login_keys.py": READS_FILES,
    "root_keys_config.py": READS_FILES,
    "bootstrap-agent-jump-host.sh": ON_THE_HOST,
    "bootstrap.sh": "looks at what is installed on this machine",
    "bootstrap_levels.py": READS_FILES,
    "certificates-run": MAKE,
    "certificates_store.py": READS_FILES,
    "checkout_paths.py": "is the refusal",
    "command_token.py": "asks GitHub with the coordinator's App key, which an example doesn't have",
    "commit_identity.py": READS_FILES,
    "config_check.py": READS_FILES,
    "coordinator-bin/gh": "asks GitHub with the coordinator's App token, which an example doesn't have",
    "coordinator-bin/git-credential-grumpylab-coordinator": "gives Git the coordinator's App token, which an example doesn't have",
    "coordinator_github.py": "asks GitHub with the coordinator's App key, which an example doesn't have",
    "dns_server_config.py": READS_FILES,
    "example_names.py": READS_FILES,
    "expected_values.py": READS_FILES,
    "foundation_converge.py": MAKE,
    "get-started": PUBLIC,
    "import-bind-zone.py": READS_FILES,
    "ldap-live-summary": ON_THE_HOST,
    "linux_versions.py": PUBLIC,
    "loop-metrics.py": "asks GitHub for the repository of this checkout, not for one that a configuration names",
    "make-env-shell": "is make's shell, and make refuses the example before a recipe",
    "operator_env.py": READS_FILES,
    "operators_config.py": READS_FILES,
    "opnsense_seed.py": ON_THE_HOST,
    "pending-prompt": READS_FILES,
    "pinned_images.py": PUBLIC,
    "publication_check.py": "its part that asks GitHub has a target of its own, and make refuses the example there",
    "pve-backup-jobs": "compares two texts that it is given",
    "recovery-bundles": PUBLIC,
    "sandbox-rebuild": MAKE,
    "secrets-manager-env.py": "is started by make's shell alone, and make refuses the example before a recipe",
    "secrets_check.py": "is make secrets-check, and make refuses the example",
    "seed-agent-root-key.sh": "is given its hosts and its key as arguments, not a configuration",
    "session-title": READS_FILES,
    "settings_compare.py": "asks Ansible for variables as a syntax check does, and contacts no host",
    "settings_files.py": READS_FILES,
    "synology-ansible-login": ON_THE_HOST,
    "toolbox": "starts a command in the toolbox, which refuses for itself",
    "toolbox-up": "makes the toolbox on this machine, and a core alone needs it too",
    "validate-config.py": READS_FILES,
    "whole_tree.py": "starts a check for the toolbox, and the check refuses for itself",
}
# The files that call the refusal themselves. Some have a second way to it, so losing the first would show nowhere else.
CALLS_IT = {
    "agent-access-sudo", "agent-host-status", "automation_host_key_read.py", "dns_serials.py", "dns_update_key.py", "env_set.py", "github_check.py", "github_steps.py",
    "held_change.py",
    "node-first-login", "platform_preflight.py", "private-tf", "proxmox-patch-apply", "proxmox_config.py", "push-secrets-manager.py",
    "sandbox-host-tf", "sandbox-patch-trial", "vm_replace_plan.py", "work_next.py", "work_ticket.py",
}


def calls_it(name):
    text = (SCRIPTS / name).read_text()
    return (name.endswith(".py") or "python" in text.split("\n", 1)[0]) and any(
        isinstance(node, ast.Call) and GATE in (getattr(node.func, "id", None), getattr(node.func, "attr", None)) for node in ast.walk(source(name)))


def programs():
    """Everything under scripts/ that can be started, by its path there."""
    for path in sorted(SCRIPTS.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
            text = path.read_text()
            if text.startswith("#!") or re.search(r"^if __name__ == .__main__.:", text, re.M):
                yield path.relative_to(SCRIPTS).as_posix()


@cache
def source(name):
    return ast.parse((SCRIPTS / name).read_text())


@cache
def parts(name):
    """A file's functions, classes and own names, what it imports (as -> (file, name or None)), and its own statements."""
    defined, imports, statements = {}, {}, []
    for node in ast.walk(source(name)):
        if isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                imports[alias.asname or alias.name] = (f"{node.module}.py", alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                imports[alias.asname or alias.name] = (f"{alias.name}.py", None)
    for node in source(name).body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            defined[node.name] = node
        elif not isinstance(node, (ast.Import, ast.ImportFrom)):
            statements.append(node)
            for target in getattr(node, "targets", [getattr(node, "target", None)]):
                if isinstance(target, ast.Name):
                    defined.setdefault(target.id, node)  # a table of functions, for example
    return defined, imports, statements


def used(node):
    """The names that a piece of code uses: `f`, and `module.f` as a pair."""
    for child in ast.walk(node):
        if isinstance(child, ast.Attribute) and isinstance(child.value, ast.Name):
            yield child.value.id, child.attr
        elif isinstance(child, ast.Name):
            yield child.id, None
        elif isinstance(child, ast.Constant) and isinstance(child.value, str) and re.fullmatch(r"(\S*/)?scripts/agent-ssh", child.value):
            yield "agent-ssh", None


def refuses(name):
    """Whether a program gets to the refusal: from its own statements, through everything it uses."""
    text = (SCRIPTS / name).read_text()
    if "python" not in text.split("\n", 1)[0] and not name.endswith(".py"):
        return bool(SHELL_GATE.search(text))
    seen, todo = set(), [(name, None)]
    while todo:
        where = todo.pop()
        if where in seen:
            continue
        seen.add(where)
        file, wanted = where
        defined, imports, statements = parts(file)
        for node in statements if wanted is None else [defined[wanted]]:
            for first, second in used(node):
                if first == "agent-ssh":
                    if refuses("agent-ssh"):
                        return True
                elif first in defined and first != wanted:
                    todo.append((file, first))
                elif first in imports:
                    other, imported = imports[first]
                    target = imported or second
                    if target == GATE and other == "checkout_paths.py":
                        return True
                    if (SCRIPTS / other).is_file() and other != "checkout_paths.py" and target in parts(other)[0]:
                        todo.append((other, target))
    return False


class Tools(unittest.TestCase):
    def test_each_tool_refuses_the_example_or_says_why_not(self):
        found = {name: refuses(name) for name in programs()}
        self.assertGreater(sum(found.values()), 20)
        missing = sorted(name for name, refusing in found.items() if not refusing and name not in WITHOUT)
        self.assertEqual(missing, [], "never gets to require_live (scripts/checkout_paths.py): add it, or the reason to WITHOUT")
        self.assertEqual(sorted(name for name in WITHOUT if name not in found or found[name]), [], "in WITHOUT, but refuses or is gone")

    def test_no_file_lost_its_own_call(self):
        files = {path.name for path in SCRIPTS.iterdir() if path.is_file() and path.name != "checkout_paths.py"}
        self.assertEqual({name for name in files if calls_it(name)}, CALLS_IT, "a new one belongs in CALLS_IT; one that is gone from its file must come back")

    def test_each_shared_way_to_a_host_refuses_by_itself(self):
        """A tool can use more than one of them, so the test above doesn't see it when one loses its refusal."""
        defined = parts("proxmox_config.py")[0]
        for name in ("node_api", "api_for", "ssh_env"):
            self.assertIn((GATE, None), set(used(defined[name])), name)

    def test_the_reader_sees_through_files(self):
        self.assertTrue(refuses("pve-read"))  # pve_read.py, then proxmox_config.py
        self.assertTrue(refuses("agent-ssh"))  # a shell script
        self.assertFalse(refuses("config_check.py"))


class Make(unittest.TestCase):
    """make refuses the example for every goal but OFFLINE_TARGETS (tests/test_checkout_paths.py). Those reach no host."""

    REACHES = re.compile(r"(?:^|[\s;&|(]|scripts/)(ssh|scp|sftp|ssh-keyscan|rsync|curl|wget|gh|bws|octodns-sync|ldapsearch|ldapmodify|agent-ssh|ansible|"
                         r"ansible-playbook(?!.*--syntax-check)|terraform(?=.*\s(?:plan|apply|destroy|import|state|refresh)\b))(?=\s|$)")

    def test_no_offline_target_starts_what_reaches_a_host(self):
        [offline] = re.findall(r"^OFFLINE_TARGETS := ((?:.*\\\n)*.*)$", (ROOT / "Makefile").read_text(), re.M)
        goals = offline.replace("\\\n", " ").split()
        self.assertIn("config-validate", goals)
        for goal in goals:
            with self.subTest(goal):
                shown = subprocess.run(["make", "-n", "--no-print-directory", goal], cwd=ROOT, capture_output=True, text=True, check=False,
                                       env={**os.environ, "GRUMPYLAB_ENV_FILE": os.devnull, "GRUMPYLAB_TOOLBOX": "1",
                                            configuration.checkout_paths.CONFIG_VARIABLE: str(configuration.TEST_DATA)})
                self.assertEqual(shown.returncode, 0, shown.stderr[-600:])
                lines = [line for line in shown.stdout.replace("\\\n", " ").splitlines() if not re.match(r"\s*(echo|printf|#)\b", line)]
                self.assertEqual([line[:200] for line in lines if self.REACHES.search(line)], [])


if __name__ == "__main__":
    unittest.main()
