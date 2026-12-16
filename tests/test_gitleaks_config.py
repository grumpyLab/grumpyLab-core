""".gitleaks.toml finds files that must never be committed by their path, whatever their text.

Runs gitleaks, which the toolbox and CI have, on a scratch repository with planted files.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RULE = "grumpylab-sensitive-file-patterns"
# Text that holds none of the words a keyword filter might look for, and no secret pattern.
PLAIN = "PLAIN_SETTING=hello\n"
PLANTED = ["deploy/.env", "deploy/.env.production", "prod.tfstate", "prod.tfstate.backup", "id_ed25519",
           "terraform.tfvars", "site.auto.tfvars", ".kube/config", "age.key"]
ALLOWED = [".env.example", "docs/readme.md"]


@unittest.skipUnless(shutil.which("gitleaks"), "gitleaks is in the toolbox and in CI")
class SensitiveFileTests(unittest.TestCase):
    def findings(self, files):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            for name in files:
                (repo / name).parent.mkdir(parents=True, exist_ok=True)
                (repo / name).write_text(PLAIN)
            env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
            for argv in (["init", "-q"], ["add", "-A"],
                         ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "plant"]):
                subprocess.run(["git", "-C", str(repo), *argv], check=True, env=env, capture_output=True)
            report = Path(tmp) / "report.json"
            subprocess.run(["gitleaks", "git", "--config", str(ROOT / ".gitleaks.toml"), "--no-banner",
                            "--redact=100", "--report-format", "json", "--report-path", str(report), str(repo)],
                           capture_output=True, check=False)
            return {(f["RuleID"], f["File"]) for f in json.loads(report.read_text())}

    def test_every_planted_file_is_found_by_its_path(self):
        found = self.findings(PLANTED)
        self.assertEqual({name for rule, name in found if rule == RULE}, set(PLANTED))

    def test_examples_and_ordinary_files_are_not(self):
        self.assertEqual(self.findings(ALLOWED), set())


if __name__ == "__main__":
    unittest.main()
