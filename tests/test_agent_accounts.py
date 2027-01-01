"""agent-ro and agent-rw on every host: no playbook and no host may miss them,
their keys are data in the repository, and an ordinary converge leaves sudo alone."""

import contextlib
from datetime import date
import importlib.machinery
import importlib.util
import io
import ipaddress
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
import configuration  # noqa: E402  (the configuration the tests are given)
import checkout_paths  # noqa: E402  (on the path through configuration)
PLAYBOOKS = ROOT / "orchestration/ansible/playbooks"
ROLES = ROOT / "orchestration/ansible/roles"
STEP = "agent_accounts"


def load(path):
    return yaml.safe_load(configuration.path(path).read_text())


def script(name):
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), str(ROOT / "scripts" / name))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


ACCESS = load("metadata/config/private/agent-access.yaml")
SHARED = load("metadata/config/shared/defaults/agent-access.yaml")


def role_order(play):
    """The roles a play applies, in order, whether listed under roles or included."""
    names = [r if isinstance(r, str) else r["role"] for r in play.get("roles", [])]
    for task in play.get("tasks", []):
        include = task.get("ansible.builtin.include_role") or task.get("ansible.builtin.import_role")
        if include and include.get("tasks_from", "main") == "main":
            names.append(include["name"])
    return names


def plays(path):
    return [p for p in yaml.safe_load(path.read_text()) or [] if "hosts" in p]


def described_hosts(node):
    """Names of everything with an address of its own in a hosts/ file."""
    if isinstance(node, dict):
        if "name" in node and ("address" in node or "ansible_endpoint" in node):
            yield node["name"]
        node = list(node.values())
    if isinstance(node, list):
        for item in node:
            yield from described_hosts(item)


def covered_hosts():
    """Hosts that get the accounts: those of the base, and those that a first-login playbook sets up."""
    groups = {name: group or {} for name, group in load("metadata/inventory/private/hosts.yml")["all"]["children"].items()}
    managed = groups["managed_linux"]
    hosts = set(managed["hosts"]) | {host for child in managed["children"] for host in groups[child]["hosts"]}
    return hosts | {load("metadata/config/private/agent-sandbox.yaml")["outer"]["name"]}


# The Make targets here reach live systems: run them on a live copy, with fakes only.
def setUpModule():
    configuration.live_copy()


class CoverageTests(unittest.TestCase):
    """tests/test_ansible_layers.py proves that every playbook for a managed host runs the base."""

    def test_the_accounts_are_in_the_base_and_the_first_login_playbooks(self):
        for name in ("converge-base.yml", "bootstrap-agent-access.yml", "converge-sandbox-host.yml"):
            self.assertIn(STEP, role_order(plays(PLAYBOOKS / name)[-1]), name)

    def test_every_described_host_is_covered_or_excepted_with_a_reason(self):
        hosts = {name for group in load("metadata/inventory/private/hosts.yml")["all"]["children"].values()
                 for name in group.get("hosts") or {}}
        for path in sorted((configuration.path("hosts")).rglob("*.y*ml")):
            names = set(described_hosts(yaml.safe_load(path.read_text())))
            self.assertTrue(names, f"{path}: no host found; teach described_hosts its shape")
            hosts |= names
        exceptions = ACCESS["agent_access_exceptions"]
        self.assertTrue(all(reason.strip() for reason in exceptions.values()))
        self.assertEqual(hosts - covered_hosts() - set(exceptions), set(),
                         "these hosts are neither in managed_linux nor excepted")
        self.assertEqual(covered_hosts() & set(exceptions), set(), "excepted, but covered")

    @configuration.real_configuration
    def test_every_described_host_of_an_installation_too(self):
        """The same question in make config-check, which runs only marked tests; the mark alone would skip the example."""
        self.test_every_described_host_is_covered_or_excepted_with_a_reason()

    def test_infrastructure_vms_have_the_address_of_their_own_file(self):
        hosts = load("metadata/inventory/private/hosts.yml")["all"]["children"]["managed_linux"]["hosts"]
        infra = {vm["name"]: {"ansible_host": vm["address"]} for vm in load("hosts/infra/infra-vms.yaml")["infra_vms"]}
        self.assertEqual(hosts, infra)

    def test_the_tests_would_notice(self):
        self.assertEqual(list(described_hosts({"vms": [{"name": "new01", "address": "192.0.2.1"}]})), ["new01"])
        self.assertIn(load("hosts/infra/infra-vms.yaml")["infra_vms"][0]["name"], covered_hosts())
        self.assertNotIn("new01", covered_hosts())


def inside(source, networks):
    """Whether the address or network lies in one of the networks. IPv4 and IPv6 can't be compared with each other."""
    source = ipaddress.ip_network(source)
    return any(source.version == network.version and source.subnet_of(network) for network in networks)


class KeyTests(unittest.TestCase):
    def test_sshguard_never_blocks_the_addresses_agents_come_from(self):
        """Every agent login to a host comes from the jump host, so a block there locks agents out."""
        allowed = [ipaddress.ip_network(entry) for entry in load("metadata/config/shared/defaults/legacy-baseline.yaml")["common_baseline_sshguard_whitelist"]]
        for source in ACCESS["agent_access_key_sources"]:
            self.assertTrue(inside(source, allowed), source)

    def test_a_network_of_the_other_ip_version_is_passed_over(self):
        allowed = [ipaddress.ip_network(entry) for entry in ("::1", "192.0.2.0/24")]
        self.assertTrue(inside("192.0.2.7", allowed))
        self.assertFalse(inside("198.51.100.7", allowed))

    def test_every_account_has_one_or_two_dated_public_keys(self):
        keys = ACCESS["agent_access_public_keys"]
        self.assertEqual(set(keys), {account["user"] for account in SHARED["agent_access_accounts"]})
        bodies = []
        for user, entries in keys.items():
            self.assertIn(len(entries), (1, 2), user)
            for entry in entries:
                self.assertRegex(entry["key"], r"^ssh-ed25519 [A-Za-z0-9+/=]+ \S+$")
                self.assertIsInstance(entry["expires"], str)
                date.fromisoformat(entry["expires"])
                bodies.append(entry["key"].split()[1])
        self.assertEqual(len(bodies), len(set(bodies)), "each account has its own key")

    def test_hosts_do_not_enforce_the_date_and_the_home_is_a_setting(self):
        defaults = yaml.safe_load((ROLES / "agent_access/defaults/main.yml").read_text())
        self.assertEqual((defaults["agent_access_key_expiry"], {"agent_access_home_base", "agent_access_shell"} & set(defaults)), ("", set()))
        self.assertNotIn("agent_access_key_expiry", (ROLES / STEP / "tasks/main.yml").read_text())

    def test_warning_starts_14_days_before(self):
        expiry = script("agent-key-expiry")
        config = {"agent_access_public_keys": {"agent-ro": [{"key": "k", "expires": "2027-03-31"}]}}
        self.assertEqual(expiry.warnings(config, date(2027, 3, 16)), [])
        self.assertIn("(in 14 days)", expiry.warnings(config, date(2027, 3, 17))[0])
        self.assertIn("stopped working on 2027-03-31", expiry.warnings(config, date(2027, 3, 31))[0])

    def test_the_warning_gives_a_command_the_core_has(self):
        expiry = script("agent-key-expiry")
        config = {"agent_access_public_keys": {"agent-ro": [{"key": "k", "expires": "2027-03-31"}]}}
        self.assertTrue(expiry.warnings(config, date(2027, 3, 31))[0].endswith(expiry.RENEW))
        self.assertRegex((ROOT / "Makefile").read_text(), r"(?m)^env-set:")
        self.assertEqual(script("env_set.py").parse_args(["agent-keys", "new"]).action, "new")

    def test_config_check_ends_with_the_warning_and_check_does_not_run_it(self):
        makefile = (ROOT / "Makefile").read_text()
        recipe = lambda goal: re.search(rf"^{goal}:.*\n((?:\t.*\n)+)", makefile, re.M)[1]
        self.assertTrue(recipe("config-check").rstrip().endswith("scripts/agent-key-expiry"))
        self.assertNotIn("agent-key-expiry", recipe("check"))

    def test_the_test_data_gives_no_warning_whatever_its_dates(self):
        expiry = script("agent-key-expiry")
        test_data = checkout_paths.Tree(ROOT, ROOT / "tests/config")
        self.assertTrue(checkout_paths.example(test_data.config))
        self.assertEqual(expiry.main(test_data, date(2999, 1, 1)), [])
        result = subprocess.run([ROOT / "scripts/agent-key-expiry"], capture_output=True, text=True, check=False,
                                env={**os.environ, checkout_paths.CONFIG_VARIABLE: str(test_data.config)})
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_a_real_configuration_warns_within_14_days(self):
        expiry = script("agent-key-expiry")
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder)
            (config / checkout_paths.MARKER).write_text("example: false\n")
            access = config / expiry.ACCESS
            access.parent.mkdir(parents=True)
            access.write_text(yaml.safe_dump({"agent_access_public_keys": {
                "agent-ro": [{"key": "k", "expires": "2027-03-31"}],
                "agent-rw": [{"key": "l", "expires": "2027-06-30"}]}}))
            real = checkout_paths.Tree(ROOT, config)
            self.assertEqual(expiry.main(real, date(2027, 3, 16)), [])
            lines = expiry.main(real, date(2027, 3, 20))
            self.assertEqual(len(lines), 1)
            self.assertIn("agent-ro SSH key stops working on 2027-03-31 (in 11 days)", lines[0])


class RoleTests(unittest.TestCase):
    def test_only_the_bootstrap_playbooks_touch_sudo(self):
        """An ordinary converge leaves a running grant alone."""
        self.assertEqual(yaml.safe_load((ROLES / STEP / "defaults/main.yml").read_text())["agent_accounts_sudo_hours"], "")
        users = {p.name for p in PLAYBOOKS.glob("*.yml") if "agent_accounts_sudo_hours" in p.read_text()}
        self.assertEqual(users, {"bootstrap-agent-access.yml", "converge-sandbox-host.yml", "test-agent-accounts.yml"})

    def test_only_agent_ro_joins_groups_and_only_log_groups(self):
        groups = {a["user"]: a.get("groups", []) for a in SHARED["agent_access_accounts"]}
        self.assertEqual(groups, {"agent-ro": ["systemd-journal", "adm"], "agent-rw": []})

    def test_agent_rw_is_withheld_from_the_agent_vms_only(self):
        self.assertEqual(ACCESS["agent_access_withheld"], {"agent_hosts": ["agent-rw"]})


class MakeTests(unittest.TestCase):
    def make(self, target, *args):
        return subprocess.run(["make", "-n", target, *args], cwd=ROOT, capture_output=True, text=True,
                              check=False, env={**os.environ, "MAKEFLAGS": ""}).stdout

    def test_agent_access_converge_is_the_accounts_tag_of_the_base(self):
        output = self.make("agent-access-converge", "AGENT_ACCESS_HOSTS=infra01 infra02", "ANSIBLE_CHECK=1")
        self.assertRegex(output, r'converge-base\.yml \\\n\s+--tags agent_accounts --limit "infra01,infra02" -e base_serial=1')
        self.assertIn("-o StrictHostKeyChecking=yes", output)
        self.assertIn("--check --diff", output)
        self.assertNotIn("--check", self.make("agent-access-converge", "AGENT_ACCESS_HOSTS=infra01"))

    def test_both_targets_refuse_to_run_without_a_limit(self):
        for target in ("agent-access-converge", "base-converge"):
            self.assertIn('[[ -n "" ]] ||', self.make(target), target)
        output = self.make("base-converge", "LIMIT=infra01")
        self.assertIn('--limit "infra01"', output)
        self.assertIn("-o StrictHostKeyChecking=yes", output)


class LoginCheckTests(unittest.TestCase):
    def setUp(self):
        self.check = script("agent-login-check")
        # An invented pinned host instead of this installation's known_hosts.
        known = Path(self.enterContext(tempfile.TemporaryDirectory())) / "known_hosts"
        known.write_text("infra01.lab.example.net,infra01,192.0.2.53 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample\n")
        pinned = self.check.pinned_name
        self.enterContext(mock.patch.object(self.check, "pinned_name", lambda name: pinned(name, known)))

    def run_check(self, stdout="", returncode=0, host="infra01"):
        reply = subprocess.CompletedProcess([], returncode, stdout, "agent-ro@x: Permission denied (publickey).\n")
        out = io.StringIO()
        with mock.patch.object(self.check.subprocess, "run", return_value=reply) as run, contextlib.redirect_stdout(out):
            return self.check.main([host]), out.getvalue(), run.call_args

    def test_logs_in_as_agent_ro_by_fqdn_without_sudo(self):
        status, output, call = self.run_check("user=agent-ro\ngroups=agent-ro adm\nlogs=yes\n")
        self.assertEqual((status, output), (0, "PASS infra01: login works; system logs readable\n"))
        argv = call.args[0]
        self.assertEqual(argv[0], str(ROOT / "scripts/agent-ssh"))
        self.assertIn("agent-ro@infra01.lab.example.net", argv)
        self.assertNotIn("sudo", argv[-1])

    def test_fails_on_a_refused_login_an_admin_group_and_an_unpinned_host(self):
        self.assertEqual(self.run_check(returncode=255)[0], 1)
        status, output, _ = self.run_check("user=agent-ro\ngroups=agent-ro sudo\nlogs=yes\n")
        self.assertEqual(status, 1, output)
        status, output, call = self.run_check(host="unknown01")
        self.assertEqual((status, call), (1, None))
        self.assertIn("no pinned host key", output)


if __name__ == "__main__":
    unittest.main()
