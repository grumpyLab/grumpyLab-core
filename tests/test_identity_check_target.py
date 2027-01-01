"""make check runs the identity check, so a draft meets it before CI does (docs/specifications/ai-pdlc-specification.md#checks)."""

from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
MAKEFILE = (ROOT / "Makefile").read_text()


def variable(name: str) -> list[str]:
    return re.search(rf"(?m)^{name} := (.*)$", MAKEFILE)[1].split()


class IdentityCheckTargetTests(unittest.TestCase):
    def test_check_and_check_fast_run_it(self):
        self.assertIn("identity-check", variable("CHECK_OTHERS"))
        self.assertIn("identity-check", variable("CHECK_FAST_PARTS"))

    def test_it_checks_the_branch_against_origin_main_with_git_alone(self):
        recipe = re.search(r"(?m)^identity-check:.*\n((?:\t.*\n)+)", MAKEFILE)[1]
        # No --base: the script's default, origin/main. No token, no network tool.
        self.assertEqual(recipe.strip(), "python3 scripts/commit_identity.py")

    def test_it_needs_no_configuration_and_reaches_nothing(self):
        for name in ("OFFLINE_TARGETS", "NO_CONFIG_TARGETS"):
            block = re.search(rf"(?ms)^{name} := (.*?)(?<!\\)\n", MAKEFILE)[1]
            with self.subTest(list=name):
                self.assertIn("identity-check", block.split())


if __name__ == "__main__":
    unittest.main()
