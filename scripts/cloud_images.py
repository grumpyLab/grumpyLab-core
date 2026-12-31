"""Resolve, verify, and name cloud template images (standard library only).

Resolution lists the vendor index, picks the newest (or pinned) entry, fetches
the vendor checksum file, verifies its signature when the catalog requires
one, and returns the image URL with its trusted digest. Proxmox downloads the
image itself and checks it against that digest (download-url --checksum).

Naming and tags follow docs/specifications/technical-specification.md#cloud-template-lifecycle.
"""

from __future__ import annotations

from dataclasses import dataclass
import datetime as dt
import hashlib
from html.parser import HTMLParser
import ipaddress
from pathlib import Path
import re
import subprocess
import tempfile
import time
from typing import Callable, Iterable
from urllib import error, parse, request

LIFECYCLE = ("candidate", "tested", "current", "retired", "failed")
TAG_UNSAFE = re.compile(r"[^a-z0-9_.+-]+")
NAME_UNSAFE = re.compile(r"[^a-z0-9.-]+")
MAX_FETCH = 8 * 1024 * 1024
KEYS_DIR = Path(__file__).resolve().parents[1] / "metadata" / "virtual-machines" / "images" / "keys"

Fetch = Callable[[str], bytes]


class ResolveError(RuntimeError):
    pass


class SignatureError(ResolveError):
    pass


# Fetching ------------------------------------------------------------------


def https_fetch(url: str, limit: int = MAX_FETCH, timeout: float = 60, attempts: int = 4,
                opener=None, sleep=time.sleep) -> bytes:
    """Fetch an HTTPS URL. Server errors (5xx) and network failures are retried
    with backoff; client errors (4xx) fail at once."""
    if not url.startswith("https://"):
        raise ResolveError(f"refusing non-HTTPS URL {url}")
    opener = opener or request.urlopen
    req = request.Request(url, headers={"User-Agent": "grumpylab-pve-template"})
    for attempt in range(1, attempts + 1):
        try:
            with opener(req, timeout=timeout) as response:
                data = response.read(limit + 1)
            break
        except error.HTTPError as exc:
            if exc.code < 500 or attempt == attempts:
                raise ResolveError(f"{url}: HTTP {exc.code} {exc.reason}") from None
        except (error.URLError, TimeoutError, ConnectionError) as exc:
            if attempt == attempts:
                raise ResolveError(f"{url}: {getattr(exc, 'reason', exc)}") from None
        sleep(5 * 2 ** (attempt - 1))
    if len(data) > limit:
        raise ResolveError(f"{url} is larger than {limit} bytes")
    return data


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            for name, value in attrs:
                if name == "href" and value:
                    self.links.append(value)


def index_entries(html: str) -> list[str]:
    """Relative hrefs from a directory index page (no parents, queries, or absolute links)."""
    parser = _Links()
    parser.feed(html)
    entries = []
    for href in parser.links:
        href = parse.unquote(href)
        if href.startswith(("?", "/", "#", "../")) or "://" in href:
            continue
        entries.append(href)
    return entries


def natural_key(value: str) -> tuple:
    return tuple(int(part) if part.isdigit() else part for part in re.split(r"(\d+)", value))


def select_entry(entries: Iterable[str], match: str, version_fields: list[str], pin: str | None = None) -> dict:
    """Pick the newest entry fully matching `match`, or the one whose version equals `pin`."""
    pattern = re.compile(match)
    candidates = []
    for entry in entries:
        found = pattern.fullmatch(entry)
        if found:
            fields = {k: v for k, v in found.groupdict().items() if v is not None}
            fields["match"] = entry
            fields["version"] = "-".join(found.group(name) for name in version_fields)
            candidates.append(fields)
    if pin:
        pinned = [c for c in candidates if c["version"] == pin]
        if not pinned:
            raise ResolveError(f"pinned version {pin} not found in index")
        return pinned[0]
    if not candidates:
        raise ResolveError(f"no index entry matches {match}")
    return max(candidates, key=lambda c: tuple(natural_key(c[name]) for name in version_fields))


# Checksums and signatures --------------------------------------------------

_GNU = re.compile(r"^(?P<digest>[0-9a-fA-F]{64,128})\s+\*?(?P<name>\S+)$")
_BSD = re.compile(r"^(?P<alg>SHA\d+)\s*\((?P<name>[^)]+)\)\s*=\s*(?P<digest>[0-9a-fA-F]{64,128})$")
DIGEST_LENGTH = {"sha256": 64, "sha512": 128}


def parse_checksums(text: str, filename: str, algorithm: str) -> str:
    """Return the digest for `filename` from a GNU- or BSD-style checksum file."""
    want = DIGEST_LENGTH[algorithm]
    found: set[str] = set()
    for raw in text.splitlines():
        line = raw.strip()
        for regex in (_GNU, _BSD):
            m = regex.match(line)
            if not m:
                continue
            if m.groupdict().get("alg") and m.group("alg").lower() != algorithm:
                continue
            name = m.group("name").lstrip("./")
            if name == filename and len(m.group("digest")) == want:
                found.add(m.group("digest").lower())
    if not found:
        raise ResolveError(f"no {algorithm} checksum for {filename}")
    if len(found) > 1:
        raise ResolveError(f"conflicting checksums for {filename}")
    return found.pop()


def _normalize_fpr(value: str) -> str:
    return re.sub(r"\s+", "", value).upper()


def gpgv_verify(data: bytes, signature: bytes | None, keyring: Path, fingerprints: list[str],
                gpgv: str = "gpgv") -> tuple[bytes, str]:
    """Verify with gpgv; return (signed content, signer fingerprint).

    `signature` None means `data` is clear-signed. The signer's key or primary
    key fingerprint must be one of `fingerprints`.
    """
    allowed = {_normalize_fpr(f) for f in fingerprints}
    if not allowed:
        raise SignatureError("no accepted signing-key fingerprints configured")
    if not keyring.exists():
        raise SignatureError(f"keyring {keyring} does not exist")
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        keyring_copy = tmpdir / "keyring.gpg"
        raw = keyring.read_bytes()
        if b"-----BEGIN PGP PUBLIC KEY BLOCK-----" in raw:
            dearmored = subprocess.run(["gpg", "--batch", "--dearmor"], input=raw, capture_output=True, check=False)
            if dearmored.returncode != 0:
                raise SignatureError("could not read the armored keyring (is gpg installed?)")
            raw = dearmored.stdout
        keyring_copy.write_bytes(raw)
        data_file = tmpdir / "data"
        data_file.write_bytes(data)
        output_file = tmpdir / "out"
        args = [gpgv, "--status-fd", "1", "--keyring", str(keyring_copy)]
        if signature is None:
            args += ["--output", str(output_file), str(data_file)]
        else:
            sig_file = tmpdir / "data.sig"
            sig_file.write_bytes(signature)
            args += [str(sig_file), str(data_file)]
        try:
            result = subprocess.run(args, capture_output=True, check=False)
        except FileNotFoundError as exc:
            raise SignatureError(f"{gpgv} is not installed") from exc
        if result.returncode != 0:
            raise SignatureError("signature verification failed")
        signer = None
        for line in result.stdout.decode(errors="replace").splitlines():
            parts = line.split()
            if len(parts) >= 3 and parts[:2] == ["[GNUPG:]", "VALIDSIG"]:
                candidates = {parts[2].upper()}
                if len(parts) >= 12:
                    candidates.add(parts[11].upper())
                matched = candidates & allowed
                if matched:
                    signer = matched.pop()
        if not signer:
            raise SignatureError("signature was not made by an accepted key")
        content = output_file.read_bytes() if signature is None else data
        return content, signer


# Resolution ----------------------------------------------------------------


@dataclass
class Resolved:
    image_id: str
    version: str
    image_url: str
    checksum_algorithm: str
    digest: str
    image_format: str
    signature: str  # "unsigned" or the signer fingerprint
    checksums_url: str

    @property
    def cache_filename(self) -> str:
        return f"{self.image_id}-{self.digest[:16]}.{self.image_format}"


def resolve(image: dict, fetch: Fetch = https_fetch, gpgv: str = "gpgv", keys_dir: Path = KEYS_DIR) -> Resolved:
    """Resolve a (non-derived) catalog image to a verified URL and digest."""
    source = image.get("source") or {}
    index_url = source["index_url"]
    if not index_url.endswith("/"):
        index_url += "/"
    entries = index_entries(fetch(index_url).decode(errors="replace"))
    fields = select_entry(entries, source["match"], source["version_fields"], source.get("pin"))
    image_path = source["image_path"].format(**fields)
    checksums_path = source["checksums_path"].format(**fields)
    image_url = parse.urljoin(index_url, image_path)
    checksums_url = parse.urljoin(index_url, checksums_path)
    checksums = fetch(checksums_url)
    signature = source.get("signature") or {}
    kind = signature.get("type")
    signer = "unsigned"
    if kind in ("gpg-detached", "gpg-clearsigned"):
        keyring = keys_dir / signature["keyring"]
        sig = None
        if kind == "gpg-detached":
            sig = fetch(parse.urljoin(index_url, signature["path"].format(**fields)))
        checksums, signer = gpgv_verify(checksums, sig, keyring, signature.get("fingerprints") or [], gpgv=gpgv)
    elif kind != "none":
        raise SignatureError(f"unsupported signature type {kind!r}")
    algorithm = source["checksum_algorithm"]
    digest = parse_checksums(checksums.decode(errors="replace"), Path(parse.urlparse(image_url).path).name, algorithm)
    return Resolved(
        image_id=image["id"],
        version=fields["version"],
        image_url=image_url,
        checksum_algorithm=algorithm,
        digest=digest,
        image_format=source["image_format"],
        signature=signer,
        checksums_url=checksums_url,
    )


def derived_digest(base_sha: str, playbook_files: Iterable[Path]) -> str:
    """Content key for a derived image: its base template plus its build inputs."""
    h = hashlib.sha256(base_sha.encode())
    for path in sorted(playbook_files):
        h.update(str(path).encode())
        h.update(path.read_bytes())
    return h.hexdigest()


# Naming and tags -----------------------------------------------------------


def tag_safe(value: str) -> str:
    value = TAG_UNSAFE.sub("-", value.lower()).strip("-")
    if not value:
        raise ValueError("empty tag")
    return value


def template_name(image_id: str, built: dt.date, digest: str) -> str:
    return NAME_UNSAFE.sub("-", f"tmpl-{image_id}-{built:%Y%m%d}-{digest[:8]}".lower())


def template_tags(image: dict, version: str, digest: str, built: dt.date, lifecycle: str,
                  base_vmid: int | None = None, login: str | None = None) -> list[str]:
    if lifecycle not in LIFECYCLE:
        raise ValueError(f"unknown lifecycle {lifecycle}")
    tags = {
        "template",
        tag_safe(f"img-{image['id']}"),
        tag_safe(f"rel-{image['release']}"),
        tag_safe(f"ver-{version}"),
        f"built-{built:%Y%m%d}",
        f"sha-{digest[:12]}",
        lifecycle,
    }
    if base_vmid is not None:
        # Derived templates record the base template they were built from, so
        # promotion can move a derived template only together with its base.
        tags.add(f"base-{base_vmid}")
    if login:
        # The login baked in as cloud-init's default user: clones need no
        # ciuser. Templates built before it have no such tag.
        tags.add(tag_safe(f"login-{login}"))
    return sorted(tags)


def parse_tags(raw: str | None) -> set[str]:
    return {t for t in re.split(r"[;,\s]+", raw or "") if t}


def tags_value(tags: Iterable[str]) -> str:
    return ";".join(sorted(set(tags)))


def lifecycle_of(tags: set[str]) -> str | None:
    states = [state for state in LIFECYCLE if state in tags]
    return states[0] if len(states) == 1 else None


def tag_value(tags: set[str], prefix: str) -> str | None:
    for tag in tags:
        if tag.startswith(prefix + "-"):
            return tag[len(prefix) + 1:]
    return None


def provenance(resolved_or_base: dict) -> str:
    """Template description: one `key: value` line per provenance field."""
    lines = ["Built by grumpyLab pve-template; do not edit by hand.", ""]
    for key, value in resolved_or_base.items():
        lines.append(f"- {key}: {value}")
    return "\n".join(lines)


# Allocation ----------------------------------------------------------------


def allocate_vmid(block: Iterable[int], used: set[int]) -> int:
    for vmid in block:
        if vmid not in used:
            return vmid
    raise RuntimeError("no free VMID left in the configured block")


GENERATION_SLOTS = 10


def image_vmids(block, slot: int) -> list[int]:
    """The ten template VMIDs of one image in a target's block: 9NIG, I = slot, G = generation."""
    start = block.start + slot * GENERATION_SLOTS
    return list(range(start, start + GENERATION_SLOTS))


def allocate_generation(ids: list[int], used: set[int], latest: int | None) -> int:
    """Next free generation slot after the newest template's VMID, wrapping round-robin."""
    if latest in ids:
        index = ids.index(latest) + 1
        ids = ids[index:] + ids[:index]
    for vmid in ids:
        if vmid not in used:
            return vmid
    raise RuntimeError(f"all {GENERATION_SLOTS} generation slots ({ids[0]}-{ids[-1]}) are in use; prune retired templates")


def test_vmid(template_vmid: int, block, test_block) -> int:
    """The test clone VMID mirroring a template VMID (9NIG -> 8NIG)."""
    if template_vmid not in block:
        raise RuntimeError(f"template VMID {template_vmid} is outside the target's block {block.start}-{block.end}")
    return test_block.start + (template_vmid - block.start)


def allocate_address(addresses: list[str], used: set[str]) -> str:
    """First CIDR-form address whose IP is not in `used` (bare IPs)."""
    for address in addresses:
        if str(ipaddress.ip_interface(address).ip) not in used:
            return address
    raise RuntimeError("no free build address left; add addresses to build_network")


def ipconfig_ip(value: str | None) -> str | None:
    """Extract the bare IP from a Proxmox ipconfigN value (ip=a.b.c.d/nn,gw=...)."""
    for part in (value or "").split(","):
        if part.startswith("ip=") and part[3:] not in ("dhcp", "auto"):
            return str(ipaddress.ip_interface(part[3:]).ip)
    return None
