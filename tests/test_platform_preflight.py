"""make preflight: whether the platform answers before a bootstrap, asked as agent-ro (scripts/platform_preflight.py)."""

import contextlib
import copy
import io
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import platform_preflight as preflight  # noqa: E402

DATA = ROOT / "tests/config"
STORAGE = {"name": "nas01", "ansible_endpoint": "198.18.2.5", "addresses": {"primary": "192.0.2.5", "fs": "198.18.2.5"},
           "synology_nfs_exports": [{"path": "/volume1/vms", "clients": []}, {"path": "/volume1/my media", "clients": []}]}
LIST = "/volume1/vms node01,node02\n/volume1/my media 198.18.2.0/24\n"


class Platform:
    """Answers as the hosts would; `broken` maps a part of 'host command' to an error."""

    def __init__(self, broken=None, exports=LIST):
        self.broken, self.exports, self.asked = broken or {}, exports, []

    def __call__(self, host, command):
        self.asked.append((host, command))
        for part, error in self.broken.items():
            if part in f"{host} {command}":
                return False, error
        return True, self.exports if "showmount" in command else "pong\n" if "python3" in command else ""


class Preflight(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config = Path(folder.name)
        for relative in (preflight.SEGMENTS, preflight.ACCESS, preflight.HYPERVISORS, preflight.INVENTORY):
            self.write(relative, yaml.safe_load((DATA / relative).read_text()))
        self.write(preflight.STORAGE, STORAGE)
        (self.config / "grumpylab-config.yaml").write_text("example: false\n")

    def write(self, relative, data):
        path = self.config / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(data))

    def change(self, relative, change):
        data = yaml.safe_load((self.config / relative).read_text())
        change(data)
        self.write(relative, data)

    def run_it(self, platform, *argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict("os.environ", {"GRUMPYLAB_CONFIG_DIR": str(self.config)}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = preflight.main(list(argv), platform)
        return code, out.getvalue(), err.getvalue()

    def test_everything_answers(self):
        platform = Platform()
        code, out, _ = self.run_it(platform)
        self.assertEqual(code, 0, out)
        for line in ("ok         hypervisor node01: answers", "ok         firewall address 192.0.2.1: answers bastion01.lab.example.net",
                     "ok         NFS from node03: 2 exports there", "ok         host infra01: answers"):
            self.assertIn(line, out)
        self.assertIn(("node01.lab.example.net", "true"), platform.asked)

    def test_appliances_are_named_and_not_asked(self):
        platform = Platform()
        _, out, _ = self.run_it(platform)
        self.assertRegex(out, r"not asked +host fw01a: .*ansible-ping-private")
        self.assertRegex(out, r"not asked +host nas01")
        self.assertFalse([host for host, _ in platform.asked if host.startswith(("fw01", "nas01"))])

    def test_without_hosts_asks_the_platform_only(self):
        code, out, _ = self.run_it(Platform({"infra01": "down"}), "--without-hosts")
        self.assertEqual(code, 0)
        self.assertNotIn("host infra01", out)
        hosts = preflight.group_hosts(yaml.safe_load((self.config / preflight.INVENTORY).read_text()), "all")
        self.assertIn(f"not asked  hosts: {len(hosts)} in the inventory, left out by --without-hosts", out)
        self.assertRegex(out, rf"checks passed; {len(hosts)} not asked, see above\n$")

    def test_the_last_line_counts_what_was_not_asked(self):
        _, out, _ = self.run_it(Platform())
        left = out.count("not asked  ")
        self.assertGreater(left, 0)
        self.assertRegex(out, rf"checks passed; {left} not asked, see above\n$")

    def test_a_hypervisor_outside_the_storage_segment_is_named(self):
        self.change(preflight.HYPERVISORS, lambda data: data["hypervisors"][0]["addresses"].pop("fs"))
        code, out, _ = self.run_it(Platform())
        self.assertEqual(code, 0)
        self.assertIn("not asked  NFS from node01: has no address in the storage segment", out)

    def test_an_inventory_without_hosts_is_said(self):
        self.write(preflight.INVENTORY, {"all": {"children": {"managed_linux": {"hosts": {}}}}})
        platform = Platform()
        code, _, err = self.run_it(platform)
        self.assertEqual((code, platform.asked), (2, []))
        self.assertIn("lists no hosts", err)
        code, out, _ = self.run_it(Platform(), "--without-hosts")
        self.assertEqual(code, 0)
        self.assertIn("not asked  hosts: 0 in the inventory", out)

    def test_a_damaged_file_is_one_sentence(self):
        for relative in (preflight.SEGMENTS, preflight.ACCESS, preflight.HYPERVISORS, preflight.INVENTORY, preflight.STORAGE):
            for damage in (b"a: [1\nb: }secret-text\n", b"a: \xff\n", b"when: 2026-02-31\n"):
                with self.subTest(relative=relative, damage=damage):
                    before = (self.config / relative).read_bytes()
                    (self.config / relative).write_bytes(damage)
                    platform = Platform()
                    code, out, err = self.run_it(platform)
                    self.assertEqual((code, out, platform.asked), (2, "", []), err)
                    self.assertEqual(err.count("\n"), 1, err)
                    self.assertIn(f"preflight: {relative} is not valid YAML", err)
                    self.assertNotIn("secret-text", err)
                    (self.config / relative).write_bytes(before)

    def test_each_failure_shows_and_the_others_are_still_asked(self):
        for part, line in {"node02.lab.example.net true": "FAILED     hypervisor node02: refused",
                           "ping -c": "FAILED     firewall address 192.0.2.1: doesn't answer bastion01.lab.example.net",
                           "node02.lab.example.net ip -4": "FAILED     NFS from node02: refused",
                           "app01.lab.example.net python3": "FAILED     host app01: refused"}.items():
            with self.subTest(part=part):
                code, out, _ = self.run_it(Platform({part: "refused"}))
                self.assertEqual(code, 1)
                self.assertIn(line, out)
                self.assertIn("host workbench02: answers", out)
                self.assertRegex(out, r"preflight: 1 of \d+ checks failed")

    def test_a_missing_export_is_named(self):
        code, out, _ = self.run_it(Platform(exports="/volume1/vms node01\n/volume1/my other *\n"))
        self.assertEqual(code, 1)
        self.assertIn("NFS from node01: missing: /volume1/my media", out)

    def test_the_second_jump_host_is_asked_when_the_first_is_down(self):
        def two(data):
            del data["agent_access_jump_host"]
            data["agent_access_jump_hosts"] = ["bastion01.lab.example.net", "bastion02.lab.example.net"]
        self.change(preflight.ACCESS, two)
        code, out, _ = self.run_it(Platform({"bastion01": "timed out"}))
        self.assertIn("firewall address 192.0.2.1: answers bastion02.lab.example.net", out)
        code, out, _ = self.run_it(Platform({"bastion0": "timed out"}))
        self.assertEqual(code, 1)
        self.assertIn("no jump host to ask from", out)

    def test_nfs_is_asked_from_the_storage_segment_only(self):
        platform = Platform()
        self.run_it(platform)
        commands = [command for host, command in platform.asked if host == "node01.lab.example.net" and "showmount" in command]
        self.assertEqual(len(commands), 1)
        self.assertIn("grep -qw 'src 198.18.2.11'", commands[0])

    def test_what_the_configuration_lacks_is_said_at_once(self):
        changes = {
            preflight.STORAGE: (lambda data: data["addresses"].update(fs="192.0.2.5"), "not an address in the storage segment"),
            preflight.SEGMENTS: (lambda data: data["firewall_ha"].pop("shared_gateway"), "firewall_ha.shared_gateway.primary"),
            f"./{preflight.SEGMENTS}": (lambda data: data["firewall_ha"]["shared_gateway"].update(primary="192.0.2.1; touch /tmp/x"), "is not an IP address"),
            f"./{preflight.HYPERVISORS}": (lambda data: data["hypervisors"].append({"addresses": {}}), "has no name"),
            preflight.HYPERVISORS: (lambda data: data.update(hypervisors=[]), "must list hypervisors"),
        }
        for relative, (change, text) in changes.items():
            with self.subTest(relative=relative):
                before = copy.deepcopy(yaml.safe_load((self.config / relative).read_text()))
                self.change(relative, change)
                platform = Platform()
                code, _, err = self.run_it(platform)
                self.assertEqual((code, platform.asked), (2, []))
                self.assertIn(text, err)
                self.write(relative, before)

    def test_an_example_is_refused(self):
        (self.config / "grumpylab-config.yaml").write_text("example: true\n")
        platform = Platform()
        with self.assertRaises(SystemExit):
            self.run_it(platform)
        self.assertEqual(platform.asked, [])


class Ask(unittest.TestCase):
    def test_it_asks_as_agent_ro_through_agent_ssh(self):
        seen = []

        def runner(argv, **_):
            seen.append(argv)
            return SimpleNamespace(returncode=0, stdout="x", stderr="")
        self.assertEqual(preflight.ask("node01.lab.example.net", "true", runner), (True, "x"))
        self.assertEqual(seen[0][0], str(ROOT / "scripts/agent-ssh"))
        self.assertEqual(seen[0][-2:], ["agent-ro@node01.lab.example.net", "true"])

    def test_the_last_line_of_the_error_is_the_reason(self):
        def runner(*_, **__):
            return SimpleNamespace(returncode=255, stdout="", stderr="banner\nssh: \x1b[31mtimed out\n\n")
        self.assertEqual(preflight.ask("a", "true", runner), (False, "ssh:  [31mtimed out"))

    def test_the_hops_reason_is_shown_and_not_that_ssh_lost_it(self):
        def runner(*_, **__):
            return SimpleNamespace(returncode=255, stdout="", stderr="no route to host\nstdio forwarding failed\nConnection closed by UNKNOWN port 65535\n")
        self.assertEqual(preflight.ask("a", "true", runner), (False, "no route to host"))

    def test_a_host_that_hangs_is_a_failure(self):
        def runner(argv, **_):
            raise subprocess.TimeoutExpired(argv, 1)
        self.assertFalse(preflight.ask("a", "true", runner)[0])


if __name__ == "__main__":
    unittest.main()
