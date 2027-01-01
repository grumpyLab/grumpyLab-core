"""Keep LDAP placeholder uidNumber/gidNumber in step with managed accounts.

Managed accounts (agent-access.yaml, and local_users_managed_users in
legacy-baseline.yaml, which is empty today) mirror an LDAP placeholder entry, and their IDs must
match it (docs/specifications/access-specification.md#account-uid-and-gid-allocation).

The LDAP clients run on the agent jump host (agent-access.yaml), reached with
scripts/agent-ssh as agent-ro, because agents reach private services only through the
jump host. That stays so, although the toolbox has the LDAP clients too. Bind passwords go to ldapsearch and
ldapmodify on stdin (`-y /dev/stdin`), never in a command line, and are never
printed. StartTLS is required (`-ZZ`) unless the URI is ldaps://. The server's
certificate must be valid for the name in LDAP_URI and come from one of the jump host's
CAs, or no password is sent; only --no-verify-tls skips that (operator decision).
"""

from __future__ import annotations

from dataclasses import dataclass
import os
import re
from pathlib import Path
import shlex
import subprocess
from typing import Callable

import yaml

from checkout_paths import Tree, tree

ROOT = Path(__file__).resolve().parents[1]
SOURCES = (
    ("metadata/config/shared/defaults/agent-access.yaml", "agent_access_accounts", "user", "uid", "gid"),
    ("metadata/config/shared/defaults/legacy-baseline.yaml", "local_users_managed_users", "name", "uid", "group_id"),
)
NAME = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
IDENTITIES = {"reader": "LDAP_READER", "bind": "LDAP_BIND", "admin": "LDAP_ADMIN"}
# The system's CAs on the jump host, as the directory's servers and clients use them
# (roles openldap_server and ldap_client). No CA is pinned: a public CA changes its
# intermediate certificates without notice. An installation with a CA of its own adds
# that to the system's CAs, for the clients too.
CA_FILE = "/etc/ssl/certs/ca-certificates.crt"


class LdapError(Exception):
    code: int | None = None  # what the LDAP tool ended with, when it ran


@dataclass(frozen=True)
class Account:
    name: str
    uid: int
    gid: int


@dataclass
class Entry:
    dn: str
    attrs: dict[str, list[str]]


def managed_accounts(root: Path | Tree | None = None) -> list[Account]:
    """Accounts with an LDAP placeholder, from the configuration's account data."""
    root = tree() if root is None else root
    accounts: dict[str, Account] = {}
    for path, key, name_key, uid_key, gid_key in SOURCES:
        data = yaml.safe_load((root / path).read_text()) or {}
        for item in data.get(key) or []:
            if item.get(uid_key) is None:
                continue
            uid = int(item[uid_key])
            gid = int(item[gid_key]) if item.get(gid_key) is not None else uid
            accounts[item[name_key]] = Account(item[name_key], uid, gid)
    return sorted(accounts.values(), key=lambda a: a.uid)


def parse_ldif(text: str) -> list[Entry]:
    """Parse ldapsearch -LLL output (handles folded lines; no base64 values expected)."""
    entries, current = [], None
    lines: list[str] = []
    for raw in text.splitlines():
        if raw.startswith(" ") and lines:
            lines[-1] += raw[1:]
        else:
            lines.append(raw)
    for line in lines + [""]:
        if not line.strip():
            if current:
                entries.append(current)
            current = None
            continue
        if line.startswith("#"):
            continue
        attr, _, value = line.partition(":")
        if value.startswith(":"):
            raise LdapError(f"base64 value for {attr} is not supported")
        value = value.strip()
        if attr.lower() == "dn":
            current = Entry(value, {})
        elif current is not None:
            current.attrs.setdefault(attr.lower(), []).append(value)
    return entries


def plan_ldif(accounts: list[Account], users: dict[str, Entry], groups: dict[str, Entry]) -> tuple[str, list[str]]:
    """LDIF that sets each placeholder's IDs, and notes about what was not found."""
    blocks, notes = [], []
    for account in accounts:
        user = users.get(account.name)
        if user is None:
            notes.append(f"{account.name}: no posixAccount entry; nothing to change")
        else:
            changes = []
            for attr, want in (("uidNumber", account.uid), ("gidNumber", account.gid)):
                have = user.attrs.get(attr.lower(), [""])[0]
                if have != str(want):
                    changes.append((attr, have, want))
            if changes:
                body = "\n-\n".join(f"replace: {a}\n{a}: {w}" for a, _, w in changes)
                blocks.append(f"# {account.name}: " + ", ".join(f"{a} {h or '-'} -> {w}" for a, h, w in changes)
                              + f"\ndn: {user.dn}\nchangetype: modify\n{body}\n")
            else:
                notes.append(f"{account.name}: user entry already {account.uid}/{account.gid}")
        group = groups.get(account.name)
        if group is None:
            notes.append(f"{account.name}: no posixGroup entry; nothing to change")
            continue
        have = group.attrs.get("gidnumber", [""])[0]
        if have != str(account.gid):
            blocks.append(f"# {account.name} group: gidNumber {have or '-'} -> {account.gid}\n"
                          f"dn: {group.dn}\nchangetype: modify\nreplace: gidNumber\ngidNumber: {account.gid}\n")
        else:
            notes.append(f"{account.name}: group entry already {account.gid}")
    return "\n".join(blocks), notes


def default_jump() -> str:
    """agent-ro on the first agent jump host in the configuration."""
    from agent_access_config import jump_hosts, read_mappings
    from checkout_paths import path

    return "agent-ro@" + jump_hosts(read_mappings(path("metadata/config/private/agent-access.yaml").read_text()))[0]


class Ldap:
    """ldapsearch/ldapmodify on the jump host, credentials from the environment."""

    def __init__(self, environ: dict | None = None, run: Callable | None = None, jump: str | None = None,
                 verify_tls: bool = True):
        self.env = dict(os.environ if environ is None else environ)
        self.run = run or self._run
        self.jump = jump or default_jump()
        self.verify_tls = verify_tls
        for name in ("LDAP_URI", "LDAP_BASE_DN"):
            if not self.env.get(name, "").strip():
                raise LdapError(f"{name} is not set")
        method = self.env.get("LDAP_BIND_METHOD", "simple").strip() or "simple"
        if method != "simple":
            raise LdapError(f"LDAP_BIND_METHOD {method} is not supported (simple only)")

    @staticmethod
    def _run(argv: list[str], stdin: str) -> subprocess.CompletedProcess:
        return subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=120, check=False)

    def _credentials(self, identity: str) -> tuple[str, str]:
        prefix = IDENTITIES[identity]
        dn, password = self.env.get(f"{prefix}_DN", "").strip(), self.env.get(f"{prefix}_PASSWORD", "")
        if not dn or not password:
            raise LdapError(f"{prefix}_DN and {prefix}_PASSWORD must be set")
        if "=" not in dn or "," not in dn:
            raise LdapError(f"{prefix}_DN must be a full DN (for example cn=NAME,{self.env['LDAP_BASE_DN'].strip()}),"
                            " not a short name")
        return dn, password

    def _remote(self, tool: str, identity: str, args: list[str], stdin_extra: str = "") -> str:
        dn, password = self._credentials(identity)
        uri = self.env["LDAP_URI"].strip()
        tls = [] if uri.startswith("ldaps://") else ["-ZZ"]
        # The password is the first stdin line, read through a file descriptor so
        # ldapmodify can still read its LDIF from stdin.
        # Said here, not left to the jump host's ldap.conf, which may ask for less. Without
        # verification the session is still encrypted, but not authenticated: an operator's
        # choice, only while the directory's certificate can't be verified.
        ca = shlex.quote(CA_FILE)
        # Without that file the LDAP tools say only "Connect error".
        check = (f"[ -s {ca} ] && [ -r {ca} ] || {{ echo {ca} is missing, empty or not readable on \"$(uname -n)\", so no certificate can be checked >&2; exit 78; }}; "
                 f"export LDAPTLS_REQCERT=demand LDAPTLS_CACERT={ca}; " if self.verify_tls
                 else "export LDAPTLS_REQCERT=allow; ")
        script = (check + "IFS= read -r pw; exec 3< <(printf %s \"$pw\"); unset pw; exec "
                  + shlex.join([tool, "-x", *tls, "-H", uri, "-D", dn, "-y", "/dev/fd/3", *args]))
        argv = [str(ROOT / "scripts/agent-ssh"), self.jump, "bash -c " + shlex.quote(script)]
        try:
            result = self.run(argv, password.replace("\n", "") + "\n" + stdin_extra)
        except subprocess.TimeoutExpired as exc:
            raise LdapError(f"{tool} as {identity}: no answer from {uri} after {exc.timeout:.0f} seconds") from None
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip().replace(password, "***") if password else ""
            # Over ldaps:// the LDAP tools say this for a refused certificate too.
            hint = (f"\nThe server can't be reached from {self.jump.rsplit('@', 1)[-1]}, or its certificate isn't valid for the "
                    f"name in LDAP_URI with the CAs in {CA_FILE} there" if self.verify_tls and "Can't contact LDAP server" in detail
                    else "")
            error = LdapError(f"{tool} as {identity} failed (rc {result.returncode}): {detail[-400:]}{hint}")
            error.code = result.returncode
            raise error
        return result.stdout

    def search(self, flt: str, attrs: list[str], identity: str = "reader") -> list[Entry]:
        base = self.env["LDAP_BASE_DN"].strip()
        return parse_ldif(self._remote("ldapsearch", identity, ["-LLL", "-o", "ldif-wrap=no", "-b", base, flt, *attrs]))

    def modify(self, ldif: str, identity: str) -> str:
        return self._remote("ldapmodify", identity, [], ldif)


def _by_name(entries: list[Entry], attr: str) -> dict[str, Entry]:
    found: dict[str, Entry] = {}
    for entry in entries:
        for name in entry.attrs.get(attr, []):
            if name in found:
                raise LdapError(f"more than one entry for {attr}={name}: {found[name].dn}; {entry.dn}")
            found[name] = entry
    return found


def lookup(ldap: Ldap, accounts: list[Account]) -> tuple[dict[str, Entry], dict[str, Entry]]:
    """The placeholders' posixAccount and posixGroup entries, by name."""
    for account in accounts:
        if not NAME.fullmatch(account.name):
            raise LdapError(f"unexpected account name {account.name!r}")
    uids = "".join(f"(uid={a.name})" for a in accounts)
    cns = "".join(f"(cn={a.name})" for a in accounts)
    users = _by_name(ldap.search(f"(&(objectClass=posixAccount)(|{uids}))", ["uid", "uidNumber", "gidNumber"]), "uid")
    groups = _by_name(ldap.search(f"(&(objectClass=posixGroup)(|{cns}))", ["cn", "gidNumber"]), "cn")
    return users, groups
