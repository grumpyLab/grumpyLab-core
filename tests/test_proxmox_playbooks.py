# check-fast: slow (over 20 s in make check; make check-fast leaves it out)
"""Render the expressions in validate-proxmox.yml with Ansible's templating,
so the checks are exercised without a Proxmox host."""

import contextlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ansible_play  # noqa: E402
from ansible_play import Templar  # noqa: E402

# Templar's renders, checked again through one real play at the end (tearDownModule).
RECORDER = ansible_play.Recorder()

ROOT = Path(__file__).resolve().parents[1]
import configuration  # noqa: E402  (the configuration the tests are given)
PLAYBOOKS = ROOT / "orchestration/ansible/playbooks"
# The tests' own invented configuration (tests/config), never this installation's.
NODES = ROOT / "tests/config/hosts/hypervisors/proxmox-standalone-nodes.yaml"

PVESM = """Name                       Type     Status           Total            Used       Available        %
local                       dir     active       100000000        10000000        90000000   10.00%
local-lvm               lvmthin     active       400000000       100000000       300000000   25.00%
nfs-nas01-vms               nfs   inactive               0               0               0    0.00%
"""


def render(variables, expression):
    return RECORDER.render(variables, expression)


def tasks(playbook):
    [play] = [p for p in yaml.safe_load((PLAYBOOKS / playbook).read_text())
              if "tasks" in p and p["hosts"] != "localhost" and p["name"] != "Require the checked connection to each Proxmox node"]
    return play, {t["name"]: t for t in play["tasks"]}


@unittest.skipUnless(Templar, "ansible-core is needed")
class ValidateProxmoxTests(unittest.TestCase):
    def setUp(self):
        self.play, self.tasks = tasks("validate-proxmox.yml")
        self.vars = {**yaml.safe_load(NODES.read_text()), **self.play["vars"]}

    def node(self, hostname, **extra):
        return render({**self.vars, "inventory_hostname": hostname, **extra}, "{{ proxmox_validate_node }}")

    def test_node_lookup(self):
        self.assertEqual(self.node("node02")["ansible_endpoint"], "192.0.2.12")
        self.assertEqual(self.node("sbx-vm-pve", sandbox_guest=True)["storage"], ["local"])
        self.assertFalse(self.node("sbx-vm-pve"))

    def test_storage_index(self):
        expression = self.tasks["Index the storage status"]["ansible.builtin.set_fact"]["proxmox_validate_storage"]
        lines = PVESM.splitlines()
        storage = render({"proxmox_validate_pvesm": {"stdout_lines": lines}}, expression)
        self.assertEqual(storage, {"local": "active", "local-lvm": "active", "nfs-nas01-vms": "inactive"})

    def test_nfs_storages_come_from_the_type_column(self):
        expression = self.tasks["Index the storage status"]["ansible.builtin.set_fact"]["proxmox_validate_nfs_storages"]
        lines = PVESM.splitlines() + [""]
        self.assertEqual(render({"proxmox_validate_pvesm": {"stdout_lines": lines}}, expression), ["nfs-nas01-vms"])

    def test_the_playbook_names_no_storage(self):
        self.assertNotIn("nfs-", (PLAYBOOKS / "validate-proxmox.yml").read_text())

    def test_version_check(self):
        that = self.tasks["Check the Proxmox VE major version"]["ansible.builtin.assert"]["that"]
        variables = {"proxmox_validate_pveversion": {"stdout": "pve-manager/9.0.4/0123456789abcdef (running kernel: 6.1.0-1-pve)"},
                     "proxmox_validate_node": {"proxmox_version": "9.0.1"}}
        self.assertTrue(render(variables, "{{ " + that + " }}"))
        variables["proxmox_validate_node"] = {"proxmox_version": "8.4"}
        self.assertFalse(render(variables, "{{ " + that + " }}"))

    def test_bridge_check(self):
        that = self.tasks["Check the bridges"]["ansible.builtin.assert"]["that"]
        facts = {"interfaces": ["vmbr0", "vmbr2"],
                 "vmbr0": {"type": "bridge", "ipv4": {"address": "192.0.2.11", "prefix": "24"}},
                 "vmbr2": {"type": "bridge"}}

        def ok(key, value):
            variables = {"ansible_facts": facts, "item": {"key": key, "value": value}}
            return all(render(variables, "{{ " + condition + " }}") for condition in that)
        self.assertTrue(ok("vmbr0", {"address": "192.0.2.11/24"}))
        self.assertTrue(ok("vmbr2", {"port": "none"}))
        self.assertFalse(ok("vmbr0", {"address": "192.0.2.12/24"}))
        self.assertFalse(ok("vmbr1", {"address": "198.18.2.11/24"}))

    def test_converge_ends_with_validation(self):
        plays = yaml.safe_load((PLAYBOOKS / "converge-proxmox-node.yml").read_text())
        [base] = [p for p in plays if p.get("ansible.builtin.import_playbook") == "converge-base.yml"]
        self.assertEqual(base["vars"]["base_hosts"], "proxmox")
        self.assertEqual(plays[-1]["ansible.builtin.import_playbook"], "validate-proxmox.yml")

    def test_the_nodes_are_reached_as_the_read_write_account_but_sandbox_guests_are_not(self):
        plays = yaml.safe_load((PLAYBOOKS / "converge-proxmox-node.yml").read_text())
        self.assertEqual(plays[1]["hosts"], "localhost")
        self.assertEqual(plays[1]["tasks"][0]["ansible.builtin.import_tasks"], "tasks/proxmox-agent-rw-connection.yml")
        connect = {t["name"]: t for t in yaml.safe_load((PLAYBOOKS / "tasks/proxmox-agent-rw-connection.yml").read_text())}
        task = connect["Connect to each node as the read-write account through the jump host"]
        self.assertEqual(task["when"], "not (hostvars[item].sandbox_guest | default(false) | bool)")
        arguments = task["ansible.builtin.add_host"]["ansible_ssh_common_args"]
        for option in ("StrictHostKeyChecking=yes", "GlobalKnownHostsFile=/dev/null", "scripts/agent-jump"):
            self.assertIn(option, arguments)
        # The same connection as the access bootstrap.
        bootstrap = yaml.safe_load((PLAYBOOKS / "bootstrap-proxmox-access.yml").read_text())
        self.assertIn("scripts/agent-jump", str(bootstrap))
        validate = yaml.safe_load((PLAYBOOKS / "validate-proxmox.yml").read_text())
        self.assertEqual(validate[0]["tasks"][-1]["when"], "proxmox_validate_hosts | default('proxmox') == 'proxmox'")

    def test_the_base_leaves_out_what_a_proxmox_node_must_not_have(self):
        [play] = yaml.safe_load((PLAYBOOKS / "converge-base.yml").read_text())
        for groups, expected in ((["managed_linux", "proxmox"], False), (["cloud_vms", "managed_linux"], True)):
            variables = {"group_names": groups}
            self.assertEqual(render(variables, play["vars"]["common_baseline_manage_unattended_upgrades"]), expected)
            self.assertEqual(render(variables, "{{ " + play["roles"][0]["when"] + " }}"), expected)


# Some targets here reach live systems: run them on a live copy, with fakes only.
_LIVE = contextlib.ExitStack()


def setUpModule():
    # ansible-playbook runs for real: it must stop before it connects, and ssh stays guarded.
    configuration.live_copy(_LIVE, fakes={"ansible-playbook": configuration.passthrough("ansible-playbook")})


def tearDownModule():
    _LIVE.close()
    RECORDER.check()


@unittest.skipUnless(shutil.which("ansible-playbook") and shutil.which("make"), "needs ansible-playbook and make")
class LimitedRunTests(unittest.TestCase):
    """A run limited to one node keeps its checked connection, or stops before connecting (core#115).

    The inventory is invented: node01 at a documentation address, whose own login could
    reach nothing (ProxyCommand=false). No run here reaches the jump host or a node.
    """

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.inventory = self.tmp / "inventory.json"
        self.inventory.write_text(json.dumps({"proxmox": {"hosts": {"node01": {
            "ansible_host": "192.0.2.10", "ansible_ssh_common_args": "-o ProxyCommand=false"}}}}))
        (self.tmp / "agent-rw.key").write_text("invented\n")

    def limit_args(self, target):
        """The --limit the make target passes for the operator's approved command."""
        run = subprocess.run(["make", "-n", target, "PROXMOX_LIMIT=node01"], cwd=ROOT, capture_output=True, text=True,
                             env={**os.environ, "GRUMPYLAB_ENV_FILE": os.devnull})
        self.assertEqual(run.returncode, 0, run.stderr)
        [limit] = re.findall(r'--limit "([^"]+)"', run.stdout)
        return ["--limit", limit]

    def play(self, playbook, *args):
        return subprocess.run(
            ["ansible-playbook", "-i", str(self.inventory), str(playbook), *args],
            cwd=ROOT, capture_output=True, text=True, timeout=300,
            env={**os.environ, "ANSIBLE_CONFIG": str(ROOT / "orchestration/ansible/ansible.cfg"),
                 "ANSIBLE_NOCOLOR": "1", "AGENT_RW_SSH_PRIVATE_KEY_FILE": str(self.tmp / "agent-rw.key")})

    def test_both_targets_keep_the_connection_play_in_their_limit(self):
        for target in ("ansible-validate-proxmox", "proxmox-converge"):
            with self.subTest(target):
                self.assertEqual(self.limit_args(target), ["--limit", "localhost,node01"])

    def test_with_the_targets_limit_the_connection_is_set_and_the_check_passes(self):
        # The real connection play and the real check, without the plays that would connect.
        plays = yaml.safe_load((PLAYBOOKS / "validate-proxmox.yml").read_text())
        connect = plays[0]
        connect["tasks"][0]["ansible.builtin.import_tasks"] = str(PLAYBOOKS / "tasks/proxmox-agent-rw-connection.yml")
        check = yaml.safe_load((PLAYBOOKS / "validate-proxmox-connection.yml").read_text())
        playbook = self.tmp / "connect-and-check.yml"
        playbook.write_text(yaml.safe_dump([connect, *check], sort_keys=False))
        run = self.play(playbook, *self.limit_args("ansible-validate-proxmox"))
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("Connect to each node as the read-write account through the jump host", run.stdout)
        self.assertRegex(run.stdout, r"node01\s*: ok=1 .*unreachable=0\s+failed=0")

    def test_a_limit_without_localhost_stops_both_playbooks_before_connecting(self):
        for playbook in ("validate-proxmox.yml", "converge-proxmox-node.yml"):
            with self.subTest(playbook):
                run = self.play(PLAYBOOKS / playbook, "--limit", "node01")
                self.assertNotEqual(run.returncode, 0)
                self.assertIn("the checked connection (tasks/proxmox-agent-rw-connection.yml) was not", run.stdout)
                self.assertNotIn("UNREACHABLE", run.stdout)
                self.assertNotIn("Gathering Facts", run.stdout)
                self.assertRegex(run.stdout, r"node01\s*: ok=[01] .*unreachable=0\s+failed=1")

    def test_a_converge_is_for_one_node(self):
        # The converge's own first play, alone: nothing that would connect comes after it.
        first = yaml.safe_load((PLAYBOOKS / "converge-proxmox-node.yml").read_text())[0]
        playbook = self.tmp / "one-node.yml"
        playbook.write_text(yaml.safe_dump([first], sort_keys=False))
        host = {"ansible_host": "192.0.2.250", "ansible_ssh_common_args": "-o ProxyCommand=false"}
        self.inventory.write_text(json.dumps({"proxmox": {"hosts": {"node01": host, "node02": host}}}))
        run = self.play(playbook, "--limit", "localhost,node02")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        for limit in ("localhost,proxmox", "all", "localhost,node01,node02"):
            with self.subTest(limit):
                run = self.play(playbook, "--limit", limit)
                self.assertNotEqual(run.returncode, 0)
                self.assertIn("One node at a time (PROXMOX_LIMIT=NODE), not node01, node02", run.stdout + run.stderr)
                self.assertNotIn("UNREACHABLE", run.stdout)

    def test_a_sandbox_guest_keeps_its_own_connection(self):
        check = yaml.safe_load((PLAYBOOKS / "validate-proxmox-connection.yml").read_text())
        playbook = self.tmp / "check.yml"
        playbook.write_text(yaml.safe_dump(check, sort_keys=False))
        run = self.play(playbook, "-e", "sandbox_guest=true")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)


if __name__ == "__main__":
    unittest.main()
