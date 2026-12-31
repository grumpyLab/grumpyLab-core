"""What the pinned CA file of a Proxmox node holds (docs/specifications/access-specification.md#tls-to-a-proxmox-node).

Exactly the node's own CA; with `api_public_ca: true` in its entry also the public roots in
metadata/certificates/public-ca-roots.pem, all of them and no other. A public CA signs for anybody, so such a pin
is only good together with the check of the node's name, and `api_url` must name the host.

`validate(folder)` returns the errors of a configuration tree. `make config-check` runs this.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
from pathlib import Path
import re
from urllib import parse

import yaml

CORE = Path(__file__).resolve().parents[1]
ROOTS = CORE / "metadata/certificates/public-ca-roots.pem"
# The only public CAs that a pin may hold, by SHA-256. The publication check lets exactly these pass, so a new one is a
# change here that somebody reviews, not only another certificate in the file.
KNOWN_ROOTS = {
    "96:BC:EC:06:26:49:76:F3:74:60:77:9A:CF:28:C5:A7:CF:E8:A3:C0:AA:E1:1A:8F:FC:EE:05:C0:BD:DF:08:C6": "ISRG Root X1",
    "69:72:9B:8E:15:A8:6E:FC:17:7A:57:AF:B7:17:1D:FC:64:AD:D2:8C:2F:CA:8C:F1:50:7E:34:45:3C:CB:14:70": "ISRG Root X2",
    "E1:4F:FC:AD:5B:00:25:73:10:06:CA:A4:3A:12:1A:22:D8:E9:70:0F:4F:B9:CF:85:2F:02:A7:08:AA:5D:56:66": "Root YE",
    "E5:7B:7E:6F:15:0C:41:91:02:E8:D5:C0:55:72:9F:F9:67:B9:D1:A8:29:BF:00:CE:C8:9C:A6:04:EB:F4:A8:6F": "Root YR",
}
NODES = "hosts/hypervisors/proxmox-standalone-nodes.yaml"
BLOCK = re.compile(r"-----BEGIN CERTIFICATE-----\s([A-Za-z0-9+/=\s]+)-----END CERTIFICATE-----")


def fingerprints(text: str) -> list[str]:
    """The SHA-256 fingerprint of each certificate in a PEM file, as openssl prints it."""
    found = []
    for body in BLOCK.findall(text):
        digest = hashlib.sha256(base64.b64decode("".join(body.split()), validate=True)).hexdigest().upper()
        found.append(":".join(digest[at:at + 2] for at in range(0, 64, 2)))
    return found


def known_root(certificate: str) -> bool:
    """Whether this one PEM certificate is one of the four public roots."""
    try:
        return [one in KNOWN_ROOTS for one in fingerprints(certificate)] == [True]
    except ValueError:
        return False


def _address(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def problem(node: dict, pin: str, roots: list[str]) -> str | None:
    """Why this pin is wrong for this node's entry; None if it is right."""
    try:
        held = fingerprints(pin)
    except ValueError:
        return "a certificate in it can't be read"
    if pin.count("-----BEGIN ") != len(held):
        return "it holds something that isn't a certificate"
    own, public = [one for one in held if one not in roots], [one for one in held if one in roots]
    if len(own) != 1:
        return f"it must hold exactly one CA of the node's own, and holds {len(own)}"
    if len(held) != len(set(held)):
        return "it holds a certificate twice"
    if node.get("api_public_ca") is not True:
        return "it holds a public CA, but the node's entry doesn't say api_public_ca: true" if public else None
    if set(public) != set(roots):
        return f"api_public_ca: true needs all {len(roots)} roots of {ROOTS.relative_to(CORE)}, and it holds {len(public)}"
    host = parse.urlparse(str(node.get("api_url"))).hostname or ""
    if not host or _address(host):
        return "with a public CA, api_url must name the host: a public certificate holds the name and not the address"
    return None


def validate(folder: Path) -> list[str]:
    path, errors = folder / NODES, []
    data = yaml.safe_load(path.read_text()) if path.is_file() else {}
    nodes = data.get("hypervisors") if isinstance(data, dict) else None
    roots = list(KNOWN_ROOTS)
    for node in nodes if isinstance(nodes, list) else []:
        if not isinstance(node, dict):
            continue
        if not isinstance(node.get("api_public_ca", False), bool):
            errors.append(f"{NODES}: {node.get('name')}: api_public_ca must be true or false")
            continue
        file = node.get("api_ca_file")
        pin = folder / file if isinstance(file, str) else None
        if pin is None or not pin.is_file():
            continue  # not pinned yet; the tools say so when they need it
        if why := problem(node, pin.read_text(), roots):
            errors.append(f"{file} ({node.get('name')}): {why}")
    return errors
