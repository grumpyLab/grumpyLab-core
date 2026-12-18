"""scripts/get-started sets up a working folder, and is safe to run again.

Local bare repositories stand in for GitHub (GRUMPYLAB_GIT_BASE); nothing leaves
the temporary folder.
"""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/get-started"
GIT_ENV = {"GIT_AUTHOR_NAME": "Example", "GIT_AUTHOR_EMAIL": "example@example.net",
           "GIT_COMMITTER_NAME": "Example", "GIT_COMMITTER_EMAIL": "example@example.net",
           "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}


class GetStartedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.remote = self.tmp / "remote"
        self.home = self.tmp / "home"
        self.home.mkdir()
        for name in ("grumpyLab-core", "grumpyLab-config-public"):
            self.make_remote(name)

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd, env={**os.environ, **GIT_ENV}, check=True,
                              capture_output=True, text=True).stdout

    def make_remote(self, name):
        bare = self.remote / f"{name}.git"
        self.git("init", "--quiet", "--bare", "-b", "main", str(bare))
        work = self.tmp / f"seed-{name}"
        self.git("clone", "--quiet", str(bare), str(work))
        (work / "README.md").write_text(f"{name}\n")
        self.git("add", ".", cwd=work)
        self.git("commit", "--quiet", "-m", "first", cwd=work)
        self.git("push", "--quiet", "origin", "HEAD:main", cwd=work)

    def run_script(self, *args):
        env = {**os.environ, **GIT_ENV, "HOME": str(self.home), "GRUMPYLAB_GIT_BASE": f"file://{self.remote}"}
        return subprocess.run(["sh", str(SCRIPT), "--dir", str(self.tmp / "grumpyLab"), *args], env=env,
                              capture_output=True, text=True, check=False, stdin=subprocess.DEVNULL)

    def test_a_fresh_run_clones_the_core_and_the_example_and_prints_the_next_steps(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        for name in ("grumpyLab-core", "grumpyLab-config-public"):
            self.assertTrue((self.tmp / "grumpyLab" / name / ".git").is_dir())
        self.assertIn(f'export GRUMPYLAB_CONFIG_DIR="{(self.tmp / "grumpyLab/grumpyLab-config-public").resolve()}"',
                      result.stdout)
        self.assertIn("make bootstrap-quickstart", result.stdout)
        self.assertIn("make config-check", result.stdout)
        # The private configuration that isn't there is skipped without a word of error.
        self.assertFalse((self.tmp / "grumpyLab/grumpyLab-config-private").exists())
        self.assertEqual(list(self.home.iterdir()), [])

    def test_a_second_run_fetches_and_changes_nothing(self):
        self.run_script()
        core = self.tmp / "grumpyLab/grumpyLab-core"
        head = self.git("rev-parse", "HEAD", cwd=core)
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("grumpyLab-core: fetched", result.stdout)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=core), head)

    def test_a_tree_with_changes_is_left_alone(self):
        self.run_script()
        readme = self.tmp / "grumpyLab/grumpyLab-core/README.md"
        readme.write_text("my own change\n")
        result = self.run_script()
        self.assertIn("grumpyLab-core: has uncommitted changes; left alone", result.stdout)
        self.assertEqual(readme.read_text(), "my own change\n")

    def test_a_private_configuration_is_cloned_and_used(self):
        self.make_remote("example-config")
        result = self.run_script("--private", "example-config")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn(f'GRUMPYLAB_CONFIG_DIR="{(self.tmp / "grumpyLab/example-config").resolve()}"', result.stdout)

    def test_a_reachable_private_configuration_is_found_without_asking(self):
        self.make_remote("grumpyLab-config-private")
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("grumpyLab-config-private: cloned", result.stdout)

    def test_something_in_the_way_is_reported_and_kept(self):
        blocker = self.tmp / "grumpyLab/grumpyLab-core"
        blocker.mkdir(parents=True)
        (blocker / "notes.txt").write_text("mine\n")
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn("is not a git clone; left alone", result.stdout)
        self.assertEqual((blocker / "notes.txt").read_text(), "mine\n")

    def test_a_bad_repository_name_is_refused(self):
        result = self.run_script("--private", "../elsewhere")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--private takes a repository name", result.stderr)


if __name__ == "__main__":
    unittest.main()
