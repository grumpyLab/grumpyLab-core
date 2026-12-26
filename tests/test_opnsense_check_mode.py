"""The firewall check works in check mode: its API reads run, and configure-opnsense.yml --check passes.

ansible.builtin.uri doesn't run in check mode unless told to, so the reads were skipped and
the CARP check saw no VIP at all. Every uri task in validate-opnsense.yml is a GET with
check_mode: false. The run below uses the test data and a fake API on 127.0.0.1 (extra vars
override the address and the pinned CA): no request leaves this machine.
"""

from datetime import datetime, timedelta, timezone
import http.server
import ipaddress
import json
import os
from pathlib import Path
import ssl
import subprocess
import tempfile
import threading
import unittest

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
import yaml

import configuration

ROOT = configuration.ROOT
PLAYBOOKS = ROOT / "orchestration/ansible/playbooks"
DATA = configuration.TEST_DATA
PAIR = yaml.safe_load((DATA / "hosts/firewalls/firewall-pair.yaml").read_text())


POLICY = yaml.safe_load((DATA / "metadata/config/private/firewall-policy.yaml").read_text())
ALIASES_PLAY = yaml.safe_load((PLAYBOOKS / "opnsense-aliases.yml").read_text())[0]
ALIAS_SEARCH = ALIASES_PLAY["vars"]["opnsense_aliases_search_path"]
# The firewall's answer when it holds exactly the test data's aliases, in the search's format.
SAME_ROWS = [{"uuid": f"u{index}", "enabled": "1", "name": alias["name"], "type": alias["type"],
              "content": ",".join(alias["content"]), "description": alias["description"]}
             for index, alias in enumerate(POLICY["aliases"])]


def uri_tasks(playbook="validate-opnsense.yml"):
    plays = yaml.safe_load((PLAYBOOKS / playbook).read_text())
    return [task for play in plays for task in play.get("tasks", []) if "ansible.builtin.uri" in task]


def certificate(folder: Path) -> tuple[Path, Path]:
    """A self-signed certificate for 127.0.0.1, which the run pins as the API's CA."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
            .sign(key, hashes.SHA256()))
    cert_file, key_file = folder / "api.pem", folder / "api.key"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    return cert_file, key_file


def fake_api(cert_file: Path, key_file: Path, state: str, aliases=None) -> http.server.HTTPServer:
    """The paths the plays read, with every metadata VIP in `state`, and the alias rows given."""
    answers = {
        ALIAS_SEARCH: {"rows": SAME_ROWS if aliases is None else aliases},
        "/api/core/system/status": {"status": "ok"},
        "/api/diagnostics/interface/get_vip_status": {
            "rows": [{"subnet": f"{vip['address']}/24", "status": state} for vip in PAIR["vip"]["addresses"]]},
        "/api/routes/gateway/status": {"items": [{"name": "WAN_GW", "status": "none"}]},
    }

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = json.dumps(answers.get(self.path, {})).encode()
            self.send_response(200 if self.path in answers else 404)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_file, key_file)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class UriTaskTests(unittest.TestCase):
    def test_every_api_call_is_a_read_that_runs_in_check_mode(self):
        for playbook, count in (("validate-opnsense.yml", 3), ("opnsense-aliases.yml", 1)):
            tasks = uri_tasks(playbook)
            self.assertEqual(len(tasks), count, playbook)
            for task in tasks:
                with self.subTest(task=task["name"]):
                    self.assertEqual(task["ansible.builtin.uri"]["method"], "GET")
                    self.assertIs(task.get("check_mode"), False)
                    self.assertTrue(task["ansible.builtin.uri"]["validate_certs"])


def run_play(config: Path, folder: Path, playbook: str, node: str, server, cert_file: Path, check: bool = True):
    """The playbook against the fake API, on one node, with the test credentials only."""
    url = f"https://127.0.0.1:{server.server_address[1]}"
    extra = {"opnsense_validate_base_url": url, "opnsense_validate_ca_file": str(cert_file),
             "opnsense_aliases_base_url": url, "opnsense_aliases_ca_file": str(cert_file)}
    return subprocess.run(
        ["ansible-playbook", "-i", str(config / "metadata/inventory/private/hosts.yml"), *(["--check"] if check else []),
         "--limit", node, "-e", json.dumps(extra), str(PLAYBOOKS / playbook)],
        capture_output=True, text=True, check=False, cwd=folder,
        env={**os.environ, "OPNSENSE_API_KEY": "test-key", "OPNSENSE_API_SECRET": "test-secret",
             "ANSIBLE_CONFIG": str(ROOT / "orchestration/ansible/ansible.cfg")})


MASTER = min(PAIR["nodes"], key=lambda node: node["carp_advskew"])["name"]
BACKUP = max(PAIR["nodes"], key=lambda node: node["carp_advskew"])["name"]


class PlayTestCase(unittest.TestCase):
    def setUp(self):
        # A temporary copy of the test data marked live, with no credential in the environment
        # and every network tool a failing stub; ansible-playbook itself runs.
        self.config = configuration.live_copy(self, {"ansible-playbook": configuration.passthrough("ansible-playbook")})
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cert_file, self.key_file = certificate(self.folder)

    def serve(self, state: str, aliases=None):
        server = fake_api(self.cert_file, self.key_file, state, aliases)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def run_on(self, playbook: str, node: str, server, check: bool = True):
        result = run_play(self.config, self.folder, playbook, node, server, self.cert_file, check)
        self.assertEqual(result.returncode, 0, result.stdout[-3000:] + result.stderr[-2000:])
        return " ".join(result.stdout.split())  # long messages are wrapped


class ConfigureCheckModeTests(PlayTestCase):
    def test_its_check_passes_on_each_node_against_a_fake_api(self):
        for node in [node["name"] for node in PAIR["nodes"]]:
            server = self.serve("master" if node == MASTER else "backup")
            with self.subTest(node=node):
                stdout = self.run_on("configure-opnsense.yml", node, server)
                self.assertRegex(stdout, rf"{node} : ok=\d+ changed=0 unreachable=0 failed=0")


@unittest.skipIf(configuration.OWN, "runs on the test data's aliases; a configuration of its own is not changed by tests")
class AliasPlayTests(PlayTestCase):
    """opnsense-aliases.yml reports differences and changes nothing, in and out of check mode."""

    DRIFTED = [{**SAME_ROWS[0], "content": "192.0.2.10,192.0.2.99"}, {**SAME_ROWS[2], "description": "old"},
               {"uuid": "x", "enabled": "1", "name": "unmanaged", "type": "host", "content": "192.0.2.50"}]

    def test_check_mode_reports_each_difference_as_a_change(self):
        stdout = self.run_on("opnsense-aliases.yml", MASTER, self.serve("master", self.DRIFTED))
        self.assertIn("alias dns_servers: content: 192.0.2.99 not wanted; content: 192.0.2.11 missing", stdout)
        self.assertIn("alias ldap_ports: description differs", stdout)
        self.assertIn("alias private_net is missing", stdout)
        self.assertNotIn("alias unmanaged", stdout)
        self.assertEqual(stdout.count("changed: [" + MASTER + "] => (item="), 3)

    def test_a_run_without_check_mode_applies_nothing_and_says_so(self):
        stdout = self.run_on("opnsense-aliases.yml", MASTER, self.serve("master", self.DRIFTED), check=False)
        self.assertIn("1 missing and 2 different aliases were not applied", stdout)
        self.assertRegex(stdout, rf"{MASTER} : ok=\d+ changed=0 unreachable=0 failed=0")

    def test_only_the_master_is_compared(self):
        stdout = self.run_on("opnsense-aliases.yml", BACKUP, self.serve("backup", self.DRIFTED))
        self.assertNotIn("Read the aliases on the firewall", stdout)
        self.assertNotRegex(stdout, r"changed=[1-9]|failed=[1-9]")

    def test_without_a_policy_file_the_play_ends(self):
        (self.config / "metadata/config/private/firewall-policy.yaml").unlink()
        stdout = self.run_on("opnsense-aliases.yml", MASTER, self.serve("master", self.DRIFTED))
        self.assertNotIn("Read the aliases on the firewall", stdout)
        self.assertNotRegex(stdout, r"changed=[1-9]|failed=[1-9]")

    def test_a_wrong_alias_in_the_configuration_stops_the_play(self):
        policy = self.config / "metadata/config/private/firewall-policy.yaml"
        policy.write_text(yaml.safe_dump({"aliases": [{"name": "9bad", "type": "host", "content": ["192.0.2.1"]}]}))
        result = run_play(self.config, self.folder, "opnsense-aliases.yml", MASTER, self.serve("master"), self.cert_file)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("firewall-policy.yaml: aliases[0]: name '9bad'", result.stdout)


if __name__ == "__main__":
    unittest.main()
