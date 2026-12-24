"""The LDAP ID tool sends no password to a server whose certificate isn't valid.

With the real ldapsearch, which the toolbox doesn't have: there this module is skipped, and
test_ldap_ids.py checks the settings. Run it where ldap-utils and openssl are installed.
The server is a small stand-in on localhost that speaks StartTLS and answers every request
with "success". It records whether a bind, and so the password, ever arrived.
"""

from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ldap_ids  # noqa: E402

BIND, UNBIND, SEARCH, EXTENDED = 0x60, 0x42, 0x63, 0x77
ANSWER = {BIND: 0x61, SEARCH: 0x65, EXTENDED: 0x78}
PASSWORD = "invented-password"


def openssl(folder: Path, *args: str) -> None:
    subprocess.run(["openssl", *args], cwd=folder, check=True, capture_output=True)


def make_ca(folder: Path, name: str) -> None:
    openssl(folder, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", f"{name}.key", "-out", f"{name}.crt",
            "-days", "2", "-subj", f"/CN={name}", "-addext", "basicConstraints=critical,CA:TRUE")


def make_certificate(folder: Path, name: str, ca: str, subject: str = "IP:127.0.0.1", expired: bool = False) -> None:
    # An address, because libldap takes the name localhost for the machine's own name.
    openssl(folder, "req", "-newkey", "rsa:2048", "-nodes", "-keyout", f"{name}.key", "-out", f"{name}.csr", "-subj", "/CN=elsewhere.example")
    (folder / f"{name}.ext").write_text(f"subjectAltName={subject}\n")
    period = (["-not_before", "20200101000000Z", "-not_after", "20200201000000Z"] if expired else ["-days", "2"])
    openssl(folder, "x509", "-req", "-in", f"{name}.csr", "-CA", f"{ca}.crt", "-CAkey", f"{ca}.key", "-CAcreateserial",
            "-extfile", f"{name}.ext", *period, "-out", f"{name}.crt")


class Server(threading.Thread):
    """One connection with the given certificate, after StartTLS or from the start; then "success" to every request."""

    def __init__(self, folder: Path, name: str, from_the_start: bool = False):
        super().__init__(daemon=True)
        self.from_the_start = from_the_start
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(folder / f"{name}.crt", folder / f"{name}.key")
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.listener.settimeout(20)
        self.port = self.listener.getsockname()[1]
        self.received = b""
        self.bound = False

    def run(self):
        connection = None
        try:
            connection, _ = self.listener.accept()
            connection.settimeout(20)
            if self.from_the_start:
                connection = self.context.wrap_socket(connection, server_side=True)
            while message := connection.recv(65536):
                self.received += message
                # SEQUENCE, length, INTEGER of one byte (the message's number), then the request.
                start = 2 if message[1] < 0x80 else 2 + (message[1] & 0x7F)
                number, request = message[start + 2], message[start + 3]
                self.bound |= request == BIND
                if request == UNBIND:
                    break
                connection.sendall(bytes([0x30, 12, 2, 1, number, ANSWER[request], 7, 10, 1, 0, 4, 0, 4, 0]))
                if request == EXTENDED:
                    connection = self.context.wrap_socket(connection, server_side=True)
        except (OSError, ssl.SSLError):
            pass  # the client refused the certificate and hung up
        finally:
            if connection:
                connection.close()
            self.listener.close()


@unittest.skipUnless(shutil.which("ldapsearch") and shutil.which("openssl"), "needs ldapsearch and openssl")
class CertificateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.folder = Path(cls.tmp.name)
        for ca in ("trusted", "other"):
            make_ca(cls.folder, ca)
        make_certificate(cls.folder, "good", "trusted")
        make_certificate(cls.folder, "from-another-ca", "other")
        make_certificate(cls.folder, "expired", "trusted", expired=True)
        make_certificate(cls.folder, "for-another-name", "trusted", subject="DNS:elsewhere.example")

    def search(self, certificate: str, verify: bool = True, scheme: str = "ldap") -> tuple[Server, str]:
        """The tool's own command, run here instead of on the jump host; what went wrong, or nothing."""
        server = Server(self.folder, certificate, from_the_start=scheme == "ldaps")
        server.start()
        environ = {"LDAP_URI": f"{scheme}://127.0.0.1:{server.port}", "LDAP_BASE_DN": "dc=example,dc=com",
                   "LDAP_READER_DN": "cn=reader,dc=example,dc=com", "LDAP_READER_PASSWORD": PASSWORD}

        def here(argv, stdin):
            # A jump host whose own settings ask for no check.
            return subprocess.run(["sh", "-c", argv[-1]], input=stdin, capture_output=True, text=True, timeout=60,
                                  env={"PATH": "/usr/bin:/bin", "LDAPTLS_REQCERT": "never"})

        with mock.patch.object(ldap_ids, "CA_FILE", str(self.folder / "trusted.crt")):
            try:
                self.assertEqual(ldap_ids.Ldap(environ, here, jump="nobody", verify_tls=verify).search("(uid=x)", []), [])
                error = ""
            except ldap_ids.LdapError as exc:
                error = str(exc)
        server.join(30)
        return server, error

    def test_a_valid_certificate_is_accepted(self):
        server, error = self.search("good")
        self.assertEqual(error, "")
        self.assertTrue(server.bound)
        self.assertIn(PASSWORD.encode(), server.received)  # so the test can see a password that arrives

    def test_an_invalid_certificate_gets_no_password(self):
        # Each for its own reason, in the words of libldap with GnuTLS or OpenSSL.
        for certificate, reason in (("from-another-ca", "NOT trusted|not trusted|unable to get local issuer|issuer is unknown"),
                                    ("expired", "expired"),
                                    ("for-another-name", "does not match")):
            with self.subTest(certificate=certificate):
                server, error = self.search(certificate)
                self.assertIn("ldap_start_tls", error)
                self.assertRegex(error, reason)
                self.assertFalse(server.bound)
                self.assertNotIn(PASSWORD.encode(), server.received)

    def test_ldaps_too(self):
        server, error = self.search("good", scheme="ldaps")
        self.assertEqual(error, "")
        self.assertIn(PASSWORD.encode(), server.received)
        for certificate in ("from-another-ca", "expired", "for-another-name"):
            with self.subTest(certificate=certificate):
                server, error = self.search(certificate, scheme="ldaps")
                # The LDAP tools say only that the server can't be contacted; the tool adds the other cause.
                self.assertIn("Can't contact LDAP server", error)
                self.assertIn("or its certificate isn't valid for the name in LDAP_URI", error)
                self.assertFalse(server.bound)
                self.assertNotIn(PASSWORD.encode(), server.received)

    def test_only_the_explicit_choice_skips_the_check(self):
        server, error = self.search("from-another-ca", verify=False)
        self.assertEqual(error, "")
        self.assertTrue(server.bound)


if __name__ == "__main__":
    unittest.main()
