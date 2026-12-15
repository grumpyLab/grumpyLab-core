"""Links from the core's Markdown lead only to files the public core will have (publication_check.core_link_errors)."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import publication_check  # noqa: E402

SIDES = {
    "README.md": "private",
    "docs/spec.md": "core",
    "docs/other.md": "core",
    "docs/decisions/memo.md": "private",
    "docs/private-notes.md": "private",
    "metadata/config/private/thing.yaml": "private",
    "roles/x/README.md": "core",
    "roles/x/defaults/main.yml": "core",
    ".env.example": "split",
}


class CoreLinkTests(unittest.TestCase):
    def errors(self, files):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in SIDES:
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(files.get(name, "# Title\n"))
            return publication_check.core_link_errors(root, dict(SIDES))

    def test_links_inside_the_core_pass(self):
        self.assertEqual(self.errors({
            "docs/spec.md": "See [other](other.md#a), [the root](../README.md),\n"
                            "[a role's folder](../roles/x/), [a web page](https://example.net/x) and [here](#top).\n",
            "roles/x/README.md": "[defaults](defaults/main.yml)\n",
        }), [])

    def test_links_to_private_files_are_named_with_their_place(self):
        self.assertEqual(self.errors({
            "docs/spec.md": "# Spec\n\n[memo](decisions/memo.md#why) and [the file](../metadata/config/private/thing.yaml)\n",
            "roles/x/README.md": "[notes](../../docs/private-notes.md), [gone](../../docs/missing.md)\n",
            "docs/other.md": "[split](../.env.example)\n",
        }), [
            "docs/other.md:1: ../.env.example (split)",
            "docs/spec.md:3: decisions/memo.md#why (private)",
            "docs/spec.md:3: ../metadata/config/private/thing.yaml (private)",
            "roles/x/README.md:1: ../../docs/private-notes.md (private)",
            "roles/x/README.md:1: ../../docs/missing.md (not a tracked file)",
        ])

    def test_private_files_and_code_blocks_are_not_read(self):
        self.assertEqual(self.errors({
            "docs/private-notes.md": "[memo](decisions/memo.md)\n",
            "docs/spec.md": "```\n[memo](decisions/memo.md)\n```\n",
        }), [])

    def test_a_core_without_the_sides_list_takes_every_tracked_file_as_core(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            (root / "docs/spec.md").write_text("[other](other.md), [gone](missing.md), [untracked](draft.md)\n")
            (root / "docs/other.md").write_text("# Other\n")
            (root / "docs/draft.md").write_text("# Draft\n")
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            subprocess.run(["git", "-C", str(root), "add", "docs/spec.md", "docs/other.md"], check=True)
            self.assertFalse((root / publication_check.SIDES).exists())
            self.assertEqual(publication_check.core_link_errors(root), [
                "docs/spec.md:1: missing.md (not a tracked file)",
                "docs/spec.md:1: draft.md (not a tracked file)",
            ])

    def test_this_repository_passes(self):
        self.assertEqual(publication_check.core_link_errors(ROOT), [])


if __name__ == "__main__":
    unittest.main()
