"""More than one agent jump host: the setting, the ProxyCommand, and every place that hops."""

import contextlib
import importlib.machinery
import importlib.util
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
import configuration  # noqa: E402  (the configuration the tests are given)
sys.path.insert(0, str(ROOT / "scripts"))

import agent_access_config  # noqa: E402

loader = importlib.machinery.SourceFileLoader("agent_jump", str(ROOT / "scripts/agent-jump"))
spec = importlib.util.spec_from_loader("agent_jump", loader)
jump = importlib.util.module_from_spec(spec)
loader.exec_module(jump)

TWO = "agent_access_jump_hosts:\n  - gatea.example.test\n  - gateb.example.test\n"


class Replaced(Exception):
    """The process became ssh."""


def setting(text):
    return agent_access_config.jump_hosts(agent_access_config.read_mappings(text))


class SettingTests(unittest.TestCase):
    def test_one_or_several(self):
        self.assertEqual(setting("agent_access_jump_host: gatea.example.test\n"), ["gatea.example.test"])
        self.assertEqual(setting(TWO), ["gatea.example.test", "gateb.example.test"])
        self.assertEqual(setting("agent_access_jump_hosts: [gateb.example.test, gatea.example.test]\n"),
                         ["gateb.example.test", "gatea.example.test"])

    def test_refused_settings(self):
        for text, message in (
                ("", "set agent_access_jump_hosts"),
                ("agent_access_jump_hosts: []\n", "set agent_access_jump_hosts"),
                ("agent_access_jump_host: gatea.example.test\n" + TWO, "not both"),
                ("agent_access_jump_host: gatea\n", "fully qualified"),
                ("agent_access_jump_hosts: [gatea.example.test, -oProxyCommand=id.example.test]\n",
                 "fully qualified"),
                ("agent_access_jump_hosts: [gatea.example.test, gatea.example.test]\n", "twice"),
                ("agent_access_jump_hosts: [gatea.example.test, gateb.example.org]\n", "one domain")):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, message):
                setting(text)

    def test_the_real_setting_is_valid_and_read_like_pyyaml(self):
        text = jump.ACCESS.read_text()
        access = yaml.safe_load(text)
        expected = access.get("agent_access_jump_hosts") or [access["agent_access_jump_host"]]
        self.assertEqual(setting(text), expected)


class JumpHostSourceTests(unittest.TestCase):
    """Where the jump host accepts each account's key from (config-private#378)."""

    def sources(self, text, account="agent-rw"):
        return agent_access_config.jump_host_sources(agent_access_config.read_mappings(text), account)

    def test_a_flow_list_per_account_is_read(self):
        text = "agent_access_jump_host_sources:\n  agent-ro: [192.0.2.10/32]\n  agent-rw: [192.0.2.10/32, 198.51.100.0/24]\n"
        self.assertEqual(self.sources(text), ["192.0.2.10/32", "198.51.100.0/24"])
        self.assertEqual(self.sources(text, "agent-ro"), ["192.0.2.10/32"])

    def test_a_missing_account_or_a_bad_network_is_refused(self):
        for text, message in (("agent_access_jump_host_sources:\n  agent-ro: [192.0.2.10/32]\n", "no list for agent-rw"),
                              ("agent_access_jump_host_sources:\n  agent-rw: [192.0.2.10]\n", "needs a prefix"),
                              ("agent_access_jump_host_sources:\n  agent-rw: [192.0.2.300/32]\n", "is not a network"),
                              ("agent_access_jump_host_sources:\n  agent-rw: [192.0.2.1/24]\n", "is not a network")):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, message):
                self.sources(text)

    def test_the_real_setting_names_both_accounts(self):
        access = agent_access_config.read_mappings(
            configuration.path("metadata/config/private/agent-access.yaml").read_text())
        if "agent_access_jump_host_sources" not in access:
            self.skipTest("this configuration has no jump host sources")
        for account in ("agent-ro", "agent-rw"):
            with self.subTest(account=account):
                self.assertTrue(agent_access_config.jump_host_sources(access, account))


class ValidateTests(unittest.TestCase):
    """make config-validate refuses a list that would break every connection."""

    def errors(self, text):
        loader = importlib.machinery.SourceFileLoader("validate_config", str(ROOT / "scripts/validate-config.py"))
        module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(module)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "metadata/config/private/agent-access.yaml"
            path.parent.mkdir(parents=True)
            path.write_text(text if "agent_access_key_sources" in text else text + "agent_access_key_sources: [192.0.2.20]\n")
            return module.validate_jump_hosts(Path(folder))

    def test_one_domain_is_accepted(self):
        self.assertEqual(self.errors(TWO), [])
        self.assertEqual(self.errors("agent_access_jump_host: gatea.example.test\n"), [])

    def test_another_domain_or_an_address_is_refused(self):
        for entries, message in (("gatea.example.test, gateb.example.org", "one domain"),
                                 ("gatea.example.test, 192.0.2.1", "one domain"),
                                 ("192.0.2.1", "not an IP address"),
                                 ("192.0.2.1, 198.0.2.1", "not an IP address")):
            with self.subTest(entries):
                found = self.errors(f"agent_access_jump_hosts: [{entries}]\n")
                self.assertTrue(found and all(message in error for error in found), found)


    def test_a_bad_address_is_refused(self):
        found = self.errors(TWO + "agent_access_jump_addresses:\n  gatea.example.test: gatea\n")
        self.assertEqual(found, ["agent-access.yaml: agent_access_jump_addresses: gatea.example.test: "
                                 "'gatea' is not an address"])
        self.assertEqual(self.errors(TWO + "agent_access_jump_addresses:\n  gatea.example.test: 192.0.2.10\n"), [])

    KEYS = "agent_access_public_keys:\n  agent-ro:\n    - key: x\n  agent-rw:\n    - key: y\n"

    def test_an_address_that_would_lock_an_account_out_is_refused(self):
        """sshd refuses a key from everywhere when one entry of its from= is wrong."""
        lists = "agent_access_jump_host_sources:\n  agent-ro: [192.0.2.10/32]\n"
        self.assertEqual(self.errors(TWO + self.KEYS + lists + "  agent-rw: [192.0.2.10/32, 198.51.100.0/24]\n"), [])
        for line, message in (("  agent-rw: 192.0.2.10/32\n", "no list for agent-rw"),
                              ("  agent-rw: [198.51.100.0/24, 192.0.2.10/24]\n", "'192.0.2.10/24' is not a network"),
                              ("  agent-rw: [bastion/32]\n", "'bastion/32' is not a network"),
                              ("  agent-rw: [192.0.2.0/255.255.255.0]\n", "is not a network that sshd takes"),
                              ("  agent-rw: [192.0.2.0/0.0.0.255]\n", "is not a network that sshd takes"),
                              ('  agent-rw: ["192.0.2.10/32, 198.51.100.0/24"]\n', "quotes of its own"),
                              ("  agent-rw: [192.0.2.10]\n", "needs a prefix"), ("", "no list for agent-rw")):
            with self.subTest(line=line):
                [error] = self.errors(TWO + self.KEYS + lists + line)
                self.assertIn(message, error)
        for value, message in (("192.0.2.20", "must be a list"), ("[]", "must be a list"),
                               ("[192.0.2.20, 192.0.2.10/24]", "'192.0.2.10/24' is not an address or a network"),
                               ("[192.0.2.0/255.255.255.0]", "that sshd takes"), ("['192.0.2.20, 192.0.2.21']", "quotes of its own")):
            with self.subTest(value=value):
                [error] = self.errors(TWO + f"agent_access_key_sources: {value}\n")
                self.assertIn(message, error)

    def test_config_check_runs_the_same_check(self):
        makefile = (ROOT / "Makefile").read_text()
        recipe = makefile.split("\nconfig-check:\n", 1)[1].split("\n\n", 1)[0]
        self.assertIn("\tpython3 scripts/agent_access_config.py check\n", recipe)
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "config"
            shutil.copytree(ROOT / "tests/config", config, ignore=shutil.ignore_patterns(".terraform"))
            access = config / "metadata/config/private/agent-access.yaml"
            for text, code in ((access.read_text(), 0),
                               (access.read_text() + "agent_access_jump_host_sources:\n  agent-ro: [192.0.2.10/32]\n"
                                                     "  agent-rw: 192.0.2.10/32\n", 1)):
                access.write_text(text)
                result = subprocess.run([sys.executable, str(ROOT / "scripts/agent_access_config.py"), "check"],
                                        capture_output=True, text=True, env={**os.environ, "GRUMPYLAB_CONFIG_DIR": str(config)})
                self.assertEqual(result.returncode, code, result.stderr)
            self.assertIn("no list for agent-rw", result.stderr)


class ProxyTests(unittest.TestCase):
    def run_main(self, args, up=(), text=TWO):
        tried = []

        def reachable(host, *rest, **kwargs):
            tried.append(host)
            return host in up

        execs = []

        def execvp(file, argv):  # like the real one, it does not return
            execs.append((file, argv))
            raise Replaced

        err = io.StringIO()
        status = None
        with mock.patch.object(jump, "reachable", reachable), mock.patch.object(jump.os, "execvp", execvp), \
                mock.patch.object(type(jump.ACCESS), "read_text", lambda self: text), \
                contextlib.redirect_stderr(err):
            try:
                status = jump.main(args)
            except Replaced:
                pass
        return status, tried, execs, err.getvalue()

    def test_the_first_jump_host_that_answers_is_used(self):
        _, tried, execs, err = self.run_main(["-F", "/c/agent_ssh_config", "node01", "22", "agent-ro"],
                                             up=("gateb.example.test",))
        self.assertEqual(tried, ["gatea.example.test", "gateb.example.test"])
        self.assertEqual(execs, [("ssh", ["ssh", "-F", "/c/agent_ssh_config", "-W", "node01:22",
                                          "agent-ro@gateb.example.test"])])
        self.assertIn("gatea.example.test does not answer", err)

    def test_the_first_one_wins_when_both_answer(self):
        _, tried, execs, _ = self.run_main(["-F", "c", "h", "22", "u"],
                                           up=("gatea.example.test", "gateb.example.test"))
        self.assertEqual(tried, ["gatea.example.test"])
        self.assertEqual(execs[0][1][-1], "u@gatea.example.test")

    def test_none_answers(self):
        status, tried, execs, err = self.run_main(["-F", "c", "h", "22", "u"])
        self.assertEqual((status, execs, len(tried)), (255, [], 2))
        self.assertIn("no jump host answers: gatea.example.test, gateb.example.test", err)

    def test_a_key_and_pinned_host_keys_for_ansible(self):
        _, _, execs, _ = self.run_main(["--identity", "/k/agent-rw.key", "--known-hosts", "/c/known_hosts",
                                        "192.0.2.5", "22", "agent-rw"], up=("gatea.example.test",))
        argv = execs[0][1]
        self.assertEqual(argv[:3], ["ssh", "-i", "/k/agent-rw.key"])
        for option in ("IdentitiesOnly=yes", "BatchMode=yes", "StrictHostKeyChecking=yes",
                       "UserKnownHostsFile=/c/known_hosts", "GlobalKnownHostsFile=/dev/null"):
            self.assertIn(option, argv)
        self.assertEqual(argv[-3:], ["-W", "192.0.2.5:22", "agent-rw@gatea.example.test"])

    def test_a_bad_setting_or_bad_arguments_stop_before_any_probe(self):
        status, tried, execs, err = self.run_main(["-F", "c", "h", "22", "u"], text="")
        self.assertEqual((status, tried, execs), (255, [], []))
        for args in (["h", "22", "u"], ["-F", "c", "--identity", "k", "--known-hosts", "f", "h", "22", "u"],
                     ["--identity", "k", "h", "22", "u"]):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit):
                jump.main(args)

    def test_without_name_resolution_the_configured_address_is_used(self):
        text = TWO + "agent_access_jump_addresses:\n  gatea.example.test: 192.0.2.10\n"
        with mock.patch.object(jump, "resolves", lambda host: False):
            _, tried, execs, err = self.run_main(["-F", "/c/agent_ssh_config", "node01", "22", "agent-ro"],
                                                 up=("192.0.2.10",), text=text)
        self.assertEqual(tried, ["192.0.2.10"])
        self.assertEqual(execs, [("ssh", ["ssh", "-F", "/c/agent_ssh_config", "-o", "HostName=192.0.2.10",
                                          "-o", "HostKeyAlias=gatea.example.test", "-W", "node01:22",
                                          "agent-ro@gatea.example.test"])])
        self.assertIn("gatea.example.test does not resolve; trying its configured address 192.0.2.10", err)

    def test_a_name_that_resolves_needs_no_address(self):
        text = TWO + "agent_access_jump_addresses:\n  gatea.example.test: 192.0.2.10\n"
        with mock.patch.object(jump, "resolves", lambda host: True):
            _, tried, execs, _ = self.run_main(["-F", "c", "h", "22", "u"], up=("gatea.example.test",), text=text)
        self.assertEqual(tried, ["gatea.example.test"])
        self.assertNotIn("-o", execs[0][1])

    def test_a_host_without_an_address_is_tried_by_name(self):
        text = TWO + "agent_access_jump_addresses:\n  gatea.example.test: 192.0.2.10\n"
        with mock.patch.object(jump, "resolves", lambda host: False):
            _, tried, execs, _ = self.run_main(["-F", "c", "h", "22", "u"], up=("gateb.example.test",), text=text)
        self.assertEqual(tried, ["192.0.2.10", "gateb.example.test"])
        self.assertEqual(execs[0][1][-1], "u@gateb.example.test")

    def test_bad_addresses_stop_before_any_probe(self):
        for extra in ("agent_access_jump_addresses:\n  gatec.example.test: 192.0.2.10\n",
                      "agent_access_jump_addresses:\n  gatea.example.test: gatea\n"):
            with self.subTest(extra=extra):
                status, tried, execs, err = self.run_main(["-F", "c", "h", "22", "u"], text=TWO + extra)
                self.assertEqual((status, tried, execs), (255, [], []))
                self.assertIn("agent_access_jump_addresses", err)

    def test_the_real_addresses_are_the_key_sources(self):
        # An agent login through the address comes from the same place as through the name.
        access = yaml.safe_load(jump.ACCESS.read_text())
        addresses = agent_access_config.jump_addresses(agent_access_config.read_mappings(jump.ACCESS.read_text()),
                                                       setting(jump.ACCESS.read_text()))
        self.assertEqual(addresses, {k: str(v) for k, v in (access.get("agent_access_jump_addresses") or {}).items()})
        for address in addresses.values():
            self.assertIn(address, [str(s) for s in access["agent_access_key_sources"]])

    def test_resolves_asks_the_resolver(self):
        with mock.patch.object(jump.socket, "getaddrinfo") as lookup:
            self.assertTrue(jump.resolves("gatea.example.test"))
            lookup.side_effect = OSError("no name")
            self.assertFalse(jump.resolves("gatea.example.test"))

    def test_reachable_is_a_short_tcp_connect(self):
        with mock.patch.object(jump.socket, "create_connection") as connect:
            self.assertTrue(jump.reachable("gatea.example.test"))
            connect.assert_called_once_with(("gatea.example.test", 22), timeout=jump.PROBE_SECONDS)
            connect.side_effect = OSError("refused")
            self.assertFalse(jump.reachable("gatea.example.test"))


class UsersTests(unittest.TestCase):
    """Every hop goes through scripts/agent-jump, and the ssh configuration skips every jump host."""

    def test_the_ssh_configuration(self):
        config = (configuration.path("metadata/config/private/ssh/agent_ssh_config")).read_text()
        matches = re.findall(r"^Match !host (\S+)\n\s+ProxyCommand (.+)$", config, re.MULTILINE)
        self.assertEqual(len(matches), 1)
        names, command = matches[0]
        self.assertEqual(set(names.split(",")), set(setting(jump.ACCESS.read_text())))
        self.assertTrue(command.startswith("${GRUMPYLAB_CORE}/scripts/agent-jump -F "), command)
        self.assertTrue(command.endswith(" %h %p %r"), command)
        self.assertIn("export GRUMPYLAB_ROOT GRUMPYLAB_SECRETS_DIR GRUMPYLAB_CORE",
                      (ROOT / "scripts/agent-ssh").read_text())

    def test_every_user_of_the_ssh_configuration_sets_its_variables(self):
        # ssh leaves ${NAME} empty when it is unset: an unset GRUMPYLAB_CORE runs
        # "/scripts/agent-jump" and fails for every host behind a jump host.
        from proxmox_config import ssh_env

        configuration.live_copy(self)  # ssh_env refuses an example configuration
        config = (configuration.path("metadata/config/private/ssh/agent_ssh_config")).read_text()
        needed = set(re.findall(r"\$\{(\w+)\}", config))
        self.assertIn("GRUMPYLAB_CORE", needed)
        self.assertLessEqual(needed, set(ssh_env({}, ROOT)), "ssh_env() leaves some unset")
        self.assertEqual(ssh_env({}, ROOT)["GRUMPYLAB_CORE"], str(ROOT))
        exported = re.search(r"^export (.+)$", (ROOT / "scripts/agent-ssh").read_text(), re.MULTILINE)[1].split()
        self.assertLessEqual(needed, set(exported), "scripts/agent-ssh leaves some unset")
        # Every other script that starts ssh with the configuration takes its environment from ssh_env().
        writes_only = {"sandbox_vms.py": "writes the generated sandbox configuration; used through scripts/agent-ssh"}
        for path in sorted((ROOT / "scripts").iterdir()):
            if path.name in {"agent-ssh", "agent-jump", "proxmox_config.py", *writes_only} or not path.is_file():
                continue
            text = path.read_text(errors="replace")
            if "AGENT_SSH_CONFIG" in text or "agent_ssh_config" in text:
                with self.subTest(script=path.name):
                    self.assertIn("ssh_env(", text)
        self.assertIn("scripts/agent-ssh", (ROOT / "scripts/sandbox_vms.py").read_text())

    def test_the_playbooks(self):
        for name in ("bootstrap-agent-access.yml", "bootstrap-proxmox-access.yml", "tasks/sandbox-host-connection.yml"):
            with self.subTest(playbook=name):
                text = (ROOT / "orchestration/ansible/playbooks" / name).read_text()
                self.assertNotIn("agent_access_jump_host", text)
                self.assertIn("{{ lookup('grumpylab_path', 'scripts/agent-jump') }} --identity {{ agent_access_rw_key_file }}", text)
                self.assertIn("--known-hosts {{ agent_access_known_hosts }} %h %p {{ agent_access_rw_user }}\"",
                              text)


if __name__ == "__main__":
    unittest.main()
