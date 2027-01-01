#!/usr/bin/env python3
"""Scan the commits of this repository for secrets with gitleaks (make secret-scan).

It reads what every commit of every branch here changes, merges included, as text, but not the files that gitleaks' own
rules leave out, such as images and lock files. First with this checkout's own rules (.gitleaks.toml, .gitleaksignore),
then with those of origin/main, if they differ. A comment in a line never accepts a finding. It passes only if each scan
read at least one commit, met no error and found nothing. Values are never shown (--redact=100).
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

CORE = Path(__file__).resolve().parents[1]
MAIN = "origin/main"
CONFIG, IGNORE = ".gitleaks.toml", ".gitleaksignore"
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
    env = {**os.environ, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": "*"}

    def git(*argv: str) -> str:
        return subprocess.run(["git", *argv], cwd=folder, env=env, check=True, capture_output=True, text=True).stdout

    try:
        history = git("rev-parse", "--absolute-git-dir").strip()
        on_main = git("ls-tree", "--name-only", MAIN, "--", CONFIG, IGNORE).split()
        main = {name: git("show", f"{MAIN}:{name}") for name in on_main}
    except subprocess.CalledProcessError as error:
        return f"Git can't read this repository or its {MAIN}: {error.stderr.strip()}"
    own = {name: (folder / name).read_text() for name in (CONFIG, IGNORE) if (folder / name).exists()}
    for whose, rules in [("this checkout", own)] + [(MAIN, main)] * (main != own):
        if CONFIG not in rules:
            return f"{whose} has no {CONFIG}"
        with tempfile.TemporaryDirectory() as tmp:
            for name, text in rules.items():
                (Path(tmp) / name).write_text(text)
            # Given the Git folder, gitleaks sees no file of the checkout: only the rules in tmp count.
            done = subprocess.run(["gitleaks", "git", "--config", CONFIG, "--gitleaks-ignore-path", ".", "--ignore-gitleaks-allow",
                                   "--log-opts=--all --text -m", "--redact=100", "--no-banner", "--no-color", f"--exit-code={FOUND}", history],
                                  cwd=tmp, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=False)
        print(f"With the rules of {whose}:\n{done.stdout}", end="", flush=True)
        if why := problem(done.returncode, done.stdout):
            return f"{why} (with the rules of {whose})"
    return ""


def main() -> int:
    if why := scan(CORE):
        print(f"secret-scan: {why}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
