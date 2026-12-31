"""docs/spec-trace.yaml: each section of a specification with a MUST names what carries it out and what notices a breach.

It can't tell whether an entry is right, only that it is there and that everything it names exists. So a renamed test, a
removed target or a new section shows here.
"""

import collections
from pathlib import Path
import re
import subprocess
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
TRACE = ROOT / "docs/spec-trace.yaml"
MUST = re.compile(r"\*\*MUST(?: NOT)?\*\*")
TARGET = re.compile(r"make ([a-z][a-z0-9-]*)(?: SERVICE=[a-z-]+)?")


def tracked() -> list[str]:
    listed = subprocess.run(["git", "-c", f"safe.directory={ROOT}", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True, check=True)
    return [name for name in listed.stdout.split("\0") if name]


def anchor(heading: str) -> str:
    """The heading as GitHub links to it."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", re.sub(r"<[^>]*>", "", heading)).strip().lower()
    return re.sub(r"[^\w\- ]", "", text).replace(" ", "-")


def sections_with_a_must(text: str) -> list[str]:
    """Their anchors in order. A section ends at the next heading of any level; code blocks and the header line don't count."""
    found, seen, current, fence = [], collections.Counter(), None, False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fence = not fence
        heading = None if fence else re.match(r"#+ (.*)", line)
        if heading:
            name = anchor(heading[1])
            current = f"{name}-{seen[name]}" if seen[name] else name
            seen[name] += 1
        elif not fence and not line.startswith("**Normative:**") and current and MUST.search(line) and current not in found:
            found.append(current)
    return found


def is_specification(text: str) -> bool:
    return re.search(r"(?m)^\*\*Normative:\*\* Yes", text) is not None


class SpecTraceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = tracked()
        cls.trace = yaml.safe_load(TRACE.read_text())
        cls.specifications = {name: (ROOT / name).read_text() for name in cls.files
                              if name.endswith(".md") and not name.startswith("docs/templates/") and is_specification((ROOT / name).read_text())}
        cls.entries = [(f"{document}#{section}", entry) for document, sections in cls.trace.items() for section, entry in sections.items()]

    def test_every_section_with_a_must_has_an_entry_and_no_other(self):
        self.assertGreater(len(self.specifications), 8)
        self.assertEqual(set(self.trace), {name for name, text in self.specifications.items() if sections_with_a_must(text)})
        for name, sections in self.trace.items():
            wanted = sections_with_a_must(self.specifications[name])
            self.assertEqual(sorted(set(wanted) - set(sections)), [], f"{name}: sections with a MUST that docs/spec-trace.yaml lacks")
            self.assertEqual(sorted(set(sections) - set(wanted)), [], f"{name}: entries whose section is gone or has no MUST any more")

    def test_an_entry_says_what_is_not_checked(self):
        for where, entry in self.entries:
            with self.subTest(where):
                self.assertLessEqual({"files", "checks"}, set(entry))
                self.assertLessEqual(set(entry), {"files", "checks", "unchecked"})
                self.assertIsInstance(entry["files"], list)
                self.assertIsInstance(entry["checks"], list)
                if not entry["checks"] or not entry["files"]:
                    self.assertTrue(entry.get("unchecked"), "without a file or a check, unchecked says what follows from that")
                if "unchecked" in entry:
                    self.assertRegex(entry["unchecked"], r"^\S.*[.]$")

    def test_what_it_names_exists(self):
        folders = {str(parent) for name in self.files for parent in Path(name).parents}
        targets = {name for names in re.findall(r"(?m)^([a-z][a-z0-9 _-]*):(?!=)", (ROOT / "Makefile").read_text()) for name in names.split()}
        for where, entry in self.entries:
            for name in entry["files"]:
                self.assertTrue(name in self.files or name in folders, f"{where}: there is no {name}")
            for check in entry["checks"]:
                target = TARGET.fullmatch(check)
                if target:
                    self.assertIn(target[1], targets, f"{where}: there is no {check}")
                else:
                    self.assertRegex(check, r"^tests/test_\w+\.py$", f"{where}: a check is a test or a make target")
                    self.assertIn(check, self.files, f"{where}: there is no {check}")

    def test_sections_are_found_as_github_links_them(self):
        text = ("# T\n**Normative:** Yes: **MUST**\n## One, `two` & [three](x.md)\nIt **MUST**.\n```\n# no\n**MUST**\n```\n"
                "## Same\n**MUST NOT**\n### Below\nmay\n## Same\n**MUST**\n")
        self.assertEqual(sections_with_a_must(text), ["one-two--three", "same", "same-1"])


if __name__ == "__main__":
    unittest.main()
