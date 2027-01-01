"""How many lines of tests there may be: the number in tests/ceiling.txt (docs/specifications/technical-specification.md#tests)."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run  # noqa: E402


class CeilingTests(unittest.TestCase):
    def test_the_tests_stay_below_the_ceiling(self):
        room = run.lines_below_the_ceiling()
        self.assertGreaterEqual(room, 0, f"tests/*.py is {-room} lines above the number in tests/ceiling.txt. Take out what finds "
                                "no fault of its own, or raise the number and give the reason in the pull request.")


if __name__ == "__main__":
    unittest.main()
