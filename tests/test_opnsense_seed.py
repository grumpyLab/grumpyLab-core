"""Seeding the sandbox's test firewall (grumpyLab-core#31): the web interface is a fake."""

from __future__ import annotations

import io
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import opnsense_seed as seed  # noqa: E402

CONFIG = (b'<?xml version="1.0"?><opnsense><system><user><name>root</name><password>old</password></user>'
          b"<webgui><protocol>http</protocol></webgui></system></opnsense>")
LOGIN = b'<form><input type="hidden" name="k1" value="t1"><input name="usernamefld"></form>'
PAGE = b'<form><input type="hidden" name="k1" value="t1"></form>'
PEMS = {name: f"PEM {name}" for name in ("ca.crt", "ca.key", "server.crt", "server.key")}


class Opener:
    def __init__(self, *answers: bytes):
        self.answers = list(answers)
        self.requests = []

    def open(self, req, timeout=None):
        self.requests.append(req)
        return io.BytesIO(self.answers.pop(0))


class SeedTests(unittest.TestCase):
    def gui(self, *answers):
        opener = Opener(*answers)
        return seed.Gui("https://192.0.2.1", opener=opener), opener

    def test_login_and_restore_send_the_pages_hidden_token(self):
        gui, opener = self.gui(LOGIN, PAGE, PAGE, CONFIG, PAGE, b"ok")
        gui.login("root", "factory")
        self.assertEqual(gui.download_config(), CONFIG)
        gui.restore_config(CONFIG)
        login, download, restore = (opener.requests[i].data for i in (1, 3, 5))
        self.assertIn(b"k1=t1", login)
        self.assertIn(b'name="k1"\r\n\r\nt1', download)
        self.assertIn(b'name="conffile"; filename="config.xml"', restore)
        self.assertIn(b'name="rebootafterrestore"', restore)

    def test_a_refused_login_fails(self):
        gui, _ = self.gui(LOGIN, LOGIN)
        with self.assertRaisesRegex(seed.SeedError, "refused"):
            gui.login("root", "wrong")

    def test_the_configuration_gets_new_credentials_and_certificate(self):
        tree = ET.fromstring(seed.seeded_config(CONFIG, "$6$root", "KEY", "$6$secret", PEMS))
        user = tree.find("system/user")
        self.assertEqual(user.findtext("password"), "$6$root")
        self.assertEqual(user.findtext("apikeys/item/key"), "KEY")
        self.assertEqual(user.findtext("apikeys/item/secret"), "$6$secret")
        webgui = tree.find("system/webgui")
        self.assertEqual(webgui.findtext("protocol"), "https")
        self.assertEqual(webgui.findtext("ssl-certref"), tree.findtext("cert/refid"))
        self.assertEqual(tree.findtext("cert/caref"), tree.findtext("ca/refid"))

    def test_the_factory_login_must_be_refused(self):
        def gui(accepts):
            class Fake:
                def __init__(self, url):
                    pass

                def login(self, user, password):
                    if password not in accepts:
                        raise seed.SeedError("refused")
            return Fake

        seed.confirm_login("https://192.0.2.1", "root", "factory", "new", gui=gui({"new"}))
        with self.assertRaisesRegex(seed.SeedError, "still works"):
            seed.confirm_login("https://192.0.2.1", "root", "factory", "new", gui=gui({"new", "factory"}))
        with self.assertRaisesRegex(seed.SeedError, "refused"):
            seed.confirm_login("https://192.0.2.1", "root", "factory", "new", gui=gui(set()))

    def test_expired_certificates_are_named(self):
        with self.assertRaisesRegex(seed.SeedError, "expired"):
            seed.wait_api("https://192.0.2.1", {"expires": 1})

    def test_waiting_for_the_api_gives_up(self):
        clock = iter(range(0, 1000, 100))
        with self.assertRaisesRegex(seed.SeedError, "did not answer within 300s; last: refused"):
            seed.wait_api("https://192.0.2.1", {"key": "k", "secret": "s", "ca": ""}, timeout=300,
                          answers=lambda *_: "refused", sleep=lambda _: None, clock=lambda: next(clock))

    def test_the_api_request_carries_the_key(self):
        class Response(io.BytesIO):
            status = 200

        opener = Opener()
        opener.open = lambda req, timeout=None: (opener.requests.append(req), Response(b"{}"))[1]
        self.assertIsNone(seed.api_answers("https://192.0.2.1", "k", "s", "", opener=opener))
        self.assertEqual(opener.requests[0].get_header("Authorization"), "Basic azpz")

    @unittest.skipUnless(shutil.which("openssl"), "needs openssl")
    def test_certificates_and_password_hash_come_from_openssl(self):
        pems = seed.certificates("192.0.2.1")
        with tempfile.TemporaryDirectory() as tmp:
            ca, server = Path(tmp, "ca.crt"), Path(tmp, "server.crt")
            ca.write_text(pems["ca.crt"])
            server.write_text(pems["server.crt"])
            # Strict, as Python 3.13 verifies it on the client guest.
            subprocess.run(["openssl", "verify", "-x509_strict", "-purpose", "sslserver", "-verify_ip", "192.0.2.1",
                            "-CAfile", str(ca), str(server)], check=True, capture_output=True)
        self.assertTrue(seed.password_hash("throwaway").startswith("$6$"))


if __name__ == "__main__":
    unittest.main()
