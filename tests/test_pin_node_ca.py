# check-fast: slow (209 s)
"""proxmox-access-bootstrap pins a node's API CA, and again after a rebuild (core#253).

The tasks run for real with ansible-playbook on this machine: a folder stands in for
the node's /etc/pve, and another for the configuration.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import node_pins  # noqa: E402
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
        # A connection opened a moment ago without checking the key must not be reused.
        self.assertIn("-o ControlPath=none", play["vars"]["ansible_ssh_common_args"])
        self.assertNotIn("node_ca_dir", str(play))  # only for these tests


    def test_the_controller_calculates_what_the_operator_compares(self):
        [block] = [task for task in yaml.safe_load(TASKS.read_text()) if "block" in task]
        [task] = [task for task in block["block"] if task.get("register") == "node_ca_fingerprints"]
        self.assertEqual((task["delegate_to"], task["become"]), ("localhost", False))


@unittest.skipUnless(shutil.which("ansible-playbook") and shutil.which("openssl"), "needs ansible-playbook and openssl")
class PinTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.node = self.tmp / "pve"
        (self.node / "local").mkdir(parents=True)
        self.pin = self.tmp / "ca/node01.pem"
        self.install()

    def install(self, name="Test Node CA"):
        """What a new installation makes: a CA of its own, and the API's certificate signed by it."""
        key, ca, leaf = self.tmp / "ca.key", self.node / "pve-root-ca.pem", self.node / "local/pve-ssl.pem"
        openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", ca, "-days", 30,
                "-subj", f"/CN={name}")
        openssl("req", "-newkey", "rsa:2048", "-nodes", "-keyout", self.tmp / "leaf.key", "-out", self.tmp / "leaf.csr",
                "-subj", "/CN=node01.lab.example.net")
        openssl("x509", "-req", "-in", self.tmp / "leaf.csr", "-CA", ca, "-CAkey", key, "-set_serial", 1,
                "-days", 30, "-out", leaf)
        return ca.read_text()

    def play(self, *options, ok=True, env=None, public=None):
        play = [{"hosts": "node01", "gather_facts": False, "tasks": [{"import_tasks": str(TASKS)}],
                 "vars": {} if public is None else {"node_ca_public": True, "node_ca_roots": str(public)}}]
        (self.tmp / "play.yml").write_text(json.dumps(play))
        (self.tmp / "inventory.json").write_text(json.dumps({"all": {"hosts": {"node01": {
            "ansible_connection": "local", "node_ca_dir": str(self.node), "node_ca_pin": str(self.pin)}}}}))
        run = subprocess.run(
            ["ansible-playbook", "-i", str(self.tmp / "inventory.json"), str(self.tmp / "play.yml"), *options],
            cwd=self.tmp, capture_output=True, text=True, timeout=300,
            env={**os.environ, "ANSIBLE_CONFIG": str(ROOT / "orchestration/ansible/ansible.cfg"), "ANSIBLE_NOCOLOR": "1",
                 "ANSIBLE_LOCAL_TEMP": str(self.tmp / "tmp"), "ANSIBLE_HOME": str(self.tmp / "home"), **(env or {})})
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

    def test_a_second_certificate_in_the_pin_is_replaced(self):
        first = (self.node / "pve-root-ca.pem").read_text()
        other = self.install()
        (self.node / "pve-root-ca.pem").write_text(other)
        self.pin.parent.mkdir()
        self.pin.write_text(other + first)  # the right one first: its fingerprint alone looks fine
        self.assertIn("and more certificates in the same file", self.play())
        self.assertEqual(self.pin.read_text(), other)
        self.assertIn("changed=0", self.play())

    def test_the_public_roots_stand_beside_the_nodes_own_ca_and_nothing_else(self):
        roots = ROOT / "metadata/certificates/public-ca-roots.pem"
        first = (self.node / "pve-root-ca.pem").read_text()
        # The API has the public CA's certificate already: the node's own CA is pinned all the same, for the day after a rebuild.
        (self.node / "local/pveproxy-ssl.pem").write_text("the public CA's\n")
        self.play(public=roots)
        own, *public = node_pins.fingerprints(self.pin.read_text())
        self.assertEqual([own], node_pins.fingerprints(first))
        self.assertEqual(public, node_pins.fingerprints(roots.read_text()))
        self.assertIn("changed=0", self.play(public=roots))

        foreign = self.install("A foreign CA")
        (self.node / "pve-root-ca.pem").write_text(foreign)  # as after a rebuild: a new CA of the node's own
        self.pin.write_text(self.pin.read_text() + foreign + first)
        self.assertIn("and more certificates in the same file", self.play(public=roots))
        self.assertEqual(node_pins.fingerprints(self.pin.read_text()), node_pins.fingerprints(foreign) + public)

        (self.node / "local/pveproxy-ssl.pem").unlink()
        self.play()  # the setting is gone: the roots go too
        self.assertEqual(node_pins.fingerprints(self.pin.read_text()), node_pins.fingerprints(foreign))

    def test_a_ca_of_the_nodes_own_store_does_not_vouch_for_the_api(self):
        good, leaf = (self.node / "pve-root-ca.pem").read_text(), self.node / "local/pve-ssl.pem"
        other = self.install("Another CA")  # the API's certificate is now from another CA ...
        (self.node / "pve-root-ca.pem").write_text(good)
        store = self.tmp / "store"  # ... which the system trusts
        store.mkdir()
        (store / "other.pem").write_text(other)
        openssl("rehash", store)
        env = {"SSL_CERT_DIR": str(store)}
        verify = ["openssl", "verify", "-CAfile", str(self.node / "pve-root-ca.pem"), str(leaf)]
        loose = subprocess.run(verify, env={**os.environ, **env}, capture_output=True, text=True)
        self.assertEqual(loose.returncode, 0, loose.stderr)  # so the store is really used
        self.play(ok=False, env=env)
        self.assertFalse(self.pin.exists())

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
