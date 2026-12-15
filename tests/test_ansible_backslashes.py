"""Backslashes in the patterns of playbooks and roles.

Ansible reads a string inside {{ }} and one inside a condition differently:

- In {{ }} both backslashes of '\\\\.' stay, so the pattern asks for a backslash.
- In a condition (when, that, failed_when, ...) '\\b' becomes a backspace.

Either way the pattern matches nothing and no error says so. A class such as
[.] avoids both. In YAML's double quotes, '\\\\.' is one backslash and fine.
"""

from pathlib import Path
import re
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONDITIONS = {"when", "that", "failed_when", "changed_when", "until"}
# What a string in a condition turns into another character; \\n, \\r and \\t stay what they mean.
ESCAPES = re.compile(r"(?<!\\)(?:\\\\)*\\[abfvxuUN0-7]")


def problems(text: str) -> list[str]:
    found = []

    def walk(node, key):
        if isinstance(node, yaml.MappingNode):
            for name, value in node.value:
                walk(value, name.value)
        elif isinstance(node, yaml.SequenceNode):
            for value in node.value:
                walk(value, key)
        elif key in CONDITIONS:
            if ESCAPES.search(node.value):
                found.append(f"line {node.start_mark.line + 1}: one backslash in a condition")
        elif any("\\\\" in part for part in re.findall(r"{{.*?}}|{%.*?%}", node.value, re.S)):
            found.append(f"line {node.start_mark.line + 1}: two backslashes in {{{{ }}}}")

    for document in yaml.compose_all(text, Loader=yaml.SafeLoader):
        if document is not None:
            walk(document, None)
    return found


class BackslashTests(unittest.TestCase):
    def test_both_mistakes_are_found(self):
        self.assertEqual(len(problems("a: >-\n  {{ x is search('/key\\\\.pem$') }}\n")), 1)
        self.assertEqual(len(problems("that:\n  - x is search('\\b(ldap)\\b')\n")), 1)

    def test_right_patterns_pass(self):
        for text in ("a: >-\n  {{ x is search('/key\\.pem$') }}\n", 'a: "{{ x is search(\'key\\\\.pem\') }}"\n',
                     "that:\n  - x is search('\\\\b(ldap)\\\\b')\n", "failed_when: x is search('task \\\\S+ runs')\n",
                     "cmd: |\n  sed 's/a\\\\.b//' {{ file }}\n"):
            with self.subTest(text):
                self.assertEqual(problems(text), [])

    def test_playbooks_and_roles(self):
        files = sorted(path for path in (ROOT / "orchestration/ansible").rglob("*") if path.suffix in (".yml", ".yaml"))
        self.assertGreater(len(files), 50)
        found = [f"{path.relative_to(ROOT)} {problem}" for path in files for problem in problems(path.read_text())]
        self.assertEqual(found, [])
