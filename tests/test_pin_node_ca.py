"""proxmox-access-bootstrap pins a node's API CA, and again after a rebuild (core#253).

The tasks run for real with ansible-playbook on this machine: a folder stands in for
the node's /etc/pve, and another for the configuration.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
PLAYBOOKS = ROOT / "orchestration/ansible/playbooks"
TASKS = PLAYBOOKS / "tasks/pin-node-ca.yml"


def openssl(*words):
    subprocess.run(["openssl", *map(str, words)], check=True, capture_output=True)


class BootstrapTests(unittest.TestCase):
    def test_the_bootstrap_pins_the_ca_over_its_checked_connection(self):
        [play] = yaml.safe_load((PLAYBOOKS / "bootstrap-proxmox-access.yml").read_text())
        names = [task["name"] for task in play["pre_tasks"]]
        [pin] = [task for task in play["pre_tasks"] if task.get("ansible.builtin.import_tasks") == "tasks/pin-node-ca.yml"]
        self.assertLess(names.index("Require a place for the node's CA where the tools look for it"), names.index(pin["name"]))
        self.assertIn("StrictHostKeyChecking=yes", play["vars"]["ansible_ssh_common_args"])
        self.assertNotIn("node_ca_dir", str(play))  # only for these tests


@unittest.skipUnless(shutil.which("ansible-playbook") and shutil.which("openssl"), "needs ansible-playbook and openssl")
class PinTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.node = self.tmp / "pve"
        (self.node / "local").mkdir(parents=True)
        self.pin = self.tmp / "ca/node01.pem"
        self.install()

    def install(self):
        """What a new installation makes: a CA of its own, and the API's certificate signed by it."""
        key, ca, leaf = self.tmp / "ca.key", self.node / "pve-root-ca.pem", self.node / "local/pve-ssl.pem"
        openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", ca, "-days", 30,
                "-subj", "/CN=Test Node CA")
        openssl("req", "-newkey", "rsa:2048", "-nodes", "-keyout", self.tmp / "leaf.key", "-out", self.tmp / "leaf.csr",
                "-subj", "/CN=node01.lab.example.net")
        openssl("x509", "-req", "-in", self.tmp / "leaf.csr", "-CA", ca, "-CAkey", key, "-set_serial", 1,
                "-days", 30, "-out", leaf)
        return ca.read_text()

    def play(self, *options, ok=True):
        play = [{"hosts": "node01", "gather_facts": False, "tasks": [{"import_tasks": str(TASKS)}]}]
        (self.tmp / "play.yml").write_text(json.dumps(play))
        (self.tmp / "inventory.json").write_text(json.dumps({"all": {"hosts": {"node01": {
            "ansible_connection": "local", "node_ca_dir": str(self.node), "node_ca_pin": str(self.pin)}}}}))
        run = subprocess.run(
            ["ansible-playbook", "-i", str(self.tmp / "inventory.json"), str(self.tmp / "play.yml"), *options],
            cwd=self.tmp, capture_output=True, text=True, timeout=300,
            env={**os.environ, "ANSIBLE_CONFIG": str(ROOT / "orchestration/ansible/ansible.cfg"), "ANSIBLE_NOCOLOR": "1",
                 "ANSIBLE_LOCAL_TEMP": str(self.tmp / "tmp"), "ANSIBLE_HOME": str(self.tmp / "home")})
        self.assertEqual(run.returncode == 0, ok, run.stdout + run.stderr)
        return run.stdout

    def test_first_run_second_run_and_rebuild(self):
        self.assertIn("would write", self.play("--check"))
        self.assertFalse(self.pin.exists())
        first = (self.node / "pve-root-ca.pem").read_text()
        output = self.play()
        self.assertIn("Pinned: nothing", output)
        self.assertEqual(self.pin.read_text(), first)
        self.assertIn("changed=0", self.play())
        # The same certificate, written by hand with other line ends, is the same pin.
        self.pin.write_text(first.replace("\n", "\r\n"))
        self.assertIn("changed=0", self.play())

        second = self.install()
        self.pin.write_text(first)
        self.play("--check")
        self.assertEqual(self.pin.read_text(), first)
        output = self.play()
        self.assertEqual(self.pin.read_text(), second)
        self.assertEqual(output.count("sha256 Fingerprint="), 2, output)
        self.assertIn("in a pull request", output)

    def test_what_is_not_the_apis_ca_is_never_pinned(self):
        self.pin.parent.mkdir()
        self.pin.write_text("the old pin\n")
        ca = self.node / "pve-root-ca.pem"
        good = ca.read_text()
        key = (self.tmp / "ca.key").read_text()
        ca.write_text(good + key)  # more than a certificate
        self.assertIn("not one certificate", self.play(ok=False))
        leaf = (self.node / "local/pve-ssl.pem").read_text()
        self.install()
        (self.node / "local/pve-ssl.pem").write_text(leaf)  # signed by another CA
        self.play(ok=False)
        (self.node / "local/pveproxy-ssl.pem").write_text(leaf)  # the API has a certificate of its own
        self.assertIn("was not changed", self.play())
        self.assertEqual(self.pin.read_text(), "the old pin\n")


if __name__ == "__main__":
    unittest.main()
