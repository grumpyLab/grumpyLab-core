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

    def test_no_initramfs_with_a_network_reaches_a_template(self):
        tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        names = [task["name"] for task in tasks]
        order = [names.index(name) for name in (
            "Keep the network out of the initramfs", "Upgrade packages (apt)", "Install template packages",
            "Build every kernel's initramfs without the network", "Look for a network service in every initramfs", "Require that none has one")]
        self.assertEqual(order, sorted(order))  # the setting before a new kernel comes, the build after it
        conf = tasks[order[0]]["ansible.builtin.copy"]
        self.assertTrue(conf["dest"].startswith("/etc/dracut.conf.d/"))  # a file, so that it holds for later kernels
        self.assertIn('omit_dracutmodules+=" net-lib systemd-networkd "', conf["content"])

    @unittest.skipUnless(Templar, "ansible-core is needed")
    def test_the_initramfs_check(self):
        tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        that = next(t for t in tasks if t["name"] == "Require that none has one")["ansible.builtin.assert"]["that"]

        def ok(*lines):
            return all(render({"template_provision_initramfs": {"stdout_lines": list(lines)}}, "{{ " + condition + " }}") for condition in that)
        self.assertTrue(ok("/boot/initrd.img-7.0.0-48-generic: 0", "/boot/initrd.img-7.0.0-50-generic: 0"))
        self.assertFalse(ok("/boot/initrd.img-7.0.0-48-generic: 0", "/boot/initrd.img-7.0.0-50-generic: 10"))
        self.assertFalse(ok())  # nothing looked at

    def test_the_clone_is_looked_at_before_and_after_a_restart(self):
        [play] = yaml.safe_load(TEST_PLAYBOOK.read_text())
        first, restart, wait, second = play["tasks"][-4:]
        self.assertIn("ansible.builtin.reboot", restart)
        self.assertEqual(wait["ansible.builtin.command"], "cloud-init status --wait")  # so that a name lost by then is seen
        self.assertEqual({t["ansible.builtin.include_tasks"] for t in (first, second)}, {"tasks/test-template-network.yml"})
        network = yaml.safe_load((TEST_PLAYBOOK.parent / "tasks/test-template-network.yml").read_text())
        for condition in network[-1]["ansible.builtin.assert"]["that"]:
            self.assertIsInstance(condition, str)

    @unittest.skipUnless(Templar, "ansible-core is needed")
    def test_the_name_check(self):
        network = yaml.safe_load((TEST_PLAYBOOK.parent / "tasks/test-template-network.yml").read_text())
        that = network[-1]["ansible.builtin.assert"]["that"]

        def ok(*lines):
            result = {"stdout_lines": list(lines), "stdout": "\n".join(lines)}
            return all(render({"template_test_network": result}, "{{ " + condition + " }}") for condition in that)
        self.assertTrue(ok("interface: eth0", "cloud-init:"))
        self.assertFalse(ok("interface: ", "cloud-init:"))
        self.assertFalse(ok("interface: ens18", "net[WARNING]: Unable to rename interfaces: [[...]]"))
        self.assertFalse(ok("interface: ens18", "stages.py[WARNING]: Failed to rename devices: ..."))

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
