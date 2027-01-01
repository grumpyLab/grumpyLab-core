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


@unittest.skipUnless(shutil.which("gitleaks"), "gitleaks is in the toolbox and in CI")
class SecretScanTests(unittest.TestCase):
    def test_it_passes_only_when_the_commits_were_read_and_hold_nothing(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull}):
            repo = Path(tmp).resolve()

            def git(*argv):
                return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *argv], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()

            def scan():
                with contextlib.redirect_stdout(io.StringIO()):
                    return secret_scan.scan(repo)

            self.assertIn("error", scan())  # no repository
            git("init", "-q")
            (repo / "a").write_text("one\n")
            git("add", "a")
            git("commit", "-qm", "one")
            self.assertEqual(scan(), "")
            (repo / "id_ed25519").write_text("planted\n")
            git("add", "id_ed25519")
            git("commit", "-qm", "two")
            self.assertIn("found", scan())
            tree = git("rev-parse", "HEAD^{tree}")
            (repo / ".git/objects" / tree[:2] / tree[2:]).unlink()
            self.assertIn("error", scan())  # a commit that Git can't read

    def test_a_scan_of_nothing_does_not_pass(self):
        self.assertIn("no commit", secret_scan.problem(0, "5:12PM INF 0 commits scanned.\n5:12PM INF no leaks found\n"))


if __name__ == "__main__":
    unittest.main()
