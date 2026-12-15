"""Typed confirmations (scripts/typed_confirmation.py): only a line typed after the question counts."""

import io
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import typed_confirmation  # noqa: E402
from typed_terminal import run_in_thread, terminal  # noqa: E402

QUESTION = "Type go to go on: "


class TypedConfirmationTests(unittest.TestCase):
    def test_no_terminal_no_answer(self):
        self.assertIsNone(typed_confirmation.ask(QUESTION, stdin=io.StringIO("go\n"), stdout=io.StringIO()))

    def test_a_line_typed_after_the_question_is_the_answer(self):
        with terminal() as person:
            thread, result = run_in_thread(typed_confirmation.ask, QUESTION)
            self.assertTrue(person.wait_for(QUESTION))
            person.type("go\n")
            thread.join(10)
        self.assertEqual(result, {"value": "go\n"})

    def test_a_line_typed_before_the_question_does_not_count(self):
        with terminal() as person:
            person.type_early("go\n")
            thread, result = run_in_thread(typed_confirmation.ask, QUESTION)
            self.assertTrue(person.wait_for(QUESTION))
            person.type("no\n")
            thread.join(10)
        self.assertEqual(result, {"value": "no\n"})


if __name__ == "__main__":
    unittest.main()
