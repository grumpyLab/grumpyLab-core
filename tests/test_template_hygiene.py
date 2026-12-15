"""Template hygiene: the build user is removed last, and the clone test's
sudoers check is exercised with Ansible's templating."""

from pathlib import Path
import base64
import unittest

import yaml

try:
    from ansible.parsing.dataloader import DataLoader
    from ansible.template import Templar, trust_as_template
except ImportError:  # pragma: no cover - the toolbox has ansible-core 2.19+
    Templar = None

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "orchestration/ansible/roles/template_provision"
TEST_PLAYBOOK = ROOT / "orchestration/ansible/playbooks/test-cloud-template.yml"

SUDOERS = """
# Created by cloud-init v. 25.1.4 on Thu, 10 Dec 2026 04:20:00 +0000

# User rules for tmpltest
tmpltest ALL=(ALL) NOPASSWD:ALL
"""


def render(variables, expression):
    def trusted(value):
        return trust_as_template(value) if isinstance(value, str) else value
    return Templar(loader=DataLoader(), variables=variables).template(trusted(expression))


class TemplateHygieneTests(unittest.TestCase):
    def test_build_user_removal_is_the_last_task(self):
        tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        last = tasks[-1]
        self.assertEqual(last["name"], "Remove the build user and cloud-init's sudoers entry")
        script = last["ansible.builtin.shell"]["cmd"]
        self.assertIn("rm -f /etc/sudoers.d/90-cloud-init-users", script)
        self.assertIn('userdel --force "$BUILD_USER"', script)
        self.assertTrue(yaml.safe_load((ROLE / "defaults/main.yml").read_text())["template_provision_remove_build_user"])

    @unittest.skipUnless(Templar, "ansible-core is needed")
    def test_sudoers_check(self):
        [play] = yaml.safe_load(TEST_PLAYBOOK.read_text())
        task = next(t for t in play["tasks"] if t["name"].startswith("Check cloud-init's sudoers entries"))
        that = task["ansible.builtin.assert"]["that"]

        def ok(text):
            content = base64.b64encode(text.encode()).decode()
            return render({"template_test_sudoers": {"content": content}, "template_test_login_user": "tmpltest"},
                          "{{ " + that + " }}")
        self.assertTrue(ok(SUDOERS))
        self.assertFalse(ok(SUDOERS + "\n# User rules for debian\ndebian ALL=(ALL) NOPASSWD:ALL\n"))


if __name__ == "__main__":
    unittest.main()
