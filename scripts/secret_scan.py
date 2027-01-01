#!/usr/bin/env python3
"""Scan every commit of this checkout's branch for secrets with gitleaks and .gitleaks.toml (make secret-scan).

It passes only if gitleaks read at least one commit, met no error and found nothing. Values are never shown (--redact=100).
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import sys

CORE = Path(__file__).resolve().parents[1]
FOUND = 7  # gitleaks ends with 1 for a finding unless told otherwise, and with 1 for some errors of its own


def problem(code: int, words: str) -> str:
    """Why the scan doesn't count as passed, or nothing."""
    if code == FOUND:
        return "gitleaks found something that looks like a secret"
    if code:
        return f"gitleaks ended with {code}"
    if re.search(r"(?m)^\S+ (ERR|FTL) ", words):
        return "gitleaks met an error, so it may not have read every commit"
    if not re.search(r"\b[1-9][0-9]* commits scanned", words):
        return "gitleaks read no commit"
    return ""


def scan(folder: Path) -> str:
    # Inside the toolbox the checkout belongs to another account, which Git refuses unless it is named.
    env = {**os.environ, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": str(folder)}
    done = subprocess.run(["gitleaks", "git", "--config", str(CORE / ".gitleaks.toml"), "--redact=100", "--no-banner", "--no-color",
                           f"--exit-code={FOUND}", "."], cwd=folder, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=False)
    print(done.stdout, end="", flush=True)
    return problem(done.returncode, done.stdout)


def main() -> int:
    if why := scan(CORE):
        print(f"secret-scan: {why}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
