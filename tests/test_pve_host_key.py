import base64
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from checkout_paths import tree  # noqa: E402
from proxmox_config import Config, ConfigError  # noqa: E402
from pve_fake import FakePve  # noqa: E402
from pve_guest import (GuestError, apply_known_hosts, find_vms, fingerprint, guest_ipv4,  # noqa: E402
                       plan_known_hosts, read_host_key)
import pve_host_key  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
KEY = "ssh-ed25519 " + base64.b64encode(b"guest-key").decode()
OTHER = "ssh-ed25519 " + base64.b64encode(b"other-key").decode()
ED_PATH = "/etc/ssh/ssh_host_ed25519_key.pub"


def interfaces(*addresses):
    return [{"name": "lo", "ip-addresses": [{"ip-address-type": "ipv4", "ip-address": "127.0.0.1"}]},
            {"name": "eth0", "ip-addresses": [{"ip-address-type": "ipv4", "ip-address": a} for a in addresses]
             + [{"ip-address-type": "ipv6", "ip-address": "fe80::1"}]}]


class GuestReadTests(unittest.TestCase):
    def setUp(self):
        self.api = FakePve("node1")
        self.api.add_vm(1053, "infra01", status="running")
        self.api.add_vm(9000, "infra01", template=True)

    def test_reads_and_validates_key(self):
        self.api.files[(1053, ED_PATH)] = KEY + " root@infra01\n"
        self.assertEqual(read_host_key(self.api, "node1", 1053), KEY)
        self.api.files[(1053, ED_PATH)] = "ssh-rsa " + KEY.split()[1]
        self.assertIsNone(read_host_key(self.api, "node1", 1053))
        self.api.files[(1053, ED_PATH)] = "ssh-ed25519 not*base64"
        self.assertIsNone(read_host_key(self.api, "node1", 1053))
        self.api.fail_on = "file-read"
        self.assertIsNone(read_host_key(self.api, "node1", 1053))

    def test_find_vms_skips_templates(self):
        self.assertEqual(find_vms(self.api, "node1", name="infra01"), [1053])
        self.assertEqual(find_vms(self.api, "node1", vmid=1053), [1053])
        self.assertEqual(find_vms(self.api, "node1", name="infra02"), [])

    def test_guest_ipv4_excludes_loopback_and_v6(self):
        self.api.interfaces[1053] = interfaces("192.0.2.53", "169.254.1.1")
        self.assertEqual(guest_ipv4(self.api, "node1", 1053), {"192.0.2.53"})

    def test_fingerprint_matches_openssh_format(self):
        self.assertTrue(fingerprint(KEY).startswith("SHA256:"))
        self.assertNotIn("=", fingerprint(KEY))


class KnownHostsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "known_hosts"
        self.path.write_text("# pinned\ninfra02,192.0.2.54 " + OTHER + "\n")

    def tearDown(self):
        self.tmp.cleanup()

    def test_adds_new_host(self):
        plan = apply_known_hosts(self.path, ["infra01.example", "infra01"], [KEY])
        self.assertEqual(plan.add, [f"infra01.example,infra01 {KEY}"])
        self.assertIn(f"infra01.example,infra01 {KEY}", self.path.read_text())
        self.assertEqual(apply_known_hosts(self.path, ["infra01.example", "infra01"], [KEY]).add, [])

    def test_refuses_changed_key_without_replace(self):
        with self.assertRaises(GuestError):
            apply_known_hosts(self.path, ["infra02"], [KEY])
        self.assertIn(OTHER, self.path.read_text())
        apply_known_hosts(self.path, ["infra02"], [KEY], replace=True)
        text = self.path.read_text()
        self.assertNotIn(OTHER, text)
        self.assertIn(f"infra02 {KEY}", text)
        self.assertIn("# pinned", text)

    def test_other_key_types_do_not_conflict(self):
        rsa = "ssh-rsa " + base64.b64encode(b"rsa").decode()
        plan = plan_known_hosts(self.path.read_text().splitlines(), ["infra02"], [rsa])
        self.assertEqual(plan.conflicts, [])


class StubConfig:
    def __init__(self, root):
        self.root = Path(root)
        self.tree = tree(self.root)

    def hypervisor_names(self):
        return ["node1", "node2", "node3"]


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        (Path(self.tmp.name) / "metadata/config/private/ssh").mkdir(parents=True)
        self.known = Path(self.tmp.name) / "metadata/config/private/ssh/known_hosts"
        self.known.write_text("")
        self.config = StubConfig(self.tmp.name)
        self.apis = {"node1": FakePve("node1"), "node2": FakePve("node2")}
        self.apis["node1"].add_vm(1053, "infra01", status="running")
        self.apis["node1"].files[(1053, ED_PATH)] = KEY + "\n"
        self.apis["node1"].interfaces[1053] = interfaces("192.0.2.53")
        self.out, self.err = [], []

    def tearDown(self):
        self.tmp.cleanup()

    def factory(self, node):
        if node not in self.apis:
            raise ConfigError(f"{node}: no token")
        return self.apis[node]

    def run_cli(self, *argv, resolved=("192.0.2.53",)):
        return pve_host_key.main(list(argv), config=self.config, api_factory=self.factory,
                                 resolve=lambda host: set(resolved), out=self.out.append, err=self.err.append)

    def test_prints_line_without_writing(self):
        self.assertEqual(self.run_cli("infra01.example"), 0)
        self.assertEqual(self.out, [f"infra01.example,infra01,192.0.2.53 {KEY}"])
        self.assertEqual(self.known.read_text(), "")

    def test_write_pins_and_is_idempotent(self):
        self.assertEqual(self.run_cli("infra01.example", "--write"), 0)
        self.assertIn(f"infra01.example,infra01,192.0.2.53 {KEY}", self.known.read_text())
        self.assertEqual(self.run_cli("infra01.example", "--write"), 0)
        self.assertEqual(self.known.read_text().count(KEY), 1)

    def test_ip_not_on_guest_is_not_pinned(self):
        self.assertEqual(self.run_cli("infra01.example", resolved=("192.0.2.99",)), 0)
        self.assertEqual(self.out, [f"infra01.example,infra01 {KEY}"])
        self.assertTrue(any("192.0.2.99" in line for line in self.err))

    def test_not_found_reports_skipped_nodes(self):
        self.assertEqual(self.run_cli("gamma.example"), 1)
        self.assertTrue(any("node3" in line for line in self.err))

    def test_ambiguous_name_needs_node(self):
        self.apis["node2"].add_vm(2053, "infra01", status="running")
        self.assertEqual(self.run_cli("infra01.example"), 1)
        self.assertEqual(self.run_cli("infra01.example", "--node", "node1"), 0)

    def test_changed_key_refused(self):
        self.known.write_text(f"infra01.example,infra01 {OTHER}\n")
        self.assertEqual(self.run_cli("infra01.example", "--write"), 1)
        self.assertIn(OTHER, self.known.read_text())
        self.assertEqual(self.run_cli("infra01.example", "--write", "--replace"), 0)
        self.assertNotIn(OTHER, self.known.read_text())

    def test_json_reports_the_read_and_writes_nothing(self):
        self.known.write_text(f"infra01.example,infra01 {OTHER}\n")
        self.assertEqual(self.run_cli("infra01.example", "--json"), 0)
        data = json.loads(self.out[0])
        self.assertEqual((data["node"], data["vmid"]), ("node1", 1053))
        self.assertEqual(data["names"], ["infra01.example", "infra01", "192.0.2.53"])
        self.assertEqual(data["keys"], [{"key": KEY, "fingerprint": fingerprint(KEY)}])
        self.assertEqual(data["pinned"], [fingerprint(OTHER)])
        self.assertIn(OTHER, self.known.read_text())

    def test_json_refuses_write(self):
        self.assertEqual(self.run_cli("infra01.example", "--json", "--write"), 2)

    def test_blocked_file_reads_are_said_plainly(self):
        real = self.apis["node1"].get

        def get(path, *args):
            if path.endswith("/agent/file-read"):
                raise RuntimeError("500 Agent error: Command guest-file-open has been disabled: the command is not allowed")
            return real(path, *args)

        self.apis["node1"].get = get
        self.known.write_text(f"infra01.example,infra01 {OTHER}\n")
        self.assertEqual(self.run_cli("infra01.example", "--write", "--replace"), 1)
        self.assertIn("node1/1053: file reads through the guest agent are blocked", self.err[-1])
        self.assertEqual((self.out, self.known.read_text()), ([], f"infra01.example,infra01 {OTHER}\n"))

    def test_missing_key_type_fails(self):
        self.assertEqual(self.run_cli("infra01.example", "--type", "rsa"), 1)


class ConfigTests(unittest.TestCase):
    def test_every_node_has_a_host_key_reader(self):
        config = Config(ROOT)
        for node in config.hypervisor_names():
            identity = config.identity(node, "host-key-reader")
            self.assertEqual(identity.token_id, "host-key-reader@pve!grumpylab")


if __name__ == "__main__":
    unittest.main()
