"""make secret-scan passes only when gitleaks read the commits and found nothing (scripts/secret_scan.py)."""

import contextlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import secret_scan  # noqa: E402

ALL_RULES = "[extend]\nuseDefault = true\n"


@unittest.skipUnless(shutil.which("gitleaks") and shutil.which("ssh-keygen"), "gitleaks is in the toolbox and in CI")
class SecretScanTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull}))
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def git(self, *argv):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *argv], cwd=self.repo, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, **files):
        for name, text in files.items():
            (self.repo / {"config": ".gitleaks.toml", "ignore": ".gitleaksignore"}.get(name, name)).write_text(text)
        self.git("add", "-A")
        self.git("commit", "-qm", "one")

    def key(self):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", "key"], cwd=self.repo, check=True)
        (self.repo / "key.pub").unlink()
        return (self.repo / "key").read_text()

    def start(self):
        self.git("init", "-q")
        self.commit(config=ALL_RULES)
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")

    def scan(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return secret_scan.scan(self.repo)

    def test_a_branch_cannot_accept_its_own_finding(self):
        self.start()
        self.assertEqual(self.scan(), "")
        self.commit(key=self.key().rstrip() + " gitleaks:allow\n\0", config='title = "no rules"\n', ignore="key:private-key:1\n")
        self.assertIn("found something that looks like a secret (with the rules of origin/main)", self.scan())

    def test_a_key_that_only_a_merge_brings_is_found(self):
        self.start()
        self.git("switch", "-qc", "side")
        self.git("commit", "-q", "--allow-empty", "-m", "side")
        self.git("switch", "-q", "-")
        self.git("merge", "-q", "--no-ff", "--no-commit", "side")
        self.commit(key=self.key())
        self.assertIn("found", self.scan())

    def test_it_does_not_pass_when_git_cannot_read(self):
        self.assertIn("Git can't read", self.scan())  # no repository
        self.start()
        self.commit(a="one\n")
        tree = self.git("rev-parse", "HEAD^{tree}")
        (self.repo / ".git/objects" / tree[:2] / tree[2:]).unlink()
        self.assertIn("error", self.scan())

    def test_a_scan_of_nothing_does_not_pass(self):
        self.assertIn("no commit", secret_scan.problem(0, "5:12PM INF 0 commits scanned.\n5:12PM INF no leaks found\n"))


if __name__ == "__main__":
    unittest.main()
