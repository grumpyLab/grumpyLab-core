"""What `make yaml-lint` reads (.yamllint). The other parts of `make check` run beside it."""

from pathlib import Path
import re
import unittest

from yamllint.config import YamlLintConfig

ROOT = Path(__file__).resolve().parents[1]


class YamlLintTests(unittest.TestCase):
    def setUp(self):
        self.config = YamlLintConfig(file=str(ROOT / ".yamllint"))

    def test_it_never_reads_the_collections_that_make_installs(self):
        """The install deletes and writes them again while yamllint walks the checkout (#193)."""
        target = re.search(r"^certificates-collection:.*\n(?:\t.*\n)+", (ROOT / "Makefile").read_text(), re.MULTILINE)
        [folder] = re.findall(r"collection install .* -p (\S+)", target[0])
        for start in ("", "./"):  # yamllint gets "." and names what it finds "./..."
            self.assertTrue(self.config.is_file_ignored(f"{start}{folder}/ansible_collections/a/b/examples/c.yml"))

    def test_it_reads_our_own_files(self):
        for name in ("./orchestration/ansible/playbooks/converge-base.yml", "./metadata/virtual-machines/images/cloud-images.yaml"):
            self.assertTrue((ROOT / name).is_file(), name)
            self.assertFalse(self.config.is_file_ignored(name), name)


if __name__ == "__main__":
    unittest.main()
