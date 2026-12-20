"""make check and make check-fast (config-private#381).

`make check` runs every part, as before, now side by side; `make check-fast` runs
the quick parts and the test modules related to what changed
(docs/technical-specification.md#validation-gates).
"""

import contextlib
import importlib.util
import io
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("run_tests", ROOT / "scripts/run-tests.py")
run_tests = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_tests)

EVERY_PART = {"test", "tf-check", "ansible-syntax", "ansible-lint", "yaml-lint", "secret-scan", "identity-check",
              "publication-check", "example-names-check"}


def make_variable(name: str) -> set[str]:
    match = re.search(rf"^{name} := (.+)$", (ROOT / "Makefile").read_text(), re.M)
    return set(match[1].split())


# A stand-in for the repository's file list, so these tests don't need git or this checkout.
TRACKED = ["scripts/agent_access_config.py", "orchestration/ansible/roles/agent_host/tasks/main.yml",
           "orchestration/ansible/roles/openldap_server/tasks/main.yml", "docs/x.md", "README.md", "docs/README.md"]


class SelectionTests(unittest.TestCase):
    def module(self, text: str, name: str = "test_example.py") -> Path:
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = folder / name
        path.write_text(text)
        return path

    def test_a_script_is_named_by_its_path_its_file_name_or_its_module_name(self):
        names = run_tests.names_for(["scripts/agent_access_config.py"], TRACKED)
        self.assertLessEqual({"scripts/agent_access_config.py", "agent_access_config.py", "agent_access_config"}, names)
        self.assertTrue(run_tests.related(self.module("import agent_access_config\n"), [], names))

    def test_a_file_in_a_role_is_named_by_the_role_not_by_a_common_file_name(self):
        names = run_tests.names_for(["orchestration/ansible/roles/agent_host/tasks/main.yml"], TRACKED)
        self.assertIn("agent_host", names)
        self.assertNotIn("main.yml", names)
        # A module that names only tasks/main.yml, of whatever role, isn't taken for this one.
        self.assertFalse(run_tests.related(self.module('ROLE / "tasks/main.yml"\n'), [], names))

    def test_a_module_that_changed_is_related_and_an_unrelated_one_is_not(self):
        module = self.module("nothing in common\n", "test_changed_here.py")
        self.assertTrue(run_tests.related(module, ["tests/test_changed_here.py"], set()))
        self.assertFalse(run_tests.related(module, ["docs/x.md"], run_tests.names_for(["docs/x.md"], TRACKED)))

    def test_a_common_file_name_is_not_a_name(self):
        self.assertNotIn("README.md", run_tests.names_for(["docs/README.md"], TRACKED))

    def test_git_that_cannot_list_files_is_named_and_stops_the_selection(self):
        with mock.patch.object(run_tests.subprocess, "run", return_value=mock.Mock(
                returncode=128, stdout="", stderr="fatal: detected dubious ownership in repository")):
            with self.assertRaisesRegex(run_tests.GitError, "failed \\(128\\): fatal: detected dubious ownership"):
                run_tests.changed_files()
            with mock.patch.object(sys, "argv", ["run-tests.py", "--changed"]), \
                    contextlib.redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(run_tests.main(), 2)
        self.assertIn("--changed needs git to list the changed files", stderr.getvalue())
        self.assertIn("Run `make check` instead", stderr.getvalue())

    def test_slow_modules_say_so_in_their_first_line(self):
        marked = [path for path in sorted((ROOT / "tests").glob("test*.py"))
                  if run_tests.SLOW_MARK in path.read_text()]
        self.assertTrue(marked)
        for path in marked:
            with self.subTest(module=path.name):
                self.assertTrue(path.read_text().startswith(run_tests.SLOW_MARK))


class TargetTests(unittest.TestCase):
    def test_check_still_runs_every_part(self):
        self.assertEqual(make_variable("CHECK_PARTS") | {"tf-check"}, EVERY_PART)
        self.assertIn("check: tf-check\n", (ROOT / "Makefile").read_text())

    def test_check_fast_leaves_out_only_ansible_lint_and_takes_the_related_tests(self):
        fast = make_variable("CHECK_FAST_PARTS")
        self.assertEqual(EVERY_PART - fast, {"test", "ansible-lint"})
        self.assertIn("test-changed", fast)
        self.assertIn("python3 scripts/run-tests.py --changed --skip-slow",
                      (ROOT / "Makefile").read_text())


if __name__ == "__main__":
    unittest.main()
