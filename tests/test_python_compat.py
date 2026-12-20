"""Code that newer Python versions no longer run stays out of the tests and scripts."""

from pathlib import Path
import re
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
# A loader's load_module method is gone in Python 3.15: load with importlib.util and
# exec_module, as tests/test_sandbox_rebuild.py does. Spelled in two parts, so
# this file doesn't find itself.
GONE = re.compile(r"\." + "load_module" + r"\s*\(")


def tracked_files():
    listed = subprocess.run(["git", "-c", f"safe.directory={ROOT}", "ls-files", "-z", "--", "tests", "scripts", "orchestration"],
                            cwd=ROOT, capture_output=True, check=True).stdout
    for name in filter(None, listed.decode().split("\0")):
        path = ROOT / name
        if path.is_file():
            yield name, path


class GoneCallTests(unittest.TestCase):
    def test_nothing_calls_load_module(self):
        found = []
        for name, path in tracked_files():
            try:
                text = path.read_text()
            except (UnicodeDecodeError, OSError):
                continue
            found += [f"{name}:{n}" for n, line in enumerate(text.splitlines(), 1) if GONE.search(line)]
        self.assertEqual(found, [])

    def test_the_pattern_finds_the_call(self):
        self.assertTrue(GONE.search('X = SourceFileLoader("x", "y").' + 'load_module()'))
        self.assertFalse(GONE.search("loader.exec_module(module)"))


if __name__ == "__main__":
    unittest.main()
