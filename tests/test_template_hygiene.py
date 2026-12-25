"""Template hygiene: the build user is removed last, and the clone test's
sudoers check is exercised with Ansible's templating."""

from pathlib import Path
import base64
import json
import os
import subprocess
import tempfile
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
        self.assertFalse(ok("/boot/initrd.img-7.0.0-48-generic: no list of its files"))
        self.assertFalse(ok())  # nothing looked at

    def test_an_empty_list_of_the_initramfs_is_no_good_one(self):
        """The script itself, with a stand-in for lsinitrd."""
        tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        script = next(t for t in tasks if t["name"] == "Look for a network service in every initramfs")["ansible.builtin.shell"]["cmd"]
        init = "lrwxrwxrwx   1 root root 0 Dec 12 10:00 init -> usr/lib/systemd/systemd\n"
        network = "-rwxr-xr-x   1 root root 9 Dec 12 10:00 usr/lib/systemd/systemd-networkd\n"
        for listing, said in ((init, "0"), (init + network, "1"), ("", "no list of its files"), (network, "no list of its files")):
            with self.subTest(said), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                (root / "initrd.img-7").write_text("x")
                (root / "list").write_text(listing)
                (root / "lsinitrd").write_text(f"#!/bin/sh\ncat {root}/list\n")
                (root / "lsinitrd").chmod(0o755)
                run = subprocess.run(["bash", "-c", script.replace("/boot/", f"{root}/")], capture_output=True, text=True,
                                     env={**os.environ, "PATH": f"{root}:{os.environ['PATH']}"})
                self.assertEqual((run.returncode, run.stdout), (0, f"{root}/initrd.img-7: {said}\n"), run.stderr)

    def test_the_name_that_the_settings_give(self):
        """The part of the network check that finds it, with both forms of cloud-init's settings."""
        network = yaml.safe_load((TEST_PLAYBOOK.parent / "tasks/test-template-network.yml").read_text())
        script = network[0]["ansible.builtin.shell"]["cmd"].split("<<'PY'")[1].split("\n", 1)[1].split("\nPY\n")[0]
        one = {"version": 1, "config": [{"type": "physical", "name": "eth1", "mac_address": "00:00:5e:00:53:02"},
                                        {"type": "physical", "name": "eth0", "mac_address": "00:00:5E:00:53:01"},
                                        {"type": "nameserver", "address": ["192.0.2.53"]}]}
        two = {"network": {"version": 2, "ethernets": {"id0": {"match": {"macaddress": "00:00:5e:00:53:01"}, "set-name": "eth0"}}}}
        for settings, wanted in ((one, "eth0"), (two, "eth0"), ({"version": 1, "config": []}, "")):
            with self.subTest(settings), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                (root / "net/ens18").mkdir(parents=True)
                (root / "net/ens18/address").write_text("00:00:5e:00:53:01\n")
                (root / "settings").write_text(json.dumps(settings))
                run = subprocess.run(["python3", "-", "ens18"], capture_output=True, text=True, input=script.replace(
                    "/sys/class/net", f"{root}/net").replace("/var/lib/cloud/instance/network-config.json", f"{root}/settings"))
                self.assertEqual((run.returncode, run.stdout.strip()), (0, f"wanted: {wanted}".strip()), run.stderr)

    def test_the_clone_is_looked_at_before_and_after_a_restart(self):
        [play] = yaml.safe_load(TEST_PLAYBOOK.read_text())
        first, restart, wait, require, second = play["tasks"][-5:]
        self.assertIn("ansible.builtin.reboot", restart)
        self.assertIn("cloud-init status --wait", wait["ansible.builtin.command"])  # so that a name lost by then is seen
        self.assertEqual(require["ansible.builtin.assert"]["that"], "template_test_second_run.rc in [0, 2]")
        for task in play["tasks"]:  # no wait without an end
            if "--wait" in str(task.get("ansible.builtin.command", "")):
                self.assertTrue(task["ansible.builtin.command"].startswith("timeout {{ template_test_cloud_init_seconds }} "), task["name"])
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
        self.assertTrue(ok("interface: eth0", "wanted: eth0", "cloud-init:"))
        self.assertFalse(ok("interface: ", "wanted: ", "cloud-init:"))
        self.assertFalse(ok("interface: ens18", "wanted: eth0", "cloud-init:"))
        self.assertFalse(ok("interface: eth0", "wanted: ", "cloud-init:"))  # no settings for it were found
        self.assertFalse(ok("interface: eth0", "wanted: eth0", "net[WARNING]: Unable to rename interfaces: [[...]]"))
        self.assertFalse(ok("interface: eth0", "wanted: eth0", "stages.py[WARNING]: Failed to rename devices: ..."))

    @unittest.skipUnless(Templar, "ansible-core is needed")
    def test_settings_that_cannot_be_read_are_named_with_the_reason(self):
        network = yaml.safe_load((TEST_PLAYBOOK.parent / "tasks/test-template-network.yml").read_text())
        script = network[0]["ansible.builtin.shell"]["cmd"]
        fail_msg = network[-1]["ansible.builtin.assert"]["fail_msg"]
        part = script[script.index('reason="$(mktemp)"'):script.index("ip -br address show")]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "net/eth0").mkdir(parents=True)
            (root / "net/eth0/address").write_text("00:00:5e:00:53:01\n")
            for content, reason in ((None, "FileNotFoundError"), ("{", "JSONDecodeError")):
                with self.subTest(reason):
                    if content:
                        (root / "settings").write_text(content)
                    run = subprocess.run(["bash", "-c", "name=eth0; echo interface: $name\n" + part.replace("/sys/class/net", f"{root}/net").replace(
                        "/var/lib/cloud/instance/network-config.json", f"{root}/settings") + "\necho a later error >&2"], capture_output=True, text=True)
                    result = {"stdout_lines": run.stdout.splitlines(), "stderr_lines": run.stderr.splitlines()}
                    self.assertEqual(result["stdout_lines"][:2], ["interface: eth0", "wanted: "])
                    said = render({"template_test_network": result}, fail_msg)
                    self.assertIn("settings can't be read", said)
                    self.assertIn(reason, said.split("[")[0])
                    self.assertNotIn("a later error", said)
        other = {"stdout_lines": ["interface: ens18", "wanted: eth0"], "stderr_lines": ["something else"]}
        said = render({"template_test_network": other}, fail_msg)
        self.assertIn("doesn't have the name", said)
        self.assertNotIn("something else", said)
        # No settings for this interface: the script ran well, so there is no error to show.
        self.assertIn("doesn't have the name", render({"template_test_network": {"stdout_lines": ["interface: eth0", "wanted:"], "stderr_lines": []}}, fail_msg))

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
