"""A node's pinned CA file holds what it may, and the API client always checks the name (scripts/node_pins.py, scripts/pve_api.py)."""

import http.server
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import config_check  # noqa: E402
import node_pins  # noqa: E402
import proxmox_config  # noqa: E402
from pve_api import PveApi  # noqa: E402


def openssl(*words):
    return subprocess.run(["openssl", *map(str, words)], check=True, capture_output=True, text=True).stdout


def make_ca(folder, name):
    openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-keyout", folder / f"{name}.key", "-out",
            folder / f"{name}.pem", "-days", 30, "-subj", f"/CN={name}", "-addext", "keyUsage=critical,keyCertSign")
    return (folder / f"{name}.pem").read_text()


class RootsTests(unittest.TestCase):
    def test_the_file_holds_four_roots_and_says_which(self):
        text = node_pins.ROOTS.read_text()
        said = [line.rsplit("SHA-256 ", 1)[1] for line in text.splitlines() if line.startswith("#") and "SHA-256 " in line]
        self.assertEqual(node_pins.fingerprints(text), said)
        self.assertEqual(said, list(node_pins.KNOWN_ROOTS))
        self.assertEqual(len(said), 4)

    def test_the_fingerprint_is_openssls(self):
        with tempfile.TemporaryDirectory() as folder:
            text = make_ca(Path(folder), "one")
            printed = openssl("x509", "-in", Path(folder) / "one.pem", "-noout", "-sha256", "-fingerprint").strip().split("=")[1]
            self.assertEqual(node_pins.fingerprints(text.replace("\n", "\r\n")), [printed])


class PinTests(unittest.TestCase):
    def setUp(self):
        self.tree = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.own, self.other = make_ca(self.tree, "own"), make_ca(self.tree, "other")
        self.roots = node_pins.ROOTS.read_text()

    def errors(self, pin, url="https://node01.lab.example.net:8006/api2/json", **entry):
        for name, text in ((node_pins.NODES, yaml.safe_dump({"hypervisors": [{"name": "node01", "api_url": url, "api_ca_file": "ca.pem", **entry}]})),
                           ("ca.pem", pin)):
            (self.tree / name).parent.mkdir(parents=True, exist_ok=True)
            (self.tree / name).write_text(text)
        return node_pins.validate(self.tree)

    def test_the_nodes_own_ca_alone_by_name_or_address(self):
        self.assertEqual(self.errors(self.own), [])
        self.assertEqual(self.errors(self.own, url="https://192.0.2.11:8006/api2/json"), [])

    def test_with_the_public_roots(self):
        self.assertEqual(self.errors(self.own + self.roots, api_public_ca=True), [])

    def test_what_is_refused(self):
        one_root = node_pins.BLOCK.search(self.roots)[0]
        for said, pin, entry in (
                ("exactly one CA of the node's own, and holds 2", self.own + self.other, {}),
                ("exactly one CA of the node's own, and holds 2", self.own + self.roots + self.other, {"api_public_ca": True}),
                ("exactly one CA of the node's own, and holds 0", self.roots, {"api_public_ca": True}),
                ("doesn't say api_public_ca: true", self.own + self.roots, {}),
                ("needs all 4 roots", self.own + one_root, {"api_public_ca": True}),
                ("needs all 4 roots", self.own, {"api_public_ca": True}),
                ("holds a certificate twice", self.own + self.roots + one_root, {"api_public_ca": True}),
                ("something that isn't a certificate", self.own + (self.tree / "own.key").read_text(), {}),
                ("api_url must name the host", self.own + self.roots, {"api_public_ca": True, "url": "https://192.0.2.11:8006/api2/json"}),
                ("must be true or false", self.own, {"api_public_ca": "yes"})):
            with self.subTest(said=said, entry=entry):
                [error] = self.errors(pin, **entry)
                self.assertIn(said, error)

    def test_config_check_asks_it(self):
        self.errors(self.own + self.other)
        self.assertTrue([error for error in config_check.check(self.tree, []) if "exactly one CA" in error])


class NameTests(unittest.TestCase):
    """A real TLS server on the loopback address, as at the end of the tunnel."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in ("public", "foreign"):
            make_ca(self.tmp, name)

    def serve(self, signer, names):
        (self.tmp / "ext").write_text(f"subjectAltName={names}\n")
        openssl("req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-keyout", self.tmp / "leaf.key", "-out", self.tmp / "csr",
                "-subj", "/CN=x")
        openssl("x509", "-req", "-in", self.tmp / "csr", "-CA", self.tmp / f"{signer}.pem", "-CAkey", self.tmp / f"{signer}.key", "-set_serial", 1,
                "-days", 30, "-extfile", self.tmp / "ext", "-out", self.tmp / "leaf.pem")

        class Answer(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"data": "there"}')

            def log_message(self, *words):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Answer)
        server.handle_error = lambda *words: None  # a refused handshake is what some of these want
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.tmp / "leaf.pem", self.tmp / "leaf.key")
        server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def ask(self, port, tls_name):
        api = PveApi(f"https://127.0.0.1:{port}/api2/json", "a@pve!t", "s", ca_file=str(self.tmp / "public.pem"), tls_name=tls_name, timeout=20)
        return api.get("/version")

    def test_through_a_tunnel_the_certificate_must_hold_the_nodes_name_or_address(self):
        port = self.serve("public", "DNS:node01.lab.example.net,IP:192.0.2.70")
        self.assertEqual(self.ask(port, "node01.lab.example.net"), "there")
        self.assertEqual(self.ask(port, "192.0.2.70"), "there")
        for wrong in ("node02.lab.example.net", "192.0.2.71", None):  # None: the URL's own 127.0.0.1
            with self.subTest(wrong=wrong), self.assertRaisesRegex(OSError, "mismatch"):
                self.ask(port, wrong)

    def test_a_foreign_ca_is_refused_for_the_right_name(self):
        with self.assertRaisesRegex(OSError, "self-signed|local issuer"):
            self.ask(self.serve("foreign", "DNS:node01.lab.example.net"), "node01.lab.example.net")

    def test_the_tools_give_the_tunnel_the_nodes_name(self):
        target = mock.Mock(api_url="https://192.0.2.70:8006/api2/json", api_via="bastion01", ca_file=str(self.tmp / "public.pem"))
        target.identity.token_id = "a@pve!t"
        with mock.patch.object(proxmox_config, "require_live"), mock.patch.object(proxmox_config, "token_secret", return_value="s"), \
                mock.patch.object(proxmox_config.ApiTunnel, "for_target") as tunnel, mock.patch("pve_api.PveApi") as client:
            tunnel.return_value.url.return_value = "https://127.0.0.1:4000/api2/json"
            proxmox_config.api_for(target)
            self.assertEqual(client.call_args.kwargs["tls_name"], "192.0.2.70")
            target.api_via = None
            proxmox_config.api_for(target)
            self.assertIsNone(client.call_args.kwargs["tls_name"])


if __name__ == "__main__":
    unittest.main()
