"""make check and make check-fast (config-private#381).

`make check` runs every part, as before, now side by side; `make check-fast` runs
the quick parts and the test modules related to what changed
(docs/specifications/technical-specification.md#validation-gates).
"""

import contextlib
import importlib.util
import io
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("run_tests", ROOT / "tests/run.py")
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
            with mock.patch.object(sys, "argv", ["run.py", "--changed"]), \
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
                self.assertTrue(run_tests.MARKED_SECONDS.match(path.read_text()), "the mark needs its seconds, as MARKED_SECONDS reads them")


class PartTests(unittest.TestCase):
    def test_every_test_is_in_exactly_one_part_and_no_part_is_much_longer(self):
        modules = sorted((ROOT / "tests").glob("test*.py"))
        parts = run_tests.parts(modules, 3)
        pieces = [piece for part in parts for piece in part]
        self.assertEqual(len(pieces), len(set(pieces)))
        for module in modules:
            numbers = sorted((number, of) for path, number, of in pieces if path == str(module))
            self.assertEqual(numbers, [(number, len(numbers)) for number in range(len(numbers))], module.name)
        lengths = [sum(run_tests.seconds(Path(path)) / of for path, _, of in part) for part in parts]
        self.assertLess(max(lengths) - min(lengths), run_tests.PIECE_SECONDS)
        # The tests of a module that is divided: each in one piece, whatever class it is in.
        suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
        every = [test.id() for test in run_tests.each_test(suite)]
        self.assertGreater(len(every), 5)
        self.assertEqual(sorted(name for number in range(3) for name in every[number::3]), sorted(every))


class ProcessTests(unittest.TestCase):
    """What one module leaves in memory never reaches the next one."""

    def run_modules(self, *modules: str) -> str:
        """Runs them one after the other, the first one first, with one job, through a copy of the runner."""
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())) / "tests"
        folder.mkdir()
        shutil.copy2(ROOT / "tests/run.py", folder)
        (folder.parent / "scripts").mkdir()
        shutil.copy2(ROOT / "scripts/whole_tree.py", folder.parent / "scripts")  # which the runner needs
        self.notes = folder / "notes"
        for number, text in enumerate(modules):
            body = f"NOTES = {str(self.notes)!r}\nTESTS = {str(ROOT / 'tests')!r}\n{text}"
            (folder / f"test_{number}.py").write_text(body + "#" * (9000 - 1000 * number) + "\n")  # the largest file goes first
        done = subprocess.run([sys.executable, str(folder / "run.py"), "-j", "1"], capture_output=True, text=True, check=False)
        self.assertIn(f"({len(modules)} modules, 1 jobs)", done.stdout, done.stderr)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return self.notes.read_text()

    def test_two_modules_never_share_a_process(self):
        module = """
import os, sys, unittest
class T(unittest.TestCase):
    def test(self):
        self.assertFalse(hasattr(sys, "left_behind"))
        sys.left_behind = True
        os.environ["LEFT_BEHIND"] = "1"
        with open(NOTES, "a") as notes:
            notes.write(f"{os.getpid()}\\n")
"""
        used = self.run_modules(module, module, module).split()
        self.assertEqual((len(used), len(set(used))), (3, 3))

    def test_the_stand_in_for_git_outlives_the_folder_that_was_first_in_the_path(self):
        """As test_make_env left it to test_ansible_config_lookup."""
        ask = """
import os, pathlib, subprocess, sys, tempfile, unittest
sys.path.insert(0, TESTS)
import configuration
class T(unittest.TestCase):
    def ask(self):
        return subprocess.run([configuration._git_folder() + "/git", "--version"], capture_output=True, text=True)
"""
        first = ask + """
    def test(self):
        path = os.environ["PATH"]
        with tempfile.TemporaryDirectory() as folder:
            own = pathlib.Path(folder, "git")
            own.write_text("#!/bin/sh\\necho the test's own\\n")
            own.chmod(0o755)
            os.environ["PATH"] = folder + os.pathsep + path
            self.ask()
        os.environ["PATH"] = path
        self.assertIn("git version", self.ask().stdout)
        pathlib.Path(NOTES).write_text("first ")
"""
        second = ask + """
    def test(self):
        self.assertIn("git version", self.ask().stdout)
        with open(NOTES, "a") as notes:
            notes.write("second")
"""
        self.assertEqual(self.run_modules(first, second), "first second")


class TargetTests(unittest.TestCase):
    def test_check_still_runs_every_part(self):
        self.assertEqual(make_variable("CHECK_OTHERS") | {"test", "tf-check"}, EVERY_PART)
        self.assertEqual(make_variable("CHECK_PARTS"), {"test", "$(CHECK_OTHERS)"})
        self.assertIn("check: tf-check\n", (ROOT / "Makefile").read_text())

    def test_check_fast_leaves_out_only_ansible_lint_and_takes_the_related_tests(self):
        fast = make_variable("CHECK_FAST_PARTS")
        self.assertEqual(EVERY_PART - fast, {"test", "ansible-lint"})
        self.assertIn("test-changed", fast)
        self.assertIn("python3 tests/run.py --changed --skip-slow",
                      (ROOT / "Makefile").read_text())


if __name__ == "__main__":
    unittest.main()
