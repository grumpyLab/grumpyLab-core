"""The top-level folders are the ones the structure specification names (grumpyLab-core#320)."""

from pathlib import Path
import re
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import checkout_paths  # noqa: E402

SPECIFICATION = ROOT / "docs/specifications/repository-structure-specification.md"
LAYOUT = ROOT / "metadata/configuration-layout.tsv"
SIDES = {"core", "configuration", "both"}


def named(text: str) -> dict[str, str]:
    """The table's folders and their side."""
    section = text.split("\n## Top-level folders\n", 1)[1].split("\n## ", 1)[0]
    found = {}
    for first, side in re.findall(r"(?m)^\| (`[^|]*`) \| (\w+) \|", section):
        for folder in re.findall(r"`([^`]+)/`", first):
            if folder in found:
                raise ValueError(f"{folder}/ is in the table twice")
            found[folder] = side
    return found


def top_folders(paths) -> set[str]:
    return {path.split("/", 1)[0] for path in paths if "/" in path}


def committed() -> list[str]:
    done = subprocess.run(["git", "-c", "safe.directory=*", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True, check=True)
    return [path for path in done.stdout.split("\0") if path]


class RepositoryStructureTests(unittest.TestCase):
    def setUp(self):
        self.folders = named(SPECIFICATION.read_text())

    def side(self, *sides):
        return {folder for folder, side in self.folders.items() if side in sides}

    def test_the_table_is_read(self):
        self.assertGreaterEqual(len(self.folders), 10)
        self.assertLessEqual(set(self.folders.values()), SIDES)

    def test_the_cores_folders_are_the_ones_named(self):
        self.assertEqual(top_folders(committed()), self.side("core", "both"),
                         "a top-level folder needs a row in docs/specifications/repository-structure-specification.md, and a row needs its folder")

    def test_a_configurations_paths_are_in_folders_named_for_it(self):
        layout = [line.split("\t")[0] for line in LAYOUT.read_text().splitlines() if line and not line.startswith("#")]
        paths = [path for path in (*layout, *(prefix + "/" for prefix in checkout_paths.CONFIG_PATHS)) if not path.startswith("*")]
        self.assertLessEqual(top_folders(path for path in paths if not path.startswith(checkout_paths.MARKER)),
                             self.side("configuration", "both"))

    def test_scripts_holds_no_unit_tests(self):
        scripts = [path for path in committed() if path.startswith("scripts/")]
        self.assertEqual([path for path in scripts if Path(path).name.startswith("test_")
                          or re.search(r"(?m)^class \w+\(unittest\.TestCase\)", (ROOT / path).read_text(errors="replace"))], [])


if __name__ == "__main__":
    unittest.main()
