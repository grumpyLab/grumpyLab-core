#!/usr/bin/env python3
"""Publication check: every tracked file has a side, and no lab value enters a public one.

The rules are in docs/data-specification.md#publication.

  publication_check.py check           sides, then the scan against the baseline (make publication-check)
  publication_check.py list [PATH...]  every finding of the public files, or of PATH (make publication-list)
  publication_check.py baseline        rewrite the baseline after a clean-up (make publication-baseline)
  publication_check.py history [--repo PATH] [--range REV]   commit data and ref names of a checkout
  publication_check.py github --repo OWNER/NAME              its tickets, pull requests and comments (gh)

Sides (SIDES, one line per tracked file): `core`, `config-public` and `split` files
are public-side and scanned; `private` files are not. A tracked file without a line,
or a line without a tracked file, fails the check.

The lab values are built at run time from the private configuration under
--config-dir (default: this checkout), from the files in SOURCES, and never stored.
The scan reads the contents and the names of public-side files. BASELINE holds
today's number of findings per file: the check fails when a number differs, so a
number can only fall, and the change that cleans a file lowers it.

history and github read what a public repository shows besides its files:
authors and committers, messages, branch and tag names, and on GitHub the
titles, texts, comments and logins of tickets and pull requests. Besides the
lab values they look for the operator's own names and addresses, from the
`operator_identity` list in IDENTITY, so that neither this script nor its
tests hold them. A finding that has been reviewed goes into ACCEPTED with
--accept (its place, kind and a hash of the value) and is not reported again.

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
import dns_server_config  # noqa: E402  (the service names the core derives)

ROOT = Path(__file__).resolve().parents[1]
SIDES = Path("metadata/publication/sides.tsv")
BASELINE = Path("metadata/publication/scan-baseline.tsv")
ACCEPTED = Path("metadata/publication/accepted.tsv")
IDENTITY = Path("metadata/config/private/publication.yaml")  # operator_identity: [name, address, login, ...]
PUBLIC_SIDES = ("core", "config-public", "split")
ALL_SIDES = (*PUBLIC_SIDES, "private")
HELP = "docs/data-specification.md#publication"

# Where the lab values come from, relative to the configuration directory. Every
# entry must match at least one file: a scan without its list proves nothing.
SOURCES = (
    "services/dns/zones/*.yaml",  # one zone per file: the domain and every record name
    "metadata/inventory/private/hosts.yml",
    "metadata/networks/segments.yaml",
    "metadata/config/**/*.yaml",
    "hosts/**/*.yaml",
    "virtual-machines/definitions/*.yaml",
    "metadata/config/private/ssh/known_hosts",
    "metadata/config/private/proxmox/ca/*.pem",
)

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
    whoami openssh postgresql ingress argocd hostmaster apt-cache
""".split())
# The core's own account model: role names that the
# specifications document, not facts of one lab.
GENERIC_ACCOUNTS = frozenset({
    "agent-ro", "agent-rw", "sandbox-operator", "template-builder", "host-key-reader",
})
MIN_WORD = 4
PROJECT = "grumpylab"  # the project's name, public with the core, and its prefix for names
# Networks and addresses that say nothing about a lab.
GENERIC_NETWORKS = tuple(ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8",
    "169.254.0.0/16", "224.0.0.0/4", "240.0.0.0/4", "100.64.0.0/10",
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


# --- sides ------------------------------------------------------------------


def tracked_files(root: Path) -> list[str]:
    out = subprocess.run(
        ["git", "-c", f"safe.directory={root}", "-C", str(root), "ls-files", "-z"],
        check=True, capture_output=True,
    ).stdout
    return sorted(p for p in out.decode("utf-8", "surrogateescape").split("\0") if p)


def read_sides(path: Path) -> tuple[dict[str, str], list[str]]:
    """The sides list as {path: side}, and every malformed line as an error."""
    sides: dict[str, str] = {}
    errors: list[str] = []
    previous = ""
    for number, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        where = f"{path.name}:{number}"
        if len(parts) != 2 or not parts[0]:
            errors.append(f"{where}: expected 'path<TAB>side', got {line!r}")
            continue
        name, side = parts
        if side not in ALL_SIDES:
            errors.append(f"{where}: {name}: unknown side {side!r}; use one of {', '.join(ALL_SIDES)}")
        if name in sides:
            errors.append(f"{where}: {name} is listed twice")
        elif name < previous:
            errors.append(f"{where}: {name} is out of order; keep the list sorted by path")
        sides[name] = side
        previous = max(previous, name)
    return sides, errors


def side_errors(root: Path, sides_path: Path | None = None) -> list[str]:
    """Every problem with the sides list: format, files without a side, sides without a file."""
    sides_path = sides_path or root / SIDES
    if not sides_path.is_file():
        return [f"{SIDES}: missing; every tracked file needs a side ({HELP})"]
    sides, errors = read_sides(sides_path)
    tracked = tracked_files(root)
    tracked_set = set(tracked)
    for name in tracked:
        if name not in sides:
            errors.append(
                f"{name}: no side. Add a line '{name}<TAB>SIDE' to {SIDES}, with SIDE one of "
                f"{', '.join(ALL_SIDES)}. In doubt, private ({HELP})."
            )
    for name in sides:
        if name not in tracked_set:
            errors.append(f"{name}: listed in {SIDES} but not tracked. Remove its line, or rename it with the file.")
    return errors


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
        if (len(value) < MIN_WORD or value in COMMON_WORDS or value in GENERIC_ACCOUNTS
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
        body = re.sub(r"\s+", "", body).rstrip("=")
        if len(body) < 48:
            return
        label = f"{kind} sha256:{hashlib.sha256(body.encode()).hexdigest()[:12]}"
        # A part from the end: the start of a key is the same for every key of its type.
        self.keys[body[-32:]] = label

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
    for pattern in SOURCES:
        found = sorted(p for p in config.glob(pattern) if p.is_file())
        if not found:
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
        if "PRIVATE" not in match.group(1):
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

    def __str__(self) -> str:
        shown = "(not shown)" if self.kind in REDACTED else self.value
        where = f"{self.path}:{self.line}" if self.line else f"{self.path} (file name)"
        return f"{where}: {self.kind} {shown}"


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
        run = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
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


def count(findings: Iterable[Finding]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for finding in findings:
        counts[finding.path] = counts.get(finding.path, 0) + 1
    return counts


# --- baseline -----------------------------------------------------------------


def read_baseline(path: Path) -> tuple[dict[str, int], list[str]]:
    counts: dict[str, int] = {}
    errors: list[str] = []
    if not path.is_file():
        return counts, [f"{BASELINE}: missing; add an empty file to Git, then run make publication-baseline"]
    for number, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) != 2 or not parts[1].isdigit() or int(parts[1]) < 1:
            errors.append(f"{path.name}:{number}: expected 'path<TAB>count' with a count above 0, got {line!r}")
            continue
        counts[parts[0]] = int(parts[1])
    return counts, errors


BASELINE_HEADER = f"""\
# Lab-value findings per public-side file, counts only ({HELP}).
# The check fails when a number differs. Lower a number in the change that cleans the
# file (make publication-baseline). A higher number is an exception the operator accepts.
"""


def write_baseline(path: Path, counts: dict[str, int]) -> None:
    lines = [f"{name}\t{n}" for name, n in sorted(counts.items()) if n]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(BASELINE_HEADER + "".join(f"{line}\n" for line in lines))


def compare(current: dict[str, int], baseline: dict[str, int]) -> tuple[list[str], list[str]]:
    """(rises, falls): files above their baseline, and files below it."""
    rises, falls = [], []
    for name in sorted(set(current) | set(baseline)):
        now, before = current.get(name, 0), baseline.get(name, 0)
        if now > before:
            rises.append(f"{name}: {now} lab-value findings, baseline {before}")
        elif now < before:
            falls.append(f"{name}: {now} lab-value findings, baseline {before}")
    return rises, falls


# --- commands -----------------------------------------------------------------


def public_files(root: Path) -> list[str]:
    sides, _ = read_sides(root / SIDES)
    return [name for name, side in sides.items() if side in PUBLIC_SIDES and (root / name).exists()]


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
            errors.append(f"{TEST_DATA / relative}: a {kind} that {relative} in the configuration also has")
    return errors


def cmd_check(root: Path, config: Path) -> int:
    errors = side_errors(root)
    if errors:
        report("Publication check: sides", errors)
        return 1
    errors = test_data_errors(root, config)
    if errors:
        report("Publication check: the test data shares values with the real configuration", errors + [
            "Write the test data's values by hand (tests/config). A generic value both may hold goes into"
            " SHARED_ACCEPTED in scripts/publication_check.py, with its reason.",
        ])
        return 1
    values = build_values(config)
    current = count(scan(root, public_files(root), values))
    baseline, errors = read_baseline(root / BASELINE)
    if errors:
        report("Publication check: baseline", errors)
        return 1
    rises, falls = compare(current, baseline)
    if rises:
        report("Publication check: new lab values in public-side files", rises + [
            "See them with: make publication-list PUBLICATION_ARGS='<path>'. Replace them with"
            " invented values or move them to a private file. In doubt, private.",
        ])
    if falls:
        report("Publication check: the baseline is out of date", falls + [
            "Good: lower it in this change with make publication-baseline.",
        ])
    if rises or falls:
        return 1
    errors = core_link_errors(root)
    if errors:
        report("Publication check: core files link to files the public core won't have", errors + [
            "Name a configuration file as a path without a link, or link the data specification's layout"
            " list; drop a link to a private record and keep the reason in a few words.",
        ])
        return 1
    errors = core_reference_errors(root)
    if errors:
        report("Publication check: core files name files the public core won't have", errors + [
            "Say what to do or name a setting, and keep a comment's reason in a few words without the"
            " private file; a configuration's own paths (metadata/config, hosts, ...) stay allowed.",
        ])
        return 1
    sides, _ = read_sides(root / SIDES)
    per_side = {side: sum(1 for s in sides.values() if s == side) for side in ALL_SIDES}
    print(
        "Publication check passed: "
        + ", ".join(f"{n} {side}" for side, n in per_side.items())
        + f"; {sum(current.values())} known lab-value findings in {len(current)} public-side files."
    )
    return 0


def cmd_list(root: Path, config: Path, paths: list[str]) -> int:
    values = build_values(config)
    names = paths or public_files(root)
    for finding in sorted(scan(root, names, values), key=lambda f: (f.path, f.line, f.kind)):
        print(finding)
    print("values: " + ", ".join(f"{n} {kind}" for kind, n in sorted(values.counts().items())), file=sys.stderr)
    return 0


def cmd_baseline(root: Path, config: Path) -> int:
    errors = side_errors(root)
    if errors:
        report("Publication check: sides", errors)
        return 1
    current = count(scan(root, public_files(root), build_values(config)))
    baseline, _ = read_baseline(root / BASELINE)
    if baseline:
        rises, _ = compare(current, baseline)
        if rises:
            report("Not written: a number would rise", rises + [
                "Remove the new findings. An exception the operator accepts is a hand edit of "
                f"{BASELINE}, seen in the pull request.",
            ])
            return 1
    write_baseline(root / BASELINE, current)
    print(f"Wrote {BASELINE}: {sum(current.values())} findings in {len(current)} files.")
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
# Findings of publication_check.py history and github that were reviewed and accepted:
# place, kind, and the first 16 hex digits of the SHA-256 of the value in lower case.
# Written with --accept; each line is seen in the pull request that adds it.
"""


def cmd_places(root: Path, config: Path, texts: Iterable[tuple[str, int, str]], accept: bool) -> int:
    values = build_values(config)
    findings = [f for place, number, text in texts for f in scan_text(place, number, text, values)]
    accepted = read_accepted(root / ACCEPTED)
    new = [f for f in findings if accepted_key(f) not in accepted]
    if accept:
        keys = sorted(accepted | {accepted_key(f) for f in new})
        (root / ACCEPTED).write_text(ACCEPTED_HEADER + "".join(f"{key}\n" for key in keys))
        print(f"Accepted {len(new)} findings in {ACCEPTED}.")
        return 0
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
    parser.add_argument("command", choices=("check", "list", "baseline", "history", "github"))
    parser.add_argument("paths", nargs="*", help="list only: files to scan, whatever their side")
    parser.add_argument("--root", type=Path, default=ROOT, help="the checkout (default: this one)")
    parser.add_argument("--config-dir", type=Path, help="the private configuration (default: --root)")
    parser.add_argument("--repo", help="history: the checkout to read (default: --root); github: OWNER/NAME")
    parser.add_argument("--range", action="append", default=[], metavar="REV",
                        help="history: revisions for git log (default: --all)")
    parser.add_argument("--accept", action="store_true", help="history, github: accept every finding")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    config = (args.config_dir or root).resolve()
    try:
        if args.command == "history":
            repo = Path(args.repo).resolve() if args.repo else root
            return cmd_places(root, config, commit_data(repo, args.range), args.accept)
        if args.command == "github":
            if not args.repo or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo):
                raise CheckError("github needs --repo OWNER/NAME")
            return cmd_places(root, config, github_items(args.repo), args.accept)
        if args.command == "check":
            return cmd_check(root, config)
        if args.command == "list":
            return cmd_list(root, config, args.paths)
        return cmd_baseline(root, config)
    except CheckError as exc:
        print(f"Publication check: {exc}", file=sys.stderr)
        return 1


# Links from the core's Markdown (core#9). A relative link in a file of side core
# must lead to a file the public core will have: side core. The root README.md is
# the one exception: the core gets its own. A core alone has no sides list (it is
# private); there every tracked file is core, so dead links are still found.
MARKDOWN_LINK = re.compile(r"\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
LINK_EXCEPTIONS = frozenset({"README.md"})


def core_link_errors(root: Path, sides: dict[str, str] | None = None) -> list[str]:
    """`file:line: target (side)` for each link from a core Markdown file to a file outside the core."""
    import posixpath

    if sides is None:
        if (root / SIDES).is_file():
            sides, _ = read_sides(root / SIDES)
        else:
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
        if (root / SIDES).is_file():
            sides, _ = read_sides(root / SIDES)
        else:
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
