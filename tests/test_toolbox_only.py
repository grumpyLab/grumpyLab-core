"""What reaches the lab or handles a secret starts only in the toolbox (core#310)."""

import os
from pathlib import Path
import re
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
MAKEFILE = (ROOT / "Makefile").read_text()
HOST = "GRUMPYLAB_TOOLBOX="  # what make finds outside the toolbox


def words(name):
    """A list of the Makefile, with the lists in it."""
    text = re.search(rf"(?m)^{name} := ((?:.*\\\n)*.*)$", MAKEFILE)[1].replace("\\\n", " ")
    text = re.sub(r"\$\(filter-out (\S+),\$\((\w+)\)\)", lambda m: " ".join(words(m[2]) - {m[1]}), text)
    return set(text.split())


def targets():
    found = set()
    for names in re.findall(r"(?m)^([a-z][a-z0-9 _-]*):(?!=)", MAKEFILE):
        found |= set(names.split())
    return found


CHECK, KEYS, STEP = "a part of make check", "prepares what other targets need", "one step of the target named like it"
# The targets that `make help` doesn't name, and why. One that it names goes from here.
NOT_IN_HELP = {
    "example-names-check": CHECK, "identity-check": CHECK, "test-changed": "a part of make check-fast", "check-without-tests": "CI starts it",
    "ansible-keys-prepare": KEYS, "venv": KEYS, "validate-names": "make validate without a name starts it", "help": "the help itself",
    "automation-host-key-read": STEP,
    "identity-bring-up-look": STEP, "identity-bring-up-load": STEP, "identity-bring-up-finish": STEP,
    **dict.fromkeys(("ansible-keys-check", "ansible-keys-clean", "config-check", "github-check", "sandbox-host-init", "sandbox-identity-bring-up"),
                    "a person starts it, so its line belongs in the help and isn't there yet (core#644)"),
}


class Help(unittest.TestCase):
    def test_every_target_is_in_the_help_or_says_why_not(self):
        text = re.search(r"(?m)^help:.*\n((?:\t.*\n)+)", MAKEFILE)[1]
        named = {target for target in targets() if re.search(rf"(?<![\w-]){re.escape(target)}(?![\w-])", text)}
        self.assertGreater(len(named), 100)
        self.assertEqual(targets() - named - set(NOT_IN_HELP), set(), "give it a line in make help, or the reason in NOT_IN_HELP")
        self.assertEqual(set(NOT_IN_HELP) - (targets() - named), set(), "take it out of NOT_IN_HELP")


class ToolboxOnly(unittest.TestCase):
    def make(self, *arguments):
        environment = {name: value for name, value in os.environ.items() if name not in ("MAKEFLAGS", "MAKELEVEL", "GRUMPYLAB_TOOLBOX")}
        environment["GRUMPYLAB_CONFIG_DIR"] = str(ROOT / "tests/config")
        done = subprocess.run(["make", "--dry-run", "--no-print-directory", *arguments], cwd=ROOT, env=environment, capture_output=True, text=True)
        return done.returncode, done.stdout, done.stderr

    def test_a_target_that_reaches_the_lab_is_refused_on_the_host(self):
        for target in ("tf-plan-private", "tf-apply-private", "bws-push", "env-set", "secrets-check", "dns-plan", "base-converge",
                       "sandbox-up", "certificates-get", "pve-read"):
            with self.subTest(target):
                code, out, err = self.make(target, HOST)
                self.assertNotEqual(code, 0)
                self.assertEqual(out, "")
                self.assertIn(f"runs only in the toolbox. Use: scripts/toolbox make {target}", err)

    def test_one_such_target_among_others_is_enough(self):
        code, _, err = self.make("help", "dns-plan", HOST)
        self.assertNotEqual(code, 0)
        self.assertIn("dns-plan: runs only in the toolbox. Use: scripts/toolbox make help dns-plan", err)

    def test_the_host_keeps_what_it_needs(self):
        for target in ("help", "show-tree", "bootstrap-order", "yaml-lint", "certificates-collection"):
            with self.subTest(target):
                code, _, err = self.make(target, HOST)
                self.assertEqual(code, 0, err)

    def test_in_the_toolbox_nothing_is_refused(self):
        _, _, err = self.make("dns-plan", "GRUMPYLAB_TOOLBOX=1")
        self.assertNotIn("runs only in the toolbox", err)

    def test_no_host_target_has_a_secret_or_logs_in_with_ansible(self):
        host = words("HOST_TARGETS")
        self.assertLessEqual(host, targets() | {"venv", "show-venv", "clean-venv"}, "a name in HOST_TARGETS that is no target")
        with_secret = set()
        for names in re.findall(r"(?m)^([^#\t\n=]+?): private export GRUMPYLAB_SECRETS", MAKEFILE):
            for name in names.split():
                listed = re.fullmatch(r"\$\((\w+)\)", name)
                with_secret |= words(listed[1]) if listed else {name}
        self.assertGreater(len(with_secret), 40)
        self.assertEqual(host & with_secret, set())
        recipes = dict(re.findall(r"(?m)^([a-z][a-z0-9-]*):(?!=)[^\n]*\n((?:\t[^\n]*\n)+)", MAKEFILE))
        ansible = {name for name, recipe in recipes.items() if re.search(r"\$\(PINNED_|ansible-playbook -i", recipe) and "--syntax-check" not in recipe}
        self.assertGreater(len(ansible), 20)
        self.assertEqual(host & ansible, set())

    def test_the_scripts_that_are_called_directly_refuse_too(self):
        environment = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/tmp")}
        for script, wanted in (("scripts/octodns", "scripts/toolbox ./scripts/octodns plan"), ("scripts/dns-migrate.sh", "scripts/toolbox make dns-migrate")):
            done = subprocess.run([str(ROOT / script), "plan"], env=environment, capture_output=True, text=True)
            self.assertEqual((done.returncode, done.stdout), (1, ""), script)
            self.assertIn(f"runs only in the toolbox. Use: {wanted}", done.stderr)

    def test_no_script_looks_for_the_hosts_own_python(self):
        for path in ("scripts/octodns", "scripts/dns-migrate.sh"):
            self.assertNotIn(".venv", (ROOT / path).read_text())
