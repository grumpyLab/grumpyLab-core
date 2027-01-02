"""A restart that a broken-off run had noted is caught up by the next one (orchestration/ansible/plugins/modules/unread_files.py)."""

from pathlib import Path
import re
import unittest

ROLES = Path(__file__).resolve().parents[1] / "orchestration/ansible/roles"
ASK_THE_SERVICE = {"bind9_server", "firewalld_firewall"}  # they compare with what the running service says


class UnreadFilesTests(unittest.TestCase):
    def test_every_handler_is_also_looked_for(self):
        for role in sorted(path for path in ROLES.iterdir() if path.name not in ASK_THE_SERVICE):
            tasks = [task for path in role.glob("tasks/*.yml") for task in re.split(r"\n\s*- name: ", path.read_text(encoding="utf-8"))]
            noted = {(name, "unread_files:" in task) for task in tasks for name in re.findall(r"\n\s*notify: (.+)", task)}
            self.assertEqual({name for name, _ in noted}, {name for name, looked in noted if looked}, role.name)
