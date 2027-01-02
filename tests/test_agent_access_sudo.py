"""Time-limited agent-rw sudo: the root script, its wrapper, and the role must agree."""

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/agent-access-sudo-grant.sh"
ROLE = ROOT / "orchestration/ansible/roles/agent_access"
EXPIRES = "2026-01-12 21:02:00"
sys.path.insert(0, str(ROOT / "scripts"))

loader = importlib.machinery.SourceFileLoader("agent_access_sudo", str(ROOT / "scripts/agent-access-sudo"))
spec = importlib.util.spec_from_loader("agent_access_sudo", loader)
wrapper = importlib.util.module_from_spec(spec)
loader.exec_module(wrapper)
import typed_confirmation  # noqa: E402  (after the path is set)

# Each stub logs its call, and fails when FAIL names it.
STUB = """#!/bin/bash
name="$(basename "$0")"
echo "$name $*" >>"$STUB_LOG"
[[ "$name $*" != ${FAIL:-none} ]] || exit 1
# Like the real visudo, read the piped file: a reader that exits first breaks the pipe.
[[ "$name $*" != "visudo -cf -" ]] || cat >/dev/null
[[ -e "$SUDOERS" ]] && echo "  (sudo granted)" >>"$STUB_LOG"
case "$name $*" in
  "id -u") echo "${STUB_UID:-0}" ;;
  "date -d +"*) echo "$STUB_EXPIRES" ;;
  "date "*) echo "UTC (UTC+00:00)" ;;
  "hostname -f") echo host.example.test ;;
  "systemctl show "*) echo "${STUB_NEXT-Mon 2026-01-12 21:02:00 UTC}" ;;
esac
exit 0
"""


import configuration  # noqa: E402  (the configuration the tests are given)

# Some targets here reach live systems: run them on a live copy, with fakes only.
def setUpModule():
    configuration.live_copy()


def role_tasks():
    def walk(tasks):
        for task in tasks:
            yield task
            yield from walk(task.get("block", []))
    return list(walk(yaml.safe_load((ROLE / "tasks/main.yml").read_text())))


def role_files():
    """{path: (content, mode)} the role writes for agent-rw, rendered from its templates."""
    environment = jinja2.Environment(keep_trailing_newline=True, undefined=jinja2.StrictUndefined)
    environment.filters["regex_replace"] = lambda value, pattern, new: re.sub(pattern, new, value)
    values = {"agent_access_user": "agent-rw", "agent_access_sudo_expires": EXPIRES,
              "agent_access_uid": 70004, "agent_access_gid": 70004, "agent_access_home_base": "/local/home"}
    facts = next(t["ansible.builtin.set_fact"] for t in role_tasks() if "derived" in t["name"])
    for name in ("agent_access_sudoers_file", "agent_access_expiry_unit"):
        values[name] = environment.from_string(facts[name]).render(values)
    files = {}
    for task in role_tasks():
        template = task.get("ansible.builtin.template")
        if template:
            content = environment.from_string((ROLE / "templates" / template["src"]).read_text()).render(values)
            files[environment.from_string(template["dest"]).render(values)] = (content, int(template["mode"], 8))
            assert (template["owner"], template["group"]) == ("root", "root")
    return files


class GrantScriptTests(unittest.TestCase):
    """Run the real script with its directories and PATH pointed at a temporary tree."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        for name in ("etc/sudoers.d", "etc/systemd/system", "bin"):
            (self.tmp / name).mkdir(parents=True)
        for name in ("id", "getent", "date", "hostname", "systemctl", "visudo"):
            path = self.tmp / "bin" / name
            path.write_text(STUB)
            path.chmod(0o755)
        self.log = self.tmp / "log"
        text = SCRIPT.read_text()
        for old, new in (
            ("\nPATH=/usr/local/sbin:", f"\nPATH={self.tmp}/bin:/usr/local/sbin:"),
            ("\nSUDOERS_DIR=/etc/", f"\nSUDOERS_DIR={self.tmp}/etc/"),
            ("\nUNIT_DIR=/etc/", f"\nUNIT_DIR={self.tmp}/etc/"),
        ):
            self.assertEqual(text.count(old), 1, old)
            text = text.replace(old, new)
        self.script = text
        self.sudoers = self.tmp / "etc/sudoers.d/90-grumpylab-agent-rw"

    def run_script(self, *args, **env):
        self.log.write_text("")
        return subprocess.run(
            ["bash", "-c", self.script, SCRIPT.name, *args], capture_output=True, text=True,
            env={"PATH": os.environ["PATH"], "STUB_LOG": str(self.log), "SUDOERS": str(self.sudoers),
                 "STUB_EXPIRES": EXPIRES, **env})

    def files(self):
        return {"/" + str(path.relative_to(self.tmp)): path
                for path in (self.tmp / "etc").rglob("*") if path.is_file()}

    def test_writes_exactly_the_roles_files(self):
        result = self.run_script("--hours", "72")
        self.assertEqual(result.returncode, 0, result.stderr)
        expected, written = role_files(), self.files()
        self.assertEqual(set(written), set(expected))
        for name, (content, mode) in expected.items():
            with self.subTest(file=name):
                self.assertEqual(written[name].read_text().replace(str(self.tmp), ""), content)
                self.assertEqual(stat.S_IMODE(written[name].stat().st_mode), mode)

    def test_computes_the_expiry_as_the_role_does(self):
        self.run_script("--hours", "72")
        argv = next(t["ansible.builtin.command"]["argv"] for t in role_tasks() if "expiry time" in t["name"])
        expected = " ".join(argv).replace("{{ agent_access_sudo_hours }}", "72")
        self.assertIn(expected, self.log.read_text().splitlines())

    def test_limit_matches_the_role(self):
        validate = next(t["ansible.builtin.assert"]["that"] for t in role_tasks() if "Validate" in t["name"])
        self.assertIn(f"agent_access_sudo_hours | int <= {wrapper.MAX_HOURS}", validate)
        self.assertIn(f"\nMAX_HOURS={wrapper.MAX_HOURS}\n", SCRIPT.read_text())

    def test_prints_host_expiry_and_revoke(self):
        output = self.run_script("--hours", "8").stdout
        self.assertIn("host:    host.example.test", output)
        self.assertIn(f"expires: {EXPIRES} UTC (UTC+00:00)", output)
        self.assertIn("agent-access-sudo-revoke AGENT_SUDO_HOSTS=host.example.test", output)

    def test_hours_limits(self):
        for hours in ("1", "9", "10", "72"):
            with self.subTest(hours=hours):
                self.assertEqual(self.run_script("--hours", hours).returncode, 0)
        self.sudoers.unlink()
        for args in ([], ["--hours"], *(["--hours", h] for h in (
                "", "0", "73", "99", "100", "-1", "08", "1.5", "1h", " 8", "8 hours", "8;id", "a[0]"))):
            with self.subTest(args=args):
                result = self.run_script(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("from 1 to 72", result.stderr)
                self.assertFalse(self.sudoers.exists())

    def test_refuses_without_the_local_account_and_never_creates_it(self):
        result = self.run_script("--hours", "8", FAIL="getent*")
        self.assertIn("no local account agent-rw", result.stderr)
        self.assertIn("getent -s files passwd agent-rw", self.log.read_text())
        self.assertEqual(self.files(), {})
        self.assertNotRegex(SCRIPT.read_text(), r"useradd|adduser|usermod|vipw")

    def test_refuses_without_root(self):
        result = self.run_script("--hours", "8", STUB_UID="1000")
        self.assertIn("run as root", result.stderr)
        self.assertEqual(self.files(), {})

    def test_expiry_runs_before_the_grant(self):
        self.run_script("--hours", "8")
        self.assertEqual(self.run_script("--hours", "8").returncode, 0)  # over an existing grant
        lines = self.log.read_text().splitlines()
        restart = lines.index("systemctl restart grumpylab-agent-rw-sudo-expiry.timer")
        self.assertLess(lines.index("systemctl enable grumpylab-agent-rw-sudo-expiry.timer"), restart)
        # The old grant is gone before any unit changes, and the new one comes last.
        granted = [i for i, line in enumerate(lines) if "sudo granted" in line]
        reload = lines.index("systemctl daemon-reload")
        active = lines.index("systemctl is-active --quiet grumpylab-agent-rw-sudo-expiry.timer")
        self.assertFalse([i for i in granted if reload < i <= active], lines)
        self.assertTrue([i for i in granted if i > active], lines)

    def test_a_failure_leaves_no_sudo(self):
        cases = ({"FAIL": "systemctl daemon-reload"}, {"FAIL": "systemctl enable*"}, {"FAIL": "systemctl restart*"},
                 {"FAIL": "systemctl is-active*"}, {"STUB_NEXT": ""}, {"FAIL": "visudo*sudoers.d*"})
        for env in cases:
            with self.subTest(env=env):
                self.assertEqual(self.run_script("--hours", "8").returncode, 0)
                result = self.run_script("--hours", "8", **env)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("has no sudo on this host", result.stderr)
                self.assertFalse(self.sudoers.exists())
                self.assertEqual(list((self.tmp / "etc/sudoers.d").iterdir()), [])

    def test_invalid_sudoers_changes_nothing(self):
        self.run_script("--hours", "8")
        before = {name: path.read_text() for name, path in self.files().items()}
        result = self.run_script("--hours", "8", FAIL="visudo -cf -", STUB_EXPIRES="2027-01-01 00:00:00")
        self.assertIn("failed validation", result.stderr)
        self.assertEqual({name: path.read_text() for name, path in self.files().items()}, before)

    def test_dry_runs_change_nothing(self):
        for args in (["--hours", "8"], ["--revoke"]):
            with self.subTest(args=args):
                result = self.run_script(*args, "--dry-run")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("dry run, nothing changed", result.stdout)
                self.assertEqual(self.files(), {})
                self.assertNotIn("systemctl", self.log.read_text())

    def test_revoke_removes_everything_and_repeats(self):
        self.run_script("--hours", "8")
        for _ in range(2):
            result = self.run_script("--revoke")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.files(), {})


# A configuration with invented names: two nodes, a jump host, an agent VM, an
# appliance, two directory servers and two other VMs, one of them not pinned.
STAND_IN = {
    "hosts.yml": """all:
  vars:
    ansible_user: robot
  children:
    proxmox:
      hosts:
        node01:
          ansible_host: 192.0.2.11
        node02:
          ansible_host: 192.0.2.12
    appliances:
      hosts:
        nas01:
          ansible_host: 192.0.2.20
    agent_hosts:
      hosts:
        worker01:
    managed_linux:
      hosts:
        dir01:
        dir02:
      children:
        proxmox:
        cloud_vms:
    cloud_vms:
      hosts:
        worker01:
        app01:
        app02:
""",
    "agent-access.yaml": """---
# Stand-in
agent_access_jump_host: gatea.example.test
agent_access_key_sources:
  - 192.0.2.1  # the jump host
agent_access_public_keys:
  agent-rw:
    - key: ssh-ed25519 AAAAstandin
      expires: "2030-01-01"
agent_access_withheld:
  agent_hosts: [agent-rw]
agent_access_exceptions:
  nas01: Appliance
""",
    "infra-vms.yaml": """infra_vms:
  - name: dir01
    roles: [dns-primary, ldap]
  - name: dir02
    roles: [ldap]
  - name: app01
    roles: [dns-secondary]
""",
    "known_hosts": "".join(f"{name}.example.test ssh-ed25519 AAAAstandin\n"
                           for name in ("node01", "node02", "gatea", "worker01", "dir01", "dir02", "app01")),
}


class WrapperTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        for name, text in STAND_IN.items():
            (tmp / name).write_text(text)
        self.key = tmp / "ansible-key"
        self.key.write_text("stand-in\n")
        for attribute, name in (("INVENTORY", "hosts.yml"), ("ACCESS", "agent-access.yaml"),
                                ("INFRA_VMS", "infra-vms.yaml"), ("SSHD", "sshd.yaml"), ("KNOWN_HOSTS", "known_hosts")):
            patcher = mock.patch.object(wrapper, attribute, tmp / name)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.answers = []
        patcher = mock.patch.object(typed_confirmation, "ask", side_effect=lambda question: self.answers.pop(0))
        self.ask = patcher.start()
        self.addCleanup(patcher.stop)

    def main(self, *args, tty=False, environ=None, toolbox=False, **ssh):
        """Run the wrapper with ssh, Ansible and the toolbox replaced by recorders.

        Returns (status, output, calls); a call is (argv, env) for ssh and Ansible,
        and (argv, None) for the hand-off to the toolbox.
        """
        calls = []

        def fake(argv, env):
            calls.append((argv, env))
            return ssh.get("result", (0, f"expires: {EXPIRES} UTC (UTC+00:00)\r\n"))

        def toolbox_run(argv, **kwargs):
            calls.append((argv, None))
            return subprocess.CompletedProcess(argv, ssh.get("toolbox_status", 0))

        environ = {**(environ or {})}
        if toolbox:
            environ.setdefault("GRUMPYLAB_TOOLBOX", "1")
            environ.setdefault("ANSIBLE_PRIVATE_KEY_FILE", str(self.key))
        out = io.StringIO()
        with mock.patch.object(wrapper, "run_teed", fake), mock.patch.object(wrapper.sys, "stdin") as stdin, \
                mock.patch.object(wrapper.subprocess, "run", toolbox_run), \
                mock.patch.dict(os.environ, environ), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            for name in ("GRUMPYLAB_TOOLBOX", "ANSIBLE_PRIVATE_KEY_FILE"):
                if name not in environ:
                    os.environ.pop(name, None)
            stdin.isatty.return_value = tty
            status = wrapper.main(list(args))
        return status, out.getvalue(), calls

    def test_the_hosts_come_from_the_configuration(self):
        hosts = wrapper.known_hosts()
        self.assertEqual({name: host.login for name, host in hosts.items()},
                         {"node01": "root", "node02": "root", "gatea": "operator",
                          "dir01": "ansible", "dir02": "ansible", "app01": "ansible", "app02": "ansible"})
        self.assertEqual(hosts["dir01"].fqdn, "dir01.example.test")
        self.assertEqual(wrapper.refused_hosts(), {
            "worker01": "agent-rw is withheld from the agent_hosts group",
            "nas01": "not a Proxmox node or a VM (inventory group appliances)"})

    def test_the_reader_agrees_with_pyyaml(self):
        def mappings(value):
            """PyYAML's result as the reader gives it: lists of mappings, and nulls, become empty mappings."""
            if isinstance(value, dict):
                return {key: mappings(item) for key, item in value.items()}
            if value is None or isinstance(value, list) and any(isinstance(item, dict) for item in value):
                return {}
            return value
        for text in (STAND_IN["hosts.yml"], STAND_IN["agent-access.yaml"]):
            self.assertEqual(wrapper.read_mappings(text), mappings(yaml.safe_load(text)))

    def test_every_jump_host_gets_the_operator_login(self):
        access = self.tmp / "agent-access.yaml"
        access.write_text(STAND_IN["agent-access.yaml"].replace(
            "agent_access_jump_host: gatea.example.test",
            "agent_access_jump_hosts:\n  - gatea.example.test\n  - gateb.example.test"))
        hosts = wrapper.known_hosts()
        self.assertEqual([h.fqdn for h in hosts.values() if h.login == wrapper.OPERATOR_SUDO],
                         ["gatea.example.test", "gateb.example.test"])
        access.write_text(STAND_IN["agent-access.yaml"] + "agent_access_jump_hosts: [gateb.example.test]\n")
        status, output, calls = self.main("revoke", "--hosts", "node01")
        self.assertEqual((status, calls), (2, []))
        self.assertIn("not both", output)

    def test_refused_hosts(self):
        for hosts, message in (("", "name the hosts"), (" ", "name the hosts"), ("all", "unknown host"),
                               ("proxmox", "unknown host"), ("*", "unknown host"), ("192.0.2.11", "unknown host"),
                               ("node01.example.com", "unknown host"), ("-oProxyCommand=id", "unknown host"),
                               ("node01 node01.example.test", "named twice"),
                               ("worker01", "withheld from the agent_hosts group"),
                               ("worker01.example.test", "withheld"), ("nas01", "not a Proxmox node or a VM"),
                               ("app02", "no pinned host key")):
            for action in (["grant", "--hours", "8"], ["revoke"]):
                with self.subTest(hosts=hosts, action=action):
                    status, output, calls = self.main(*action, f"--hosts={hosts}")
                    self.assertEqual((status, calls), (2, []))
                    self.assertIn(message, output)

    def test_refused_hours(self):
        for hours in ("", "0", "73", "08", "1.5", "-1", "8h"):
            with self.subTest(hours=hours):
                status, _, calls = self.main("grant", "--hosts", "node01", f"--hours={hours}")
                self.assertEqual((status, calls), (2, []))

    def test_a_node_gets_its_grant_from_the_toolbox_as_root(self):
        """ssh itself asks for root's password at the terminal; the address works before there is DNS."""
        for tty in (True, False):
            with self.subTest(tty=tty):
                status, output, calls = self.main("grant", "--hosts", "node01 app01", "--hours", "8", tty=tty, toolbox=True)
                self.assertEqual(status, 0, output)
                argv = calls[0][0]
                self.assertEqual(argv[-2], "root@node01.example.test")
                for option in ("HostName=192.0.2.11", "HostKeyAlias=node01.example.test", "StrictHostKeyChecking=yes"):
                    self.assertIn(option, argv)
                self.assertEqual("BatchMode=yes" in argv, not tty)
                self.assertEqual(calls[1][0][0], "ansible-playbook")

    def test_a_jump_host_that_is_a_vm_goes_through_ansible_in_the_toolbox_only(self):
        inventory = self.tmp / "hosts.yml"
        inventory.write_text(STAND_IN["hosts.yml"].replace("        app01:\n", "        app01:\n        gatea:\n"))
        status, output, calls = self.main("grant", "--hosts", "gatea", "--hours", "8", toolbox=True)
        self.assertEqual(status, 0, output)
        self.assertEqual((len(calls), calls[0][0][0]), (1, "ansible-playbook"))
        status, output, calls = self.main("grant", "--hosts", "gatea", "--hours", "8")
        self.assertEqual(status, 0, output)
        self.assertEqual(calls[0][0][-2], "gatea.example.test")

    def test_refuses_operator_hosts_in_the_toolbox_and_agent_logins(self):
        for hosts, args, toolbox in (("gatea", [], True), ("gatea node01", [], True), ("node01", ["--via", "gatea"], True),
                                     ("gatea", ["--operator", "agent-rw"], False),
                                     ("gatea", ["--operator", "a b"], False)):
            with self.subTest(hosts=hosts, args=args, toolbox=toolbox):
                status, _, calls = self.main("grant", "--hosts", hosts, "--hours", "8", *args, toolbox=toolbox)
                self.assertEqual((status, calls), (2, []))

    def test_ssh_uses_fqdns_pinned_keys_and_the_operator_login(self):
        status, output, calls = self.main("grant", "--hosts", "node01,gatea", "--hours", "8",
                                          "--operator", "someone", environ={"AGENT_RW_TOKEN": "x"})
        self.assertEqual(status, 0, output)
        self.assertEqual([argv[-2] for argv, _ in calls], ["root@node01.example.test", "someone@gatea.example.test"])
        for argv, env in calls:
            for option in ("StrictHostKeyChecking=yes", f'UserKnownHostsFile="{wrapper.KNOWN_HOSTS}"',
                           "GlobalKnownHostsFile=/dev/null", "ControlPath=none", "BatchMode=yes", "ForwardAgent=no"):
                self.assertIn(option, argv)
            self.assertNotIn("-i", argv)
            self.assertLessEqual(set(env), set(wrapper.SSH_ENVIRONMENT))
        self.assertTrue(calls[0][0][-1].startswith("bash -c "))
        self.assertTrue(calls[1][0][-1].startswith("sudo -n bash -c "))
        self.assertIn(f"node01.example.test: granted, until {EXPIRES} UTC (UTC+00:00)", output)

    def test_a_terminal_allows_password_prompts(self):
        _, _, calls = self.main("revoke", "--hosts", "gatea", tty=True)
        argv = calls[0][0]
        self.assertIn("-t", argv)
        self.assertNotIn("BatchMode=yes", argv)
        self.assertTrue(argv[-1].startswith("sudo bash -c "))
        self.assertEqual(argv[-2], "gatea.example.test")

    def test_the_remote_command_survives_the_remote_shell(self):
        host = wrapper.Host("node01", "node01.example.test", wrapper.ROOT_LOGIN)
        argv = wrapper.ssh_argv(host, SCRIPT.read_text(), ["--help"], None, False)
        result = subprocess.run(["sh", "-c", argv[-1]], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Usage: agent-access-sudo-grant.sh --hours N", result.stdout)

    def relay_output(self, *codes):
        hosts = ("node01.example.test", "node02.example.test", "gatea.example.test")
        return "".join(f"expires: {EXPIRES} UTC (UTC+00:00)\r\n== relay: {host} exit {code}\r\n"
                       for host, code in zip(hosts, codes))

    def test_via_a_jump_host_is_one_login(self):
        # grumpyLab-config-private#382: one sudo password for the nodes and the jump host.
        status, output, calls = self.main("grant", "--hosts", "node01 node02 gatea", "--hours", "8",
                                          "--via", "gatea", "--operator", "someone",
                                          result=(0, self.relay_output(0, 0, 0)))
        self.assertEqual(status, 0, output)
        self.assertEqual(len(calls), 1)
        argv = calls[0][0]
        self.assertEqual(argv[-2], "someone@gatea.example.test")
        self.assertTrue(argv[-1].startswith("sudo -n bash -c "))
        for name in ("node01.example.test", "node02.example.test", "StrictHostKeyChecking=yes", "BatchMode=yes"):
            self.assertIn(name, argv[-1])
        for host in ("node01", "node02", "gatea"):
            self.assertIn(f"{host}.example.test: granted, until {EXPIRES} UTC (UTC+00:00)", output)

    def test_via_reports_each_host(self):
        status, output, _ = self.main("revoke", "--hosts", "node01 node02", "--via", "gatea",
                                      result=(0, self.relay_output(0, 255)))
        self.assertEqual(status, 1)
        self.assertIn("node01.example.test: revoked", output)
        self.assertIn("node02.example.test: FAILED (exit 255)", output)
        status, output, _ = self.main("revoke", "--hosts", "node01 node02", "--via", "gatea", result=(255, ""))
        self.assertEqual((status, output.count("not reached through gatea, exit 255")), (1, 2))

    def test_via_takes_only_a_jump_host(self):
        status, output, calls = self.main("grant", "--hosts", "node01", "--hours", "8", "--via", "node02")
        self.assertEqual((status, calls), (2, []))
        self.assertIn("--via takes a jump host", output)

    def test_the_relay_runs_the_script_and_checks_host_keys(self):
        via = wrapper.Host("gatea", "gatea.example.test", wrapper.OPERATOR_SUDO)
        node = wrapper.Host("node01", "node01.example.test", wrapper.ROOT_LOGIN)
        argv = wrapper.relay_argv(via, [node, via], SCRIPT.read_text(), ["--help"], None, False)
        command = argv[-1].removeprefix("sudo -n ")
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "ssh-args"
            fake = Path(folder) / "ssh"
            # Stands in for root's ssh on the jump host: records its options, runs the command here.
            known = Path(folder) / "known-copy"
            # It also keeps a copy of the known-hosts file it was given, before the relay removes it.
            fake.write_text(f'#!/bin/bash\nprintf "%s\\n" "$@" > "{log}"\n'
                            f'for a in "$@"; do case $a in UserKnownHostsFile=*) cp "${{a#*=}}" "{known}";; esac; done\n'
                            'bash -c "${@: -1}"\n')
            fake.chmod(0o755)
            result = subprocess.run(["sh", "-c", command], capture_output=True, text=True,
                                    env={**os.environ, "PATH": f"{folder}:{os.environ['PATH']}"})
            recorded = log.read_text().split()
            copied = known.read_text()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count("Usage: agent-access-sudo-grant.sh --hours N"), 2)
        marks = wrapper.relay_results(result.stdout, [node, via])
        self.assertEqual({host: code for host, (code, _) in marks.items()},
                         {"node01.example.test": 0, "gatea.example.test": 0})
        for option in ("BatchMode=yes", "StrictHostKeyChecking=yes", "UpdateHostKeys=no", "root@node01.example.test"):
            self.assertIn(option, recorded)
        # Only the repository's pinned keys, and only for the relayed node; the file is gone afterwards.
        self.assertIn("GlobalKnownHostsFile=/dev/null", recorded)
        given = next(option.split("=", 1)[1] for option in recorded if option.startswith("UserKnownHostsFile="))
        self.assertFalse(Path(given).exists())
        self.assertEqual(copied, wrapper.pinned_lines(["node01.example.test"]) + "\n")
        self.assertIn("node01.example.test", copied)
        self.assertNotIn("gatea.example.test", copied)

    def test_one_failed_host_does_not_stop_the_rest(self):
        status, output, calls = self.main("grant", "--hosts", "node01 node02", "--hours", "8", result=(255, ""))
        self.assertEqual((status, len(calls)), (1, 2))
        self.assertEqual(output.count("FAILED (exit 255)"), 2)

    def test_vms_are_handed_to_the_toolbox_after_the_ssh_hosts(self):
        status, output, calls = self.main("grant", "--hosts", "app01 node01", "--hours", "8", "--dry-run")
        self.assertEqual(status, 0, output)
        self.assertEqual(calls[0][0][-2], "root@node01.example.test")
        self.assertEqual(calls[1], ([str(wrapper.TOOLBOX), "make", "--no-print-directory", "agent-access-sudo-grant",
                                     "AGENT_SUDO_HOSTS=app01", "HOURS=8", "DRY_RUN=1"], None))
        status, _, calls = self.main("revoke", "--hosts", "app01", toolbox_status=2)
        self.assertEqual(status, 1)
        self.assertEqual(calls[0][0][3:], ["agent-access-sudo-revoke", "AGENT_SUDO_HOSTS=app01"])

    def test_vms_run_the_playbook_in_the_toolbox_as_ansibles_login(self):
        status, output, calls = self.main("revoke", "--hosts", "app01", toolbox=True)
        self.assertEqual(status, 0, output)
        (argv, env), = calls
        self.assertEqual(argv[0], "ansible-playbook")
        self.assertEqual(argv[argv.index("--limit") + 1], "app01")
        self.assertEqual(argv[argv.index("--private-key") + 1], str(self.key))
        self.assertIn("StrictHostKeyChecking=yes", argv[argv.index("--ssh-common-args") + 1])
        self.assertIn(f"UserKnownHostsFile={wrapper.KNOWN_HOSTS}", argv[argv.index("--ssh-common-args") + 1])
        self.assertEqual(json.loads(argv[-1]), {"agent_rw_sudo_args": ["--revoke"]})
        self.assertEqual(env["ANSIBLE_HOST_KEY_CHECKING"], "True")
        self.assertNotIn("-u", argv)  # the login comes from the inventory
        self.assertIn("app01.example.test: revoked", output)
        self.ask.assert_not_called()

    def test_ansibles_key_must_be_there(self):
        for key in ("", "/nonexistent/key"):
            with self.subTest(key=key):
                status, output, calls = self.main("revoke", "--hosts", "app01", toolbox=True,
                                                  environ={"ANSIBLE_PRIVATE_KEY_FILE": key})
                self.assertEqual((status, calls), (2, []))
                self.assertIn("Ansible's key file is missing", output)

    def test_a_directory_server_is_named_and_confirmed_before_a_grant(self):
        self.answers = ["no\n"]
        status, output, calls = self.main("grant", "--hosts", "app01 dir01 dir02", "--hours", "8", toolbox=True)
        self.assertEqual((status, calls), (2, []))
        self.assertIn("dir01, dir02 hold the LDAP directory", output)
        self.assertIn("not confirmed; nothing was changed on the VMs\n", output)
        self.answers = [None]  # no terminal
        self.assertEqual(self.main("grant", "--hosts", "dir02", "--hours", "8", toolbox=True)[::2], (2, []))
        self.answers = ["directory\n"]
        status, output, calls = self.main("grant", "--hosts", "dir01", "--hours", "8", toolbox=True)
        self.assertEqual((status, len(calls)), (0, 1), output)
        self.assertIn("dir01 holds the LDAP directory", output)
        self.assertEqual(self.ask.call_count, 3)

    def test_a_declined_directory_question_does_not_claim_the_ssh_hosts(self):
        # From the operator's machine the nodes and the jump host are changed first; the
        # question comes later, in the toolbox, so its answer can only speak for the VMs.
        status, output, calls = self.main("grant", "--hosts", "dir01 node01", "--hours", "8", toolbox_status=2)
        self.assertEqual(status, 1, output)
        self.assertEqual(calls[0][0][-2], "root@node01.example.test")
        self.assertEqual(calls[1][0][3:5], ["agent-access-sudo-grant", "AGENT_SUDO_HOSTS=dir01"])
        self.answers = ["no\n"]
        status, output, _ = self.main("grant", "--hosts", "dir01", "--hours", "8", toolbox=True)
        self.assertEqual(status, 2)
        self.assertNotRegex(output, r"nothing was changed(?! on the VMs)")

    def test_no_question_for_a_dry_run_a_revoke_or_another_vm(self):
        for args in (["grant", "--hosts", "dir01", "--hours", "8", "--dry-run"], ["revoke", "--hosts", "dir01"],
                     ["grant", "--hosts", "app01", "--hours", "8"]):
            with self.subTest(args=args):
                status, output, calls = self.main(*args, toolbox=True)
                self.assertEqual((status, len(calls)), (0, 1), output)
                self.assertNotIn("LDAP directory", output)
        self.ask.assert_not_called()

    def test_a_host_with_a_key_of_roots_names_what_it_opens_before_a_grant(self):
        entry = "  - name: {}\n    public_key: ssh-ed25519 AAAAstandin\n    addresses: [192.0.2.1]\n    hosts: [{}]\n"
        keys = "sshd:\n  all: {PermitRootLogin: no}\nroot_keys:\n" + entry.format("gatea", "cloud_vms") + entry.format("app01", "app02, proxmox")
        self.assertEqual(wrapper.root_keys(keys), yaml.safe_load(keys)["root_keys"])
        for spelling in ("-  name:", '- "name":', "- 'name':", "- name :", "- &one name:", "- !!str name:", "-\n    name:", "- {name:"):  # never left out
            self.assertRaises(ValueError, wrapper.root_keys, keys + entry.format("app02", "dir01").replace("- name:", spelling))
        wrapper.SSHD.write_text(keys)
        said = "gatea holds a key of root's: root there is also root on app01, app02, node01, and node02.\n"
        for answers, dry, status in (([None], [], 2), (["no\n"], [], 2), (["root\n"], [], 0), ([], ["--dry-run"], 0)):
            self.answers = answers
            got, output, calls = self.main("grant", "--hosts", "gatea node01", "--hours", "8", *dry)
            self.assertEqual((got, len(calls), output.count(said), self.answers), (status, 0 if status else 2, 1, []), output)
        self.answers = ["root\n"]
        self.assertIn("root on app02, node01, and node02.\n", self.main("grant", "--hosts", "app01", "--hours", "8", toolbox=True)[1])
        self.assertNotIn("key of root's", self.main("grant", "--hosts", "node01", "--hours", "8")[1])

    def test_report_lines(self):
        def state(**values):
            return wrapper.describe("\n".join(f"{k}={v}" for k, v in values.items()))
        ends = "Sun 2026-01-11 21:02:00 UTC"
        running = {"LoadState": "loaded", "ActiveState": "active", "NextElapseUSecRealtime": ends,
                   "Now": "Sun 2026-01-11 09:02:00 UTC", "Sudoers": "unreadable"}
        self.assertEqual(state(**running), f"sudo ends {ends} (in 12.0 h)")
        self.assertIn("sudoers file is gone", state(**{**running, "Sudoers": "absent"}))
        lapsed = {**running, "NextElapseUSecRealtime": "", "LastTriggerUSec": ends}
        self.assertEqual(state(**lapsed), f"grant ended {ends}")
        self.assertIn("WARNING", state(**{**lapsed, "Sudoers": "present"}))
        missing = {"LoadState": "not-found", "ActiveState": "inactive", "NextElapseUSecRealtime": ""}
        self.assertEqual(state(**missing), "no expiry timer, so no time-limited grant")
        self.assertIn("UNKNOWN", state())

    def test_report_reads_the_pinned_hosts_as_agent_ro_and_writes_nothing(self):
        self.assertNotRegex(wrapper.REPORT_COMMAND, r"sudo |>|\brm\b|enable|disable|start|stop")
        reply = subprocess.CompletedProcess([], 0, "LoadState=not-found\n", "")
        with mock.patch.object(wrapper.subprocess, "run", return_value=reply) as run, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(wrapper.main(["report"]), 0)
        self.assertEqual([c.args[0][1] for c in run.call_args_list],
                         [f"agent-ro@{name}.example.test" for name in
                          ("app01", "dir01", "dir02", "gatea", "node01", "node02")])


class RealConfigurationTests(unittest.TestCase):
    """The same rules on this lab's configuration, read with PyYAML."""

    def test_nodes_jump_host_and_vms(self):
        inventory = yaml.safe_load(wrapper.INVENTORY.read_text())["all"]["children"]
        access = yaml.safe_load(wrapper.ACCESS.read_text())
        hosts = wrapper.known_hosts()
        jumps = access.get("agent_access_jump_hosts") or [access["agent_access_jump_host"]]
        domain = jumps[0].split(".", 1)[1]
        self.assertEqual({h.name for h in hosts.values() if h.login == wrapper.ROOT_LOGIN},
                         set(inventory["proxmox"]["hosts"]))
        self.assertEqual(sorted(h.fqdn for h in hosts.values() if h.login == wrapper.OPERATOR_SUDO), sorted(jumps))
        agent_vms = set(inventory["agent_hosts"]["hosts"])
        self.assertIn("agent-rw", access["agent_access_withheld"]["agent_hosts"])
        vms = {h.name for h in hosts.values() if h.login == wrapper.ANSIBLE}
        self.assertTrue(vms)
        self.assertFalse(vms & agent_vms)
        self.assertLessEqual(vms, set(inventory["cloud_vms"]["hosts"]) | set(inventory["managed_linux"]["hosts"]))
        self.assertTrue(all(h.fqdn == f"{h.name}.{domain}" for h in hosts.values()))
        pinned = wrapper.pinned_hosts()
        self.assertTrue(all(h.fqdn in pinned for h in hosts.values() if h.login != wrapper.ANSIBLE))
        self.assertEqual(set(wrapper.refused_hosts()) & agent_vms, agent_vms)

    def test_the_reader_agrees_with_pyyaml(self):
        inventory = yaml.safe_load(wrapper.INVENTORY.read_text())["all"]["children"]
        read = wrapper.read_mappings(wrapper.INVENTORY.read_text())["all"]["children"]
        for group in inventory:
            self.assertEqual(wrapper.group_hosts(read[group]), wrapper.group_hosts(inventory[group]), group)
        access = yaml.safe_load(wrapper.ACCESS.read_text())
        read = wrapper.read_mappings(wrapper.ACCESS.read_text())
        for key in ("agent_access_jump_host", "agent_access_jump_hosts", "agent_access_withheld",
                    "agent_access_key_sources"):
            self.assertEqual(read.get(key), access.get(key), key)


class PlaybookTests(unittest.TestCase):
    def test_the_playbook_runs_the_grant_script_on_one_vm_at_a_time(self):
        play, = yaml.safe_load((ROOT / "orchestration/ansible/playbooks/agent-rw-sudo.yml").read_text())
        self.assertTrue(play["become"])
        guard, run = play["tasks"]
        checks = guard["ansible.builtin.assert"]["that"]
        for needed in ("ansible_play_hosts_all | length == 1", "groups['agent_hosts']", "groups['proxmox']",
                       "agent_rw_sudo_args | length > 0"):
            self.assertTrue(any(needed in check for check in checks), needed)
        self.assertEqual(run["ansible.builtin.include_tasks"], "tasks/agent-rw-sudo-run.yml")
        first, _ = yaml.safe_load((ROOT / "orchestration/ansible/playbooks/tasks/agent-rw-sudo-run.yml").read_text())
        command = first["ansible.builtin.script"]["cmd"]
        self.assertIn("lookup('grumpylab_path', 'scripts/agent-access-sudo-grant.sh')", command)
        self.assertIn("agent_rw_sudo_args", command)
        self.assertIn("map('quote')", command)
        self.assertEqual(wrapper.PLAYBOOK, ROOT / "orchestration/ansible/playbooks/agent-rw-sudo.yml")


class GuardTests(unittest.TestCase):
    def test_every_change_prompts_and_none_is_allowed(self):
        """The operator's guard asks before each change; the report is a read as agent-ro."""
        rules = json.loads((ROOT / ".claude/settings.json").read_text())["permissions"]
        self.assertFalse([rule for rule in rules["allow"] if "agent-access" in rule])
        makefile = (ROOT / "Makefile").read_text()
        for action in ("grant", "revoke", "report"):
            self.assertIn(f"\nagent-access-sudo-{action}:", makefile)
            for command in (f"make agent-access-sudo-{action}", f"scripts/agent-access-sudo {action}"):
                payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}}
                result = subprocess.run([sys.executable, str(ROOT / "scripts/agent-guard")], input=json.dumps(payload),
                                        capture_output=True, text=True, check=True)
                self.assertEqual('"ask"' in result.stdout, action != "report", command)

    def test_make_takes_hours_only_from_the_command_line(self):
        command = ["make", "-n", "agent-access-sudo-grant", "AGENT_SUDO_HOSTS=somehost"]
        for extra, expected in (([], '--hours ""'), (["HOURS=8"], '--hours "8"')):
            result = subprocess.run([*command, *extra], cwd=ROOT, capture_output=True, text=True,
                                    env={**os.environ, "HOURS": "72", "MAKEFLAGS": ""})
            self.assertIn(expected, result.stdout, result.stderr)


if __name__ == "__main__":
    unittest.main()
