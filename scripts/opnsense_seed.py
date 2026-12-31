#!/usr/bin/env python3
"""Seed and check the sandbox's test firewall, from a client guest on its LAN.

Runs on the client guest (standard library and openssl only); scripts/sandbox
firewall copies it there (docs/specifications/technical-specification.md#sandbox-firewall).

  opnsense_seed.py seed URL USER PASSWORD OUT
      Log in with the factory login, take the firewall's configuration, set a new
      random root password, API key and throwaway CA and certificate, restore it
      through the web interface's restore page, and wait until the API answers
      over TLS verified against that CA. OUT gets the throwaway credentials.
  opnsense_seed.py check URL CREDENTIALS
      Wait until the API answers to the credentials of an earlier seed.

The factory certificate is unknown, so the seeding does not verify TLS. That is
acceptable only because the LAN is an isolated bridge with no uplink.
"""

from __future__ import annotations

import base64
import http.cookiejar
import json
import os
import secrets
import ssl
import subprocess
import sys
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from urllib import error, parse, request

API_PATH = "/api/core/firmware/status"
SETTLE_SECONDS = 30
TIMEOUT = 900
CERT_DAYS = 30


class SeedError(RuntimeError):
    pass


class _Hidden(HTMLParser):
    """The hidden inputs of a page: the web interface's CSRF pair is one of them."""

    def __init__(self):
        super().__init__()
        self.fields: dict[str, str] = {}
        self.login_form = False

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag != "input" or not values.get("name"):
            return
        if values["name"] == "usernamefld":
            self.login_form = True
        if (values.get("type") or "").lower() == "hidden":
            self.fields[values["name"]] = values.get("value") or ""


def parse_page(body: bytes) -> _Hidden:
    page = _Hidden()
    page.feed(body.decode(errors="replace"))
    return page


def multipart(fields: dict[str, str], files: dict[str, tuple[str, bytes]] | None = None) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    body = bytearray()
    for name, value in fields.items():
        body += (f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n').encode()
    for name, (filename, content) in (files or {}).items():
        body += (f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
                 "Content-Type: application/xml\r\n\r\n").encode() + content + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    return bytes(body), f"multipart/form-data; boundary={boundary}"


class Gui:
    """One session with the web interface."""

    def __init__(self, url: str, opener=None):
        self.url = url.rstrip("/")
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        self.opener = opener or request.build_opener(
            request.ProxyHandler({}), request.HTTPSHandler(context=context),
            request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def fetch(self, path: str, data: bytes | None = None, content_type: str | None = None) -> bytes:
        headers = {"Content-Type": content_type} if content_type else {}
        with self.opener.open(request.Request(self.url + path, data=data, headers=headers), timeout=60) as response:
            return response.read()

    def login(self, user: str, password: str) -> None:
        page = parse_page(self.fetch("/"))
        fields = {**page.fields, "usernamefld": user, "passwordfld": password, "login": "1"}
        answer = self.fetch("/", parse.urlencode(fields).encode(), "application/x-www-form-urlencoded")
        if parse_page(answer).login_form:
            raise SeedError("the web interface refused the factory login")

    def download_config(self) -> bytes:
        page = parse_page(self.fetch("/diag_backup.php"))
        body, kind = multipart({**page.fields, "download": "Download configuration", "donotbackuprrd": "yes"})
        config = self.fetch("/diag_backup.php", body, kind)
        if not config.lstrip().startswith(b"<?xml"):
            raise SeedError("the backup page did not return a configuration")
        return config

    def restore_config(self, config: bytes) -> None:
        page = parse_page(self.fetch("/diag_backup.php"))
        body, kind = multipart({**page.fields, "restore": "Restore configuration", "rebootafterrestore": "yes"},
                               {"conffile": ("config.xml", config)})
        answer = self.fetch("/diag_backup.php", body, kind)
        if b"could not be restored" in answer:
            raise SeedError("the web interface could not restore the configuration")


def _openssl(args: list[str], stdin: str | None = None) -> str:
    result = subprocess.run(["openssl", *args], input=stdin, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise SeedError(f"openssl {args[0]} failed: {result.stderr.strip()[-300:]}")
    return result.stdout


def password_hash(password: str) -> str:
    """SHA-512 crypt, which the firewall accepts for passwords and API secrets."""
    return _openssl(["passwd", "-6", "-stdin"], password + "\n").strip()


def certificates(address: str) -> dict[str, str]:
    """A throwaway CA and a server certificate for `address`, as PEM."""
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        _openssl(["req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", str(CERT_DAYS), "-subj", "/CN=sandbox test CA",
                  "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign",
                  "-keyout", str(d / "ca.key"), "-out", str(d / "ca.crt")])
        _openssl(["req", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=sandbox-firewall",
                  "-keyout", str(d / "server.key"), "-out", str(d / "server.csr")])
        (d / "ext").write_text(f"subjectAltName=IP:{address}\nbasicConstraints=CA:FALSE\n"
                               "extendedKeyUsage=serverAuth\nkeyUsage=digitalSignature,keyEncipherment\n"
                               "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\n")
        _openssl(["x509", "-req", "-in", str(d / "server.csr"), "-CA", str(d / "ca.crt"), "-CAkey", str(d / "ca.key"),
                  "-CAcreateserial", "-days", str(CERT_DAYS), "-extfile", str(d / "ext"), "-out", str(d / "server.crt")])
        return {name: (d / name).read_text() for name in ("ca.crt", "ca.key", "server.crt", "server.key")}


def _child(parent: ET.Element, tag: str, text: str | None = None) -> ET.Element:
    element = parent.find(tag)
    if element is None:
        element = ET.SubElement(parent, tag)
    if text is not None:
        element.text = text
    return element


def seeded_config(config: bytes, root_hash: str, key: str, secret_hash: str, pems: dict[str, str]) -> bytes:
    """The firewall's configuration with the new root password, API key and certificate."""
    tree = ET.fromstring(config)
    system = tree.find("system")
    if system is None:
        raise SeedError("the configuration has no <system>")
    root = next((u for u in system.findall("user") if u.findtext("name") == "root"), None)
    if root is None:
        raise SeedError("the configuration has no root user")
    _child(root, "password", root_hash)
    for old in root.findall("apikeys"):
        root.remove(old)
    item = ET.SubElement(ET.SubElement(root, "apikeys"), "item")
    ET.SubElement(item, "key").text = key
    ET.SubElement(item, "secret").text = secret_hash

    def encoded(name: str) -> str:
        return base64.b64encode(pems[name].encode()).decode()

    ca_ref, cert_ref = uuid.uuid4().hex[:13], uuid.uuid4().hex[:13]
    ca = ET.SubElement(tree, "ca")
    for tag, value in (("refid", ca_ref), ("descr", "sandbox test CA"), ("crt", encoded("ca.crt")),
                       ("prv", encoded("ca.key"))):
        ET.SubElement(ca, tag).text = value
    cert = ET.SubElement(tree, "cert")
    for tag, value in (("refid", cert_ref), ("descr", "sandbox test server"), ("caref", ca_ref),
                       ("crt", encoded("server.crt")), ("prv", encoded("server.key"))):
        ET.SubElement(cert, tag).text = value
    webgui = _child(system, "webgui")
    _child(webgui, "protocol", "https")
    _child(webgui, "ssl-certref", cert_ref)
    return ET.tostring(tree, encoding="utf-8", xml_declaration=True)


def api_answers(url: str, key: str, secret: str, ca_pem: str, opener=None) -> str | None:
    """One verified request with the API key: None when it answers, otherwise why not."""
    if opener is None:
        context = ssl.create_default_context(cadata=ca_pem)
        opener = request.build_opener(request.ProxyHandler({}), request.HTTPSHandler(context=context))
    token = base64.b64encode(f"{key}:{secret}".encode()).decode()
    req = request.Request(url.rstrip("/") + API_PATH, headers={"Authorization": f"Basic {token}"})
    try:
        with opener.open(req, timeout=20) as response:
            if response.status == 200 and isinstance(json.loads(response.read()), dict):
                return None
            return f"unexpected answer (HTTP {response.status})"
    except (error.URLError, OSError, ValueError) as exc:
        return str(exc)


def wait_api(url: str, credentials: dict, timeout: float = TIMEOUT, answers=api_answers,
             sleep=time.sleep, clock=time.monotonic) -> None:
    expires = credentials.get("expires")
    if expires and expires <= time.time():
        raise SeedError("the test certificates have expired: build the template again with --replace")
    deadline = clock() + timeout
    while True:
        why = answers(url, credentials["key"], credentials["secret"], credentials["ca"])
        if why is None:
            return
        if clock() >= deadline:
            raise SeedError(f"the API did not answer within {timeout:.0f}s; last: {why}")
        sleep(10)


def confirm_login(url: str, user: str, factory: str, password: str, gui=Gui) -> None:
    """The new root password logs in, and the factory login no longer does (one attempt)."""
    gui(url).login("root", password)
    try:
        gui(url).login(user, factory)
    except SeedError:
        return
    raise SeedError("the factory login still works after the restore")


def wait_gui(gui: Gui, timeout: float = TIMEOUT, sleep=time.sleep, clock=time.monotonic) -> None:
    deadline = clock() + timeout
    while True:
        try:
            gui.fetch("/")
            return
        except (error.URLError, OSError) as exc:
            if clock() >= deadline:
                raise SeedError(f"the web interface did not answer within {timeout:.0f}s: {exc}") from None
        sleep(10)


def seed(url: str, user: str, password: str, out: Path) -> None:
    address = parse.urlparse(url).hostname
    gui = Gui(url)
    wait_gui(gui)
    gui.login(user, password)
    config = gui.download_config()
    pems = certificates(address)
    credentials = {
        "root_password": secrets.token_urlsafe(24),
        "key": base64.b64encode(secrets.token_bytes(60)).decode(),
        "secret": base64.b64encode(secrets.token_bytes(60)).decode(),
        "ca": pems["ca.crt"],
        "expires": int(time.time()) + CERT_DAYS * 86400,
    }
    gui.restore_config(seeded_config(config, password_hash(credentials["root_password"]), credentials["key"],
                                     password_hash(credentials["secret"]), pems))
    descriptor = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as handle:
        json.dump(credentials, handle)
    time.sleep(SETTLE_SECONDS)
    wait_api(url, credentials)
    confirm_login(url, user, password, credentials["root_password"])


def main(argv: list[str]) -> int:
    try:
        if len(argv) == 5 and argv[0] == "seed":
            seed(argv[1], argv[2], argv[3], Path(argv[4]).expanduser())
        elif len(argv) == 3 and argv[0] == "check":
            wait_api(argv[1], json.loads(Path(argv[2]).expanduser().read_text()))
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except (SeedError, error.URLError, OSError, ValueError, ET.ParseError) as exc:
        print(f"opnsense_seed: {exc}", file=sys.stderr)
        return 1
    print("opnsense_seed: the API answers")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
