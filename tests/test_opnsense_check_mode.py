"""The firewall check works in check mode: its API reads run, and bootstrap.yml --check passes.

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


def uri_tasks():
    plays = yaml.safe_load((PLAYBOOKS / "validate-opnsense.yml").read_text())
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


def fake_api(cert_file: Path, key_file: Path, state: str) -> http.server.HTTPServer:
    """The three paths the play reads, with every metadata VIP in `state`."""
    answers = {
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
        tasks = uri_tasks()
        self.assertEqual(len(tasks), 3)
        for task in tasks:
            with self.subTest(task=task["name"]):
                self.assertEqual(task["ansible.builtin.uri"]["method"], "GET")
                self.assertIs(task.get("check_mode"), False)


class BootstrapCheckModeTests(unittest.TestCase):
    def test_bootstrap_check_passes_on_each_node_against_a_fake_api(self):
        # A temporary copy of the test data marked live, with no credential in the environment
        # and every network tool a failing stub; ansible-playbook itself runs.
        config = configuration.live_copy(self, {"ansible-playbook": configuration.passthrough("ansible-playbook")})
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cert_file, key_file = certificate(folder)
        master = min(PAIR["nodes"], key=lambda node: node["carp_advskew"])["name"]
        for node in [node["name"] for node in PAIR["nodes"]]:
            server = fake_api(cert_file, key_file, "master" if node == master else "backup")
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            extra = {"opnsense_validate_base_url": f"https://127.0.0.1:{server.server_address[1]}",
                     "opnsense_validate_ca_file": str(cert_file)}
            result = subprocess.run(
                ["ansible-playbook", "-i", str(config / "metadata/inventory/private/hosts.yml"), "--check",
                 "--limit", node, "-e", json.dumps(extra), str(PLAYBOOKS / "bootstrap.yml")],
                capture_output=True, text=True, check=False, cwd=folder,
                env={**os.environ, "OPNSENSE_API_KEY": "test-key", "OPNSENSE_API_SECRET": "test-secret",
                     "ANSIBLE_CONFIG": str(ROOT / "orchestration/ansible/ansible.cfg")})
            with self.subTest(node=node):
                self.assertEqual(result.returncode, 0, result.stdout[-3000:] + result.stderr[-2000:])
                self.assertRegex(result.stdout, rf"{node}\s*: ok=\d+ +changed=0 +unreachable=0 +failed=0")


if __name__ == "__main__":
    unittest.main()
