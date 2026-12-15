"""Core files name no file the public core won't have, link or not (publication_check.core_reference_errors)."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import publication_check  # noqa: E402

TRACKER = publication_check.TRACKER
SIDES = {
    "docs/spec.md": "core",
    "docs/runbooks/do-it.md": "core",
    "docs/decisions/memo.md": "private",
    "docs/x-backlog.md": "private",
    "metadata/config/private/thing.yaml": "private",
    "roles/x/tasks/main.yml": "core",
    "scripts/tool.py": "core",
    "notes.md": "private",
}


class CoreReferenceTests(unittest.TestCase):
    def errors(self, files):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in SIDES:
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(files.get(name, "text\n"))
            return publication_check.core_reference_errors(root, dict(SIDES))

    def test_names_of_core_files_and_configuration_paths_pass(self):
        self.assertEqual(self.errors({
            "scripts/tool.py": "# See docs/spec.md and ../docs/runbooks/do-it.md; set metadata/config/private/thing.yaml.\n",
            "roles/x/tasks/main.yml": "fail_msg: Set hosts/infra/infra-vms.yaml (docs/spec.md#a).\n",
        }), [])

    def test_the_tracker_and_non_core_documents_are_found_in_any_file(self):
        self.assertEqual(self.errors({
            "scripts/tool.py": f"# Phase 3 of {TRACKER}; see docs/x-backlog.md.\n",
            "roles/x/tasks/main.yml": "msg: decided in (docs/decisions/memo.md#why)\n",
            "docs/spec.md": "[memo](../docs/decisions/memo.md)\n",
            "notes.md": f"{TRACKER} in a private file is no finding\n",
        }), [
            "docs/spec.md:1: docs/decisions/memo.md (private)",
            "roles/x/tasks/main.yml:1: docs/decisions/memo.md (private)",
            f"scripts/tool.py:1: {TRACKER} (private)",
            "scripts/tool.py:1: docs/x-backlog.md (private)",
        ])

    def test_untracked_names_and_lookalikes_pass(self):
        self.assertEqual(self.errors({
            "scripts/tool.py": "# A test's invented docs/new.md, my-docs/x-backlog.md, and MY_TODO.md.\n",
        }), [])

    def test_a_core_without_the_sides_list_finds_the_tracker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tool.py").write_text(f"# see {TRACKER} and docs/gone.md\n")
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            subprocess.run(["git", "-C", str(root), "add", "tool.py"], check=True)
            self.assertFalse((root / publication_check.SIDES).exists())
            self.assertEqual(publication_check.core_reference_errors(root), [f"tool.py:1: {TRACKER} (private)"])

    def test_this_repository_passes(self):
        self.assertEqual(publication_check.core_reference_errors(ROOT), [])


if __name__ == "__main__":
    unittest.main()
