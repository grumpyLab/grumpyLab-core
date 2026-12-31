"""Every bootstrap step is tactical or mature, and a tactical one has its risk and a ticket (docs/specifications/bootstrap-order-specification.md)."""

import contextlib
import io
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import bootstrap_levels as bl  # noqa: E402

LINK = f"[#7](https://github.com/{bl.REPOSITORY}/issues/7)"
GOOD = f"""
| Step | Do | Level |
|---|---|---|
| 1 | Accounts | Mature |

| Step | Layer | Do | Level |
|---|---|---|---|
| 2 | L1 | Storage | Tactical |

| Step | Shortcut and risk | Ticket |
|---|---|---|
| 2 | By hand | {LINK} |

| Needed | Copy |
|---|---|
| 3 | not a step |
"""


class DocumentTests(unittest.TestCase):
    def test_every_step_has_its_level_and_a_tactical_one_its_risk_and_ticket(self):
        steps = bl.read(bl.DOCUMENT.read_text())
        self.assertEqual(bl.problems(steps), [])
        self.assertGreater(len(steps.levels), 20)  # all four tables were found


class RuleTests(unittest.TestCase):
    def found(self, old="", new=""):
        self.assertIn(old, GOOD)
        return bl.problems(bl.read(GOOD.replace(old, new)))

    def test_a_table_that_fits_has_no_problem(self):
        steps = bl.read(GOOD)
        self.assertEqual((steps.levels, steps.tickets, bl.problems(steps)),
                         ({1: "Mature", 2: "Tactical"}, {2: [f"{bl.REPOSITORY}#7"]}, []))

    def test_each_mistake_is_named(self):
        cases = (
            ("| Accounts | Mature |", "| Accounts | |", "step 1: the level is empty"),
            ("| Accounts | Mature |", "| Accounts | Strategic |", "step 1: the level is Strategic"),
            ("| Accounts | Mature |", "| Accounts | Tactical |", "step 1 is tactical and has no shortcut"),
            ("| By hand |", "| |", "step 2 is tactical and has no shortcut"),
            (LINK, "later", "step 2 is tactical and links no ticket"),
            (LINK, LINK.replace(bl.REPOSITORY, "example-org/other"), "step 2 links example-org/other#7, which is no ticket of"),
            ("| Storage | Tactical |", "| Storage | Mature |", "step 2 is mature, but is among the shortcuts"),
            ("| 2 | By hand |", "| 9 | By hand |", "step 9 has a shortcut, but there is no such step"),
            ("| 2 | L1 | Storage | Tactical |", "| 2 | L1 | Storage |", "step 2: 3 cells under 4 headings"),
            ("| 2 | L1 |", "| 1 | L1 |", "step 1 is in the steps twice"),
            ("| 2 | L1 |", "| 3 | L1 |", "not numbered from 1 without a gap"),
            ("| Step | Do | Level |", "| Step | Do | State |", "has no Level column"))
        for old, new, message in cases:
            with self.subTest(message):
                self.assertTrue(any(message in line for line in self.found(old, new)), self.found(old, new))

    def test_the_levels_are_compared_with_the_tickets(self):
        steps = bl.read(GOOD)
        self.assertEqual(bl.ticket_problems(steps, lambda _: "open"), [])
        self.assertEqual(bl.ticket_problems(steps, lambda _: "closed"),
                         [f"bootstrap step 2: its ticket {bl.REPOSITORY}#7 is closed, not open"])
        self.assertIn("not readable", bl.ticket_problems(steps, lambda _: None)[0])
        steps = bl.read(GOOD.replace("| Accounts |", f"| Accounts {LINK.replace('issues/7', 'issues/9')} |"))
        self.assertEqual(bl.ticket_problems(steps, lambda _: "open"),
                         [f"bootstrap step 1 is mature, but links the open ticket {bl.REPOSITORY}#9"])


class RecordTests(unittest.TestCase):
    """An installation's own shortcuts, docs/decisions/accepted-risks.md in its configuration."""

    def run_main(self, text=None):
        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            if text is not None:
                file = Path(folder) / bl.RECORD
                file.parent.mkdir(parents=True)
                file.write_text(text)
            return bl.main(Path(folder)), out.getvalue() + err.getvalue()

    def test_the_record_is_optional(self):
        self.assertEqual(self.run_main()[0], 0)

    def test_a_record_needs_a_known_step_a_risk_and_a_ticket(self):
        def table(row):
            return f"# Risks\n\n| Step | Shortcut and risk | Ticket |\n|---|---|---|\n{row}\n"

        link = "[#3](https://github.com/example-org/widget-private/issues/3)"
        self.assertEqual(self.run_main(table(f"| 2 | No protection of main | {link} |"))[0], 0)
        for text, message in ((table(f"| 2 | | {link} |"), "step 2 has no shortcut and risk"),
                              (table("| 2 | No protection | later |"), "step 2 links no ticket"),
                              (table(f"| 99 | Something | {link} |"), "no such step"),
                              ("# Risks\n", "no table with the headings")):
            with self.subTest(message):
                code, said = self.run_main(text)
                self.assertEqual(code, 1)
                self.assertIn(message, said)

    def test_config_check_runs_it(self):
        self.assertRegex((ROOT / "Makefile").read_text(), r"\nconfig-check:\n(\t.*\n)*\tpython3 scripts/bootstrap_levels\.py\n")


if __name__ == "__main__":
    unittest.main()
