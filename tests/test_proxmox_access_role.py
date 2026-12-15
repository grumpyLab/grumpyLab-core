"""The proxmox_access role's check-mode preview must count pending changes."""
from pathlib import Path
import unittest

import yaml
from jinja2 import Environment

ROOT = Path(__file__).resolve().parents[1]
TASKS = ROOT / "orchestration/ansible/roles/proxmox_access/tasks"


def task(path: Path, name: str) -> dict:
    return next(t for t in yaml.safe_load(path.read_text()) if t.get("name") == name)


def evaluate(expression: str, **variables) -> bool:
    env = Environment()
    env.filters["bool"] = lambda value: str(value).lower() in {"1", "true", "yes"}
    return bool(env.compile_expression(" ".join(expression.split()))(**variables))


class ProxmoxAccessPreviewTests(unittest.TestCase):
    EMPTY = {"roles": [], "pools": [], "users": [], "tokens": [], "acls": [], "storage_content": []}

    def test_access_report_is_changed_only_when_something_is_pending(self):
        expression = task(TASKS / "main.yml", "Report the access plan")["changed_when"]
        self.assertFalse(evaluate(expression, proxmox_access_plan=self.EMPTY))
        pending = dict(self.EMPTY, pools=[{"id": "production"}])
        self.assertTrue(evaluate(expression, proxmox_access_plan=pending))

    def test_firewall_report_is_changed_only_when_a_setting_changes(self):
        expression = task(TASKS / "firewall.yml", "Report the firewall plan")["changed_when"]
        self.assertFalse(evaluate(expression, proxmox_access_fw_dc_change=False, proxmox_access_fw_node_change=False))
        self.assertTrue(evaluate(expression, proxmox_access_fw_dc_change=True, proxmox_access_fw_node_change=False))

    def test_apply_commands_still_skip_in_check_mode(self):
        # The preview replaces them in check mode; none may be forced to run.
        for name in ("Create or update custom roles", "Create pools", "Create users",
                     "Create privilege-separated tokens", "Grant ACLs to users and their tokens"):
            self.assertNotIn("check_mode", task(TASKS / "main.yml", name), name)

    def test_pam_users_are_checked_before_any_change(self):
        tasks = yaml.safe_load((TASKS / "main.yml").read_text())
        names = [t.get("name") for t in tasks]
        check = task(TASKS / "main.yml", "Check that PAM-realm users have a Linux account")
        self.assertEqual(check["ansible.builtin.command"]["argv"][:2], ["getent", "passwd"])
        self.assertFalse(check["check_mode"])
        self.assertIn("@pam$", check["loop"])
        self.assertLess(names.index("Require the Linux accounts of PAM-realm users"), names.index("Create users"))


if __name__ == "__main__":
    unittest.main()
