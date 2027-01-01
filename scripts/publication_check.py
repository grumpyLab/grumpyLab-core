#!/usr/bin/env python3
"""Publication check: no value of an installation is in the public core.

The rules are in docs/specifications/data-specification.md#publication.

  publication_check.py check [PATH...]   every file of the core, and the branch's own commit messages;
                                         or only PATH, such as the text of a pull request
                                         (make publication-check, and part of make config-check)
  publication_check.py list [PATH...]    the same files, with the values found (make publication-list)
  publication_check.py history [--repo PATH] [--range REV]   commit data and ref names of a checkout
  publication_check.py github --repo OWNER/NAME              its tickets, pull requests and comments (gh)

Every file of the core is public: tracked, or new and not ignored. A file at a path that
belongs to a configuration (checkout_paths.py), such as hosts/, has no place in the core and
is refused whatever it holds. That needs no values, so make check and the public CI do it too.

The installation's values are built at run time from its configuration under
--config-dir (default: this checkout), from the files in SOURCES, and never stored.
The scan reads the contents and the names of the files. With an example configuration
there is nothing to scan for: check fails, so that nobody takes it for a clean result,
unless --allow-example says that it is only a part of make check or make config-check.

check names the place and the kind of a finding, never the value, so that its output can
go into a log or a private ticket; a part of a path that holds a value is shown as […].
list shows the values: its output stays on the machine.

history and github read what a public repository shows besides its files:
authors and committers, messages, branch and tag names, and on GitHub the
titles, texts, comments and logins of tickets and pull requests. Besides the
lab values they look for the operator's own names and addresses, from the
`operator_identity` list in IDENTITY, so that neither this script nor its
tests hold them. A finding that has been reviewed goes into ACCEPTED in the
configuration with --accept (its place, kind and a hash of the value) and is not
reported again.

Secret values (keys, password hashes) are never printed. Standard library and PyYAML.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Callable, Iterable, Iterator

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import checkout_paths  # noqa: E402
import dns_server_config  # noqa: E402  (the service names the core derives)
import node_pins  # noqa: E402  (the public CA's roots, which the core itself holds)

ROOT = Path(__file__).resolve().parents[1]
ACCEPTED = Path("metadata/publication/accepted.tsv")  # in the configuration
IDENTITY = Path("metadata/config/private/publication.yaml")  # operator_identity: [name, address, login, ...]

# Where the lab values come from, relative to the configuration directory. Every
# entry must match at least one file: a scan without its list proves nothing.
SOURCES = (
    "services/dns/zones/*.yaml",  # one zone per file: the domain and every record name
    "metadata/inventory/private/hosts.yml",
    "metadata/networks/segments.yaml",
    "metadata/config/**/*.yaml",
    "hosts/**/*.yaml",
    "metadata/config/private/ssh/known_hosts",
    "metadata/config/private/proxmox/ca/*.pem",
)
# Read where a configuration has them: recorded readings, such as a list of guests with their MAC addresses.
OPTIONAL_SOURCES = ("docs/records/*.yaml",)

# Generic words that are also names in a lab. They are left to the reader: searched,
# they would flag every file of the core. Only generic words belong here, never a
# name of this lab: a lab name listed here would hide that very name from the scan.
COMMON_WORDS = frozenset("""
    gamma delta epsilon eta theta iota kappa lambda omega
    test tests testing www mail smtp imap status grafana prometheus salt
    localhost wireguard ldap dns ntp proxy gateway router firewall
    primary private public hybrid shared local default example sandbox templates
    production foundation storage backup backups monitor monitoring
    root admin administrator agent debian ubuntu rocky fedora nobody daemon sudo adm
    users user operator automation ansible terraform cloud-user platform
    whoami openssh postgresql ingress argocd hostmaster apt-cache slapd nginx pveproxy podman
""".split())
# The core's own account model: role names that the
# specifications document, not facts of one lab.
GENERIC_ACCOUNTS = frozenset({
    "agent-ro", "agent-rw", "sandbox-operator", "template-builder", "host-key-reader",
})
# The core's own containers. An installation's entry in podman/services.yaml has these names, and they say nothing about it.
CORE_CONTAINERS = frozenset({"cert-get-put", "lab-watcher", "mail-hub", "package-cache", "playbook-runner"})
MIN_WORD = 4
PROJECT = "grumpylab"  # the project's name, public with the core, and its prefix for names
# Networks and addresses that say nothing about a lab.
GENERIC_NETWORKS = tuple(ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8",
    "169.254.0.0/16", "224.0.0.0/4", "240.0.0.0/4", "100.64.0.0/10",
    "10.88.0.0/16",  # Podman's default network, the same in every installation
    "192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24",
    "198.18.0.0/15",  # reserved for benchmarks (RFC 2544); the example lab's other segments
))
PUBLIC_RESOLVERS = frozenset(ipaddress.ip_address(a) for a in (
    "1.1.1.1", "1.0.0.1", "8.8.8.8", "8.8.4.4", "9.9.9.9", "149.112.112.112",
))
MIN_PREFIX = 16  # a wider network in the configuration is a rule, not a fact
# Proxmox VE's own MAC prefix: an address under it may be a real guest's.
PROXMOX_OUI = "bc2411"

LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
IPV4 = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?:/(\d{1,2}))?(?!\d)(?!\.\d)")
MAC = re.compile(r"(?<![0-9A-Fa-f:-])([0-9A-Fa-f]{2}(?:([:-])[0-9A-Fa-f]{2})(?:\2[0-9A-Fa-f]{2}){4})(?![0-9A-Fa-f:-])")
MAC_IN_NAME = re.compile(r"\benx([0-9a-fA-F]{12})\b")
SSH_KEY = re.compile(r"\b(?:ssh-(?:ed25519|rsa|dss)|ecdsa-sha2-nistp\d+|sk-[a-z0-9@.-]+)\s+(AAAA[A-Za-z0-9+/]{16,}={0,3})")
PEM = re.compile(r"-----BEGIN ([A-Z ]+)-----\s*(.*?)-----END \1-----", re.S)
DN_PART = re.compile(r"\b(uid|cn)=([^,\s]+)", re.I)
ACCOUNT_FIELD = re.compile(r"(?:^|_)(?:users?|user_?name|owner|login)$")
HOST_FIELD = re.compile(r"(?:^|_)(?:name|hostname|host|node|nodes|fqdn|jump_hosts?|pair)$")

# Patterns found without a list. Their matches are never printed.
SECRET_PATTERNS = {
    "password-hash": re.compile(r"\$(?:1|2[aby]|5|6|y|gy|7)\$[./A-Za-z0-9$]{16,}"),
    "private-key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
}
# A dated decision of the operator: the public text states the rule, the private
# record keeps the words. Quotes without a date are left to the reader.
QUOTE = re.compile(r"\boperator\b[^.\n]{0,40}\b20\d\d-\d\d-\d\d\b", re.I)
REDACTED = frozenset(SECRET_PATTERNS)  # a key is shown by its label, never its text


class CheckError(Exception):
    pass


# --- files ------------------------------------------------------------------


def tracked_files(root: Path, *options: str) -> list[str]:
    out = subprocess.run(
        ["git", "-c", f"safe.directory={root}", "-C", str(root), "ls-files", "-z", *options],
        check=True, capture_output=True,
    ).stdout
    return sorted(p for p in out.decode("utf-8", "surrogateescape").split("\0") if p)


def public_files(root: Path) -> list[str]:
    """The core's files: tracked ones, and new ones that Git doesn't ignore."""
    names = tracked_files(root, "--cached", "--others", "--exclude-standard")
    return sorted({name for name in names if (root / name).exists() or (root / name).is_symlink()})


def misplaced(names: Iterable[str]) -> list[str]:
    """Where files of a configuration lie in the core. Only the folder: a file's name may be a value."""
    counts: dict[str, int] = {}
    for name in names:
        if checkout_paths.side(name) == "config":
            prefix = next(p for p in checkout_paths.CONFIG_PATHS if name == p or name.startswith(p + "/"))
            counts[prefix] = counts.get(prefix, 0) + 1
    return [f"{prefix}: {n} file{'s' if n > 1 else ''}" for prefix, n in sorted(counts.items())]


# --- lab values -------------------------------------------------------------


@dataclass
class LabValues:
    words: dict[str, str] = field(default_factory=dict)  # lower-case value -> kind
    addresses: set = field(default_factory=set)
    networks: set = field(default_factory=set)
    macs: set[str] = field(default_factory=set)  # 12 lower-case hex digits
    keys: dict[str, str] = field(default_factory=dict)  # search text -> label
    _pattern: re.Pattern | None = None

    def add_word(self, value: str, kind: str) -> None:
        value = value.strip().strip(".").lower()
        if (len(value) < MIN_WORD or value in COMMON_WORDS | CORE_CONTAINERS or value in GENERIC_ACCOUNTS
                or value.startswith(PROJECT) or value.isdigit()
                or not re.fullmatch(r"[a-z0-9][a-z0-9._@=,-]*", value)):
            return
        # A domain or a name with dots outranks the account or host of the same text.
        self.words.setdefault(value, kind)

    def add_host(self, value: str, domains: Iterable[str]) -> None:
        value = value.strip().rstrip(".").lower()
        if re.fullmatch(LABEL, value):
            # The core derives some service names itself (ldap01, ns1): the same in every
            # installation, so not a lab value. A full name with the lab's domain still is.
            if not dns_server_config.derived_name(value):
                self.add_word(value, "host")
            return
        for domain in domains:
            if value.endswith("." + domain):
                self.add_word(value, "fqdn")
                self.add_host(value[: -len(domain) - 1].split(".")[0], ())

    def add_address(self, token: str, prefix: str | None) -> None:
        try:
            if prefix is not None:
                net = ipaddress.ip_network(f"{token}/{prefix}", strict=False)
                if net.prefixlen >= MIN_PREFIX and not any(net == g for g in GENERIC_NETWORKS) \
                        and not any(net.subnet_of(g) for g in GENERIC_NETWORKS[-4:]):
                    self.networks.add(net)
                return
            address = ipaddress.ip_address(token)
        except ValueError:
            return
        if not generic_address(address):
            self.addresses.add(address)

    def add_key(self, body: str, kind: str) -> None:
        lines = [line for line in body.split() if len(line) >= 32]
        body = re.sub(r"\s+", "", body).rstrip("=")
        if len(body) < 48 or not lines:
            return
        label = f"{kind} sha256:{hashlib.sha256(body.encode()).hexdigest()[:12]}"
        # A part from the end: the start of a key is the same for every key of its type. It must stand in one line,
        # because files are searched line by line and a certificate's last line is often short.
        self.keys[lines[-1].rstrip("=")[-32:]] = label

    def add_identity(self, value: str) -> None:
        """A name, address or login of the operator: always searched, whatever it looks like."""
        value = " ".join(value.split()).lower()
        if len(value) >= 3:
            self.words[value] = "identity"
            self._pattern = None

    def counts(self) -> dict[str, int]:
        kinds: dict[str, int] = {}
        for kind in self.words.values():
            kinds[kind] = kinds.get(kind, 0) + 1
        kinds.update(address=len(self.addresses), network=len(self.networks), mac=len(self.macs), key=len(self.keys))
        return kinds

    def pattern(self) -> re.Pattern:
        """Any name under a lab domain first, as one finding; then the listed words, longest first."""
        if self._pattern is None:
            domains = sorted((w for w, k in self.words.items() if k == "domain" and "=" not in w), key=len, reverse=True)
            words = sorted(self.words, key=lambda w: (-len(w), w))
            fqdn = rf"(?P<fqdn>(?:{LABEL}\.)+(?:{'|'.join(map(re.escape, domains))}))" if domains else r"(?!)"
            body = "|".join(re.escape(w) for w in words) or r"(?!)"
            self._pattern = re.compile(rf"(?<![A-Za-z0-9])(?:{fqdn}|{body})(?![A-Za-z0-9])", re.I)
        return self._pattern

    def kind(self, match: re.Match) -> str:
        return "fqdn" if match.group("fqdn") else self.words[match.group(0).lower()]


def generic_address(address) -> bool:
    return (address in PUBLIC_RESOLVERS or address.is_loopback or address.is_unspecified
            or address.is_multicast or address.is_link_local or address.is_reserved
            or str(address).startswith("255.")
            or any(address in net for net in GENERIC_NETWORKS[-4:]))  # documentation and benchmark ranges


def source_files(config: Path) -> tuple[list[Path], list[str]]:
    files: list[Path] = []
    errors: list[str] = []
    for pattern in SOURCES + OPTIONAL_SOURCES:
        found = sorted(p for p in config.glob(pattern) if p.is_file())
        if not found and pattern in SOURCES:
            errors.append(f"lab-value source missing: {config / pattern} (run the scan from the private configuration)")
        files.extend(p for p in found if p not in files)
    return files, errors


def zone_domain(path: Path) -> str:
    return path.name.removesuffix(".yaml").rstrip(".").lower()


def build_values(config: Path) -> LabValues:
    """The lab values of the configuration at `config`. Raises CheckError if a source is missing."""
    files, errors = source_files(config)
    if errors:
        raise CheckError("\n".join(errors))
    values = LabValues()
    zones = [p for p in files if p.match("services/dns/zones/*.yaml")]
    domains = {zone_domain(p) for p in zones}
    loaded = {p: list(yaml.safe_load_all(p.read_text())) if p.suffix in (".yaml", ".yml") else None for p in files}
    for docs in loaded.values():
        for doc in docs or ():
            for key, value in walk(doc):
                if key == "search_domain" and isinstance(value, str):
                    domains.add(value.rstrip(".").lower())
    for domain in domains:
        values.add_word(domain, "domain")
        values.add_word(",".join(f"dc={label}" for label in domain.split(".")[:-1]), "domain")
    for zone in zones:
        domain = zone_domain(zone)
        for doc in loaded[zone] or ():
            for record in doc or {}:
                record = str(record)
                if record and not record.startswith(("*", "_")):
                    values.add_host(f"{record}.{domain}", domains)
                    values.add_host(record.split(".")[0], domains)
    for path, docs in loaded.items():
        if docs is None:
            collect_text(path.read_text(), values, domains)
            continue
        for doc in docs:
            collect_tree(doc, values, domains)
    for entry in identity(config):
        values.add_identity(entry)
    return values


def identity(config: Path) -> list[str]:
    """The operator's names, addresses and logins (IDENTITY); none while the file is absent."""
    path = config / IDENTITY
    if not path.exists():
        return []
    data = yaml.safe_load(path.read_text()) or {}
    entries = data.get("operator_identity") if isinstance(data, dict) else None
    if entries is None:
        return []
    if not isinstance(entries, list) or not all(isinstance(e, str) and e.strip() for e in entries):
        raise CheckError(f"{IDENTITY}: operator_identity must be a list of names, addresses and logins")
    return entries


def walk(node, key: str = "", parent: str = "") -> Iterator[tuple[str, object]]:
    """(key, value) for every value of a YAML tree; list items keep their list's key."""
    if isinstance(node, dict):
        for k, v in node.items():
            yield str(k), v
            yield from walk(v, str(k), key)
    elif isinstance(node, list):
        for item in node:
            yield key, item
            yield from walk(item, key, parent)


# Proxmox storage IDs (a node's `storage` list, `transfer_storage`, `datastore_id` ...):
# an installation names them after its own appliances. Proxmox's own defaults are not lab values.
STORAGE_FIELD = re.compile(r"(^|_)(storage|datastore_id)(_names)?$")
DEFAULT_STORAGE = frozenset({"local", "local-lvm", "local-zfs"})


def collect_tree(doc, values: LabValues, domains: set[str]) -> None:
    for key, value in walk(doc):
        if key == "hosts" and isinstance(value, dict):
            for name in value:
                values.add_host(str(name), domains)
        if isinstance(value, str):
            if HOST_FIELD.search(key):
                values.add_host(value, domains)
            if STORAGE_FIELD.search(key) and value not in DEFAULT_STORAGE:
                values.add_word(value, "storage")
            if ACCOUNT_FIELD.search(key) and "=" not in value:
                values.add_word(value.split("@")[0], "account")
            collect_text(value, values, domains)
        elif isinstance(value, dict) and ACCOUNT_FIELD.search(key) and isinstance(value.get("name"), str):
            values.add_word(value["name"], "account")


def collect_text(text: str, values: LabValues, domains: set[str]) -> None:
    for match in IPV4.finditer(text):
        values.add_address(match.group(1), match.group(2))
    for mac in mac_tokens(text):
        values.macs.add(mac)
    for match in SSH_KEY.finditer(text):
        values.add_key(match.group(1), "key")
    for match in PEM.finditer(text):
        # The public CA's four roots, known by their fingerprints, are everybody's. Any other certificate is an installation's.
        if "PRIVATE" not in match.group(1) and not node_pins.known_root(match.group(0)):
            values.add_key(match.group(2), "certificate")
    for match in DN_PART.finditer(text):
        values.add_word(match.group(2), "account")
    for domain in domains:
        for match in re.finditer(rf"\b((?:{LABEL}\.)+{re.escape(domain)})\.?(?![A-Za-z0-9-])", text, re.I):
            values.add_host(match.group(1), domains)


def mac_tokens(text: str) -> Iterator[str]:
    for match in MAC.finditer(text):
        yield re.sub(r"[:-]", "", match.group(1)).lower()
    for match in MAC_IN_NAME.finditer(text):
        yield match.group(1).lower()


# --- scan ---------------------------------------------------------------------


@dataclass(frozen=True)
class Finding:
    path: str
    line: int  # 0: the file name
    kind: str
    value: str

    @property
    def where(self) -> str:
        return f"{self.path}:{self.line}" if self.line else f"{self.path} (file name)"

    def __str__(self) -> str:
        shown = "(not shown)" if self.kind in REDACTED else self.value
        return f"{self.where}: {self.kind} {shown}"


def scan_text(path: str, line_no: int, text: str, values: LabValues) -> Iterator[Finding]:
    for match in values.pattern().finditer(text):
        yield Finding(path, line_no, values.kind(match), match.group(0))
    for match in IPV4.finditer(text):
        try:
            address = ipaddress.ip_address(match.group(1))
        except ValueError:
            continue
        net = None
        if match.group(2) is not None:
            try:
                net = ipaddress.ip_network(match.group(0), strict=False)
            except ValueError:
                pass
        if (address in values.addresses or net in values.networks
                or any(address in lab for lab in values.networks)):
            yield Finding(path, line_no, "address", match.group(0))
    for mac in mac_tokens(text):
        if mac in values.macs or mac.startswith(PROXMOX_OUI):
            yield Finding(path, line_no, "mac", mac)
    for needle, label in values.keys.items():
        if needle in text:
            yield Finding(path, line_no, "key", label)
    for kind, pattern in SECRET_PATTERNS.items():
        for _ in pattern.finditer(text):
            yield Finding(path, line_no, kind, "")
    for match in QUOTE.finditer(text):
        yield Finding(path, line_no, "quote", match.group(0))


def file_contents(root: Path, names: Iterable[str]) -> Iterator[tuple[str, int, str]]:
    for name in names:
        path = root / name
        if path.is_symlink():
            yield name, 1, str(Path(path.readlink()))
            continue
        if not path.is_file():
            continue
        data = path.read_bytes()
        if b"\0" in data[:8192]:
            continue  # binary
        for number, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
            yield name, number, line


def file_names(root: Path, names: Iterable[str]) -> Iterator[tuple[str, int, str]]:
    for name in names:
        yield name, 0, name


# What the scan reads: each yields (file, line, text). Commit data, tickets and
# pull requests have commands of their own below.
TARGETS: dict[str, Callable[[Path, Iterable[str]], Iterator[tuple[str, int, str]]]] = {
    "contents": file_contents,
    "names": file_names,
}


def _lines(place: str, text: str) -> Iterator[tuple[str, int, str]]:
    for number, line in enumerate((text or "").splitlines(), 1):
        yield place, number, line


def commit_data(repo: Path, revisions: list[str]) -> Iterator[tuple[str, int, str]]:
    """Authors, committers and messages of the commits, then every branch and tag name."""
    def git(*args: str) -> str:
        run = subprocess.run(["git", "-c", f"safe.directory={repo}", "-C", str(repo), *args],
                             capture_output=True, text=True)
        if run.returncode != 0:
            raise CheckError(f"git {args[0]} in {repo}: {run.stderr.strip() or run.returncode}")
        return run.stdout

    log = git("log", "--format=%H%x1f%an <%ae>%x1f%cn <%ce>%x1f%B%x1e", *(revisions or ["--all"]))
    for record in log.split("\x1e"):
        record = record.strip("\n")
        if not record:
            continue
        sha, author, committer, message = record.split("\x1f", 3)
        place = f"commit {sha[:12]}"
        yield f"{place} author", 1, author
        yield f"{place} committer", 1, committer
        yield from _lines(f"{place} message", message)
    for ref in git("for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes", "refs/tags").splitlines():
        yield "ref name", 1, ref


def gh_items(path: str) -> list[dict]:
    """Every item of a GitHub list, through gh, one JSON object per line."""
    try:
        run = subprocess.run(["gh", "api", "--paginate", path, "--jq", ".[]"], capture_output=True, text=True)
    except FileNotFoundError:
        raise CheckError("gh is not installed here; the toolbox has no GitHub access, so run github on the host") from None
    if run.returncode != 0:
        raise CheckError(f"gh api {path.split('?')[0]}: {run.stderr.strip() or run.returncode}")
    return [json.loads(line) for line in run.stdout.splitlines() if line.strip()]


def github_items(slug: str, items: Callable[[str], list[dict]] | None = None) -> Iterator[tuple[str, int, str]]:
    """Titles, texts, authors and branch names of tickets and pull requests, and every comment."""
    items = items or gh_items
    for item in items(f"repos/{slug}/issues?state=all&per_page=100"):
        place = f"{'pull request' if 'pull_request' in item else 'ticket'} #{item['number']}"
        yield f"{place} title", 1, item.get("title") or ""
        yield from _lines(f"{place} text", item.get("body") or "")
        yield f"{place} author", 1, (item.get("user") or {}).get("login", "")
    for pull in items(f"repos/{slug}/pulls?state=all&per_page=100"):
        yield f"pull request #{pull['number']} branch", 1, (pull.get("head") or {}).get("ref", "")
    for kind, path, link in (("comment", "issues/comments", "issue_url"),
                             ("review comment", "pulls/comments", "pull_request_url")):
        for comment in items(f"repos/{slug}/{path}?per_page=100"):
            place = f"{kind} {comment['id']} on #{str(comment.get(link, '')).rsplit('/', 1)[-1]}"
            yield f"{place} author", 1, (comment.get("user") or {}).get("login", "")
            yield from _lines(place, comment.get("body") or "")


def scan(root: Path, names: Iterable[str], values: LabValues) -> list[Finding]:
    names = list(names)
    findings: list[Finding] = []
    for target in TARGETS.values():
        for name, number, text in target(root, names):
            findings.extend(scan_text(name, number, text, values))
    return findings


# --- the test data against the real configuration ------------------------------------

# tests/config is invented (grumpyLab-core#10). Names and addresses are caught by the
# scan above; this catches what it can't see: values a test data file shares with its
# real counterpart.
TEST_DATA = Path("tests/config")
SHARED_NUMBER = re.compile(r"(?<![\w.:-])\d{4,}(?![\w.:-])")
SHARED_HEX = re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{8,}(?![0-9A-Za-z])")
SHARED_MAC = re.compile(r"(?<![0-9A-Fa-f:])[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}(?![0-9A-Fa-f:])")
SHARED_TEXT_WORDS = 5  # a note or comment of this many words or more, in YAML data only
SHARED_TEXT_SUFFIXES = (".yaml", ".yml")
# Terraform lock files hold the providers' published hashes, the same everywhere.
SHARED_SKIPPED = (".terraform.lock.hcl",)
# Generic values that both may hold, each with its reason.
SHARED_ACCEPTED = {
    "1000": "the offset of the VMID rule in the technical specification",
    "1209600": "the SOA expire RFC 1912 recommends",
    "3142": "apt-cacher-ng's port, fixed in the package cache's image",
    "3600": "the usual DNS TTL and SOA refresh",
    "6000": "the start of the sandbox's VMID range, technical specification",
    "6999": "the end of the sandbox's VMID range, technical specification",
    "8006": "Proxmox's API port",
}
# The template VMID blocks: 9N00-9N99 and their test blocks 8N00-8N99, a rule of the specification.
SHARED_ACCEPTED_PATTERN = re.compile(r"[89]\d(?:00|99)")


def shared_tokens(text: str, with_text: bool = True) -> set[tuple[str, str]]:
    """The distinctive values of a file: long numbers, hex IDs, MAC addresses, and in YAML longer texts."""
    found = {("number", m) for m in SHARED_NUMBER.findall(text)}
    found |= {("hex id", m.lower()) for m in SHARED_HEX.findall(text) if not m.isdigit()}
    found |= {("MAC address", m.lower()) for m in SHARED_MAC.findall(text)}
    for line in text.splitlines() if with_text else ():
        words = re.sub(r"^\s*(?:#|-\s+|[\w.-]+:\s*)*", "", line).strip(" '\"").split()
        if len(words) >= SHARED_TEXT_WORDS:
            found.add(("text", " ".join(words).lower()))
    return {(kind, value) for kind, value in found
            if value not in SHARED_ACCEPTED and not (kind == "number" and SHARED_ACCEPTED_PATTERN.fullmatch(value))}


def test_data_errors(root: Path, config: Path) -> list[str]:
    """Each test data file against the same path in the real configuration. Values are not printed."""
    errors = []
    for path in sorted(p for p in (root / TEST_DATA).rglob("*") if p.is_file() and ".terraform" not in p.parts):
        relative = path.relative_to(root / TEST_DATA)
        counterpart = config / relative
        if not counterpart.is_file() or path.name in SHARED_SKIPPED:
            continue
        test, real = path.read_text(errors="ignore"), counterpart.read_text(errors="ignore")
        text = path.suffix in SHARED_TEXT_SUFFIXES
        for kind, value in sorted(shared_tokens(test, text) & shared_tokens(real, text)):
            errors.append(f"{TEST_DATA / relative}: a {kind} that the same file in the configuration also has")
    return errors


def _git(root: Path, *args: str) -> str:
    run = subprocess.run(["git", "-c", f"safe.directory={root}", "-C", str(root), *args], capture_output=True, text=True)
    return run.stdout.strip() if run.returncode == 0 else ""


def branch_texts(root: Path) -> Iterator[tuple[str, int, str]]:
    """The branch's name and the messages of its own commits since origin/main.

    Their authors are left out: the identity check looks at those.
    """
    yield "branch name", 1, _git(root, "branch", "--show-current")
    for sha in _git(root, "rev-list", "origin/main..HEAD").split():
        yield from _lines(f"commit {sha[:12]} message", _git(root, "log", "-1", "--format=%B", sha))


def masked(path: str, values: LabValues) -> str:
    """The path without the parts that hold a value."""
    return "/".join("[…]" if any(scan_text(path, 0, part, values)) else part for part in path.split("/"))


def cmd_check(root: Path, config: Path, paths: list[str], accept: bool, allow_example: bool) -> int:
    wrong = [] if paths else misplaced(public_files(root))
    if wrong:
        report("Publication check: files of a configuration are in the core", [
            *wrong,
            "Move them to the installation's private configuration. If they were committed, take them out of the"
            " branch's history before a push; if they were pushed, tell the operator at once.",
        ])
        return 1
    if checkout_paths.example(config):
        if paths or not allow_example:
            raise CheckError("nothing was scanned: the configuration is an example. "
                             f"Name the installation's in {checkout_paths.CONFIG_VARIABLE}")
        print("publication-check: no file of a configuration is in the core. Nothing was scanned for an "
              "installation's values, the configuration is an example. "
              f"Run make publication-check with {checkout_paths.CONFIG_VARIABLE} before a push.")
        return 0
    missing = [name for name in paths if not (root / name).is_file()]
    if missing:
        raise CheckError(f"not a file: {', '.join(missing)}")
    values = build_values(config)
    shared = [] if paths else test_data_errors(root, config)
    if shared:
        report("Publication check: the test data shares values with the real configuration", [
            *(f"{masked(name, values)}:{rest}" for name, _, rest in (line.partition(":") for line in shared)),
            "Write the test data's values by hand (tests/config). A generic value both may hold goes into"
            " SHARED_ACCEPTED in scripts/publication_check.py, with its reason.",
        ])
    names = paths or public_files(root)
    findings = scan(root, names, values)
    if not paths:
        if _git(root, "rev-parse", "--verify", "--quiet", "origin/main"):
            findings += [f for place, number, text in branch_texts(root) for f in scan_text(place, number, text, values)]
        else:
            print("publication-check: the branch's name and commit messages were not read, there is no origin/main here.")
    new = unaccepted(config, findings, accept)
    if new:
        report("Publication check: an installation's values in what is public", [
            *(f"{Finding(masked(f.path, values), f.line, f.kind, f.value).where}: {f.kind}" for f in new),
            "See the values with make publication-list PUBLICATION_ARGS='<path>', on your machine only. Replace"
            " them with the example lab's (docs/example-lab.yaml), or move them to the configuration.",
        ])
    if new or shared:
        return 1
    print(f"Publication check passed: {len(names)} files, no new findings ({len(findings) - len(new)} accepted).")
    return 0


def cmd_list(root: Path, config: Path, paths: list[str]) -> int:
    values = build_values(config)
    names = paths or public_files(root)
    for finding in sorted(scan(root, names, values), key=lambda f: (f.path, f.line, f.kind)):
        print(finding)
    print("values: " + ", ".join(f"{n} {kind}" for kind, n in sorted(values.counts().items())), file=sys.stderr)
    return 0


# --- commit data, tickets and pull requests ----------------------------------------


def accepted_key(finding: Finding) -> str:
    """Place, kind and a hash of the value: the value itself is not written down."""
    digest = hashlib.sha256(finding.value.lower().encode()).hexdigest()[:16]
    return f"{finding.path}\t{finding.kind}\t{digest}"


def read_accepted(path: Path) -> set[str]:
    if not path.exists():
        return set()
    return {line for line in path.read_text().splitlines() if line and not line.startswith("#")}


ACCEPTED_HEADER = """\
# Findings of the core's publication_check.py that were reviewed and accepted:
# place, kind, and the first 16 hex digits of the SHA-256 of the value in lower case.
# Written with --accept; each line is seen in the pull request that adds it.
"""


def unaccepted(config: Path, findings: list[Finding], accept: bool) -> list[Finding]:
    """The findings that the configuration's list doesn't accept; with accept, it takes them all."""
    accepted = read_accepted(config / ACCEPTED)
    new = [f for f in findings if accepted_key(f) not in accepted]
    if not accept:
        return new
    path = config / ACCEPTED
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(ACCEPTED_HEADER + "".join(f"{key}\n" for key in sorted(accepted | {accepted_key(f) for f in new})))
    print(f"Accepted {len(new)} findings in the configuration's {ACCEPTED}.")
    return []


def cmd_places(config: Path, texts: Iterable[tuple[str, int, str]], accept: bool) -> int:
    values = build_values(config)
    findings = [f for place, number, text in texts for f in scan_text(place, number, text, values)]
    new = unaccepted(config, findings, accept)
    for finding in new:
        print(finding)
    if new:
        report("Publication check: lab values or the operator's identity outside the files", [
            f"{len(new)} findings above. Change what can be changed (a ticket, a comment); before"
            " publishing, rewrite commit data with the operator. Accept the rest with --accept,"
            " seen in a pull request.",
        ])
        return 1
    print(f"Publication check passed: no new findings ({len(findings) - len(new)} accepted).")
    return 0


def report(title: str, lines: list[str]) -> None:
    print(f"{title}:", file=sys.stderr)
    for line in lines:
        print(f" - {line}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("command", choices=("check", "list", "history", "github"))
    parser.add_argument("paths", nargs="*", help="check, list: only these files")
    parser.add_argument("--root", type=Path, default=ROOT, help="the checkout (default: this one)")
    parser.add_argument("--config-dir", type=Path, help="the private configuration (default: --root)")
    parser.add_argument("--repo", help="history: the checkout to read (default: --root); github: OWNER/NAME")
    parser.add_argument("--range", action="append", default=[], metavar="REV",
                        help="history: revisions for git log (default: --all)")
    parser.add_argument("--accept", action="store_true", help="check, history, github: accept every finding")
    parser.add_argument("--allow-example", action="store_true",
                        help="check: an example configuration is fine, as in make check")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    config = (args.config_dir or root).resolve()
    try:
        if args.command == "history":
            repo = Path(args.repo).resolve() if args.repo else root
            return cmd_places(config, commit_data(repo, args.range), args.accept)
        if args.command == "github":
            if not args.repo or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo):
                raise CheckError("github needs --repo OWNER/NAME")
            return cmd_places(config, github_items(args.repo), args.accept)
        if args.command == "check":
            return cmd_check(root, config, args.paths, args.accept, args.allow_example)
        return cmd_list(root, config, args.paths)
    except CheckError as exc:
        print(f"Publication check: {exc}", file=sys.stderr)
        return 1


# Links from the core's Markdown (core#9). A relative link in a file of side core
# must lead to a file the public core will have: side core. The root README.md is
# the one exception. Without `sides`, every tracked file is core, so dead links are
# still found.
MARKDOWN_LINK = re.compile(r"\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
LINK_EXCEPTIONS = frozenset({"README.md"})


def core_link_errors(root: Path, sides: dict[str, str] | None = None) -> list[str]:
    """`file:line: target (side)` for each link from a core Markdown file to a file outside the core."""
    import posixpath

    if sides is None:
        sides = {name: "core" for name in tracked_files(root)}
    in_core = {name for name, side in sides.items() if side == "core"}
    errors = []
    for name in sorted(n for n, side in sides.items() if side == "core" and n.endswith(".md")):
        fence = False
        for number, line in enumerate((root / name).read_text().splitlines(), 1):
            if line.lstrip().startswith("```"):
                fence = not fence
            if fence:
                continue
            for target in MARKDOWN_LINK.findall(line):
                if re.match(r"[a-z][a-z0-9+.-]*:", target, re.I) or target.startswith("#"):
                    continue  # a URL, or an anchor in the same file
                path = target.split("#", 1)[0]
                resolved = posixpath.normpath(posixpath.join(posixpath.dirname(name), path)).rstrip("/")
                if resolved in LINK_EXCEPTIONS or resolved in in_core:
                    continue
                if any(core.startswith(resolved + "/") for core in in_core):
                    continue  # a folder the core has files in
                side = sides.get(resolved, "not a tracked file")
                errors.append(f"{name}:{number}: {target} ({side})")
    return errors


# Names of private files in any core file, link or not (core#9): the tracker and a
# document under docs/ that isn't core. A configuration's own paths (metadata/config,
# hosts, the Terraform environments, services) aren't under docs/ and stay allowed.
# Untracked names, such as a test's invented docs/x.md, aren't files of anyone.
TRACKER = "TODO" + ".md"  # spelled apart, so that this file doesn't name it
DOCS_NAME = re.compile(r"(?<![\w./-])(?:\.\./|\./)*(docs/[\w./-]*\w)")


def core_reference_errors(root: Path, sides: dict[str, str] | None = None) -> list[str]:
    """`file:line: name (side)` for each mention in a core file of the tracker or a non-core file under docs/."""
    if sides is None:
        sides = {name: "core" for name in tracked_files(root)}
    tracker = re.compile(rf"(?<![\w-]){re.escape(TRACKER)}")
    errors = []
    for name in sorted(n for n, side in sides.items() if side == "core"):
        try:
            text = (root / name).read_text()
        except (OSError, UnicodeDecodeError):
            continue  # a binary file or a link to a folder
        for number, line in enumerate(text.splitlines(), 1):
            found = [TRACKER] if tracker.search(line) else []
            found += [doc for doc in DOCS_NAME.findall(line) if doc in sides and sides[doc] != "core"]
            errors += [f"{name}:{number}: {doc} ({sides.get(doc, 'private')})" for doc in found]
    return errors


if __name__ == "__main__":
    raise SystemExit(main())
