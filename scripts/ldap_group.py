#!/usr/bin/env python3
"""One group in the directory, with exactly the members that you name.

  make ldap-group LDAP_GROUP_ARGS='plan lab-admins --gid 70010 --member NAME --member NAME'   (changes nothing)
  make ldap-group LDAP_GROUP_ARGS='set  lab-admins --gid 70010 --member NAME --member NAME'   (the operator, Tier 3)

"set" makes the posixGroup when there is none, and otherwise adds and takes out members until the list is the one given.
It shows the change first, asks at the terminal, writes to the first server of ldap/directory.yaml, and then looks
whether every server has it. It never changes an account, another group, or the number of a group that is there.

It reads with the lookup account (LDAP_BIND_*), which sees no password hash, and asks for the named people only. It
writes with the directory's admin (LDAP_ADMIN_*). Both passwords go the way that scripts/ldap_ids.py describes.
"""

from __future__ import annotations

import argparse
import difflib
import os
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    import yaml

    from checkout_paths import tree
    from ldap_ids import Entry, Ldap, LdapError, managed_accounts
    from typed_confirmation import ask
except ModuleNotFoundError as exc:  # host Python without the toolbox's packages
    print(f"ldap-group: {exc}; run it in the toolbox: scripts/toolbox make ldap-group", file=sys.stderr)
    sys.exit(2)

DIRECTORY = "metadata/config/private/ldap/directory.yaml"
AGENT_HOSTS = "metadata/config/private/agent-hosts.yaml"
HOSTS = "metadata/config/shared/defaults/hosts.yaml"
GROUP = re.compile(r"[a-z][a-z0-9-]{1,31}")
MEMBER = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}")
# docs/specifications/access-specification.md#account-uid-and-gid-allocation
MANAGED, CONTAINERS = range(65536, 100000), range(70500, 71000)
# Groups that hosts have of their own. One of the directory with such a name would mix with them.
SYSTEM = re.compile(r"systemd-.*|" + "|".join("""
    root daemon bin sys adm tty disk lp mail news uucp man proxy kmem dialout fax voice cdrom floppy tape sudo wheel audio dip
    www-data backup operator list irc src shadow utmp video sasl plugdev staff games users nogroup nobody input kvm render sgx
    crontab netdev ssh sshd ssh-keys docker podman libvirt lxd ceph admin admins administrators http postfix messagebus polkitd
    """.split()))


# With these the directory has changed nothing: a wrong password, no right to write, and a jump host that can't check the
# server's certificate, so that nothing was sent (scripts/ldap_ids.py).
WRONG_PASSWORD, NO_RIGHT, NOTHING_SENT = 49, 50, 78


def ansible_login(root) -> str | None:
    """The login that Ansible has on the hosts. It can be a person's too, so it is named and not refused."""
    hosts = root / HOSTS
    return ((yaml.safe_load(hosts.read_text()) or {}).get("host_defaults") or {}).get("ansible_user") if hosts.exists() else None


def accounts_of_ours(root) -> set[str]:
    """Accounts of the configuration that no person logs in with."""
    hosts = root / AGENT_HOSTS
    agent = (yaml.safe_load(hosts.read_text()) or {}).get("agent_host_user", "agent") if hosts.exists() else None
    return {account.name for account in managed_accounts(root)} | ({agent} if agent else set())


def number_errors(gid: int, root=None) -> list[str]:
    """Why a new group can't have this number, as far as the configuration knows. The directory is asked as well."""
    root = tree() if root is None else root
    if gid not in MANAGED:
        return [f"{gid} isn't in the managed block, {MANAGED.start} to {MANAGED.stop - 1}"]
    if gid in CONTAINERS:
        return [f"{gid} is in the containers' range, {CONTAINERS.start} to {CONTAINERS.stop - 1}"]
    taken = {number for account in managed_accounts(root) for number in (account.uid, account.gid)}
    hosts = root / AGENT_HOSTS
    if hosts.exists():
        taken.add((yaml.safe_load(hosts.read_text()) or {}).get("agent_host_uid"))
    return [f"{gid} belongs to an account of the configuration"] if gid in taken else []


class Group:
    """The group as one server has it."""

    def __init__(self, ldap: Ldap, base: str, name: str):
        self.ldap, self.name, self.dn = ldap, name, f"cn={name},ou=Groups,{base}"
        self.uri = ldap.env["LDAP_URI"]

    def _ask(self, query: str, *attributes: str) -> list[Entry]:
        try:
            return self.ldap.search(query, list(attributes), "bind")
        except LdapError as exc:
            raise LdapError(f"{self.uri}: {exc}") from None

    def try_admin(self) -> None:
        """Whether the directory lets its admin in, before a person is asked anything. It reads, and changes nothing."""
        try:
            self.ldap.search(f"(cn={self.name})", ["1.1"], "admin")
        except LdapError as exc:
            if exc.code == WRONG_PASSWORD:
                raise LdapError(f"{self.uri} refuses the login of its admin: LDAP_ADMIN_DN or LDAP_ADMIN_PASSWORD is wrong") from None
            raise LdapError(f"{self.uri}: {exc}") from None

    def _here(self, entry: Entry) -> bool:
        return entry.dn.replace(", ", ",").lower() == self.dn.lower()

    def read(self) -> tuple[int, list[str]] | None:
        """Its number and members, or None when there is no such group."""
        found = self._ask(f"(&(objectClass=posixGroup)(cn={self.name}))", "cn", "gidNumber", "memberUid")
        if not found:
            return None
        if len(found) > 1 or not self._here(found[0]):
            raise LdapError(f"the directory has a group {self.name} in another place, or more than one: {'; '.join(e.dn for e in found)}")
        # The directory finds a name in any spelling, and the hosts compare it as it is written.
        if self.name not in found[0].attrs.get("cn", []):
            raise LdapError(f"the directory spells this group {', '.join(found[0].attrs.get('cn', []))}, and hosts that look for {self.name} don't find it. "
                            "Rename it in the directory, or take another name")
        return int(found[0].attrs["gidnumber"][0]), sorted(found[0].attrs.get("memberuid", []))

    def similar(self) -> list[str]:
        """Groups whose name is close to this one, which may be misspelt. Only a hint, so what can't be read is no reason to stop."""
        try:
            names = {name for entry in self._ask("(objectClass=posixGroup)", "cn") for name in entry.attrs.get("cn", [])}
        except LdapError:
            return []
        return difflib.get_close_matches(self.name, sorted(names), cutoff=0.8)

    def problems(self, gid: int, members: list[str], new: bool) -> list[str]:
        errors = []
        people = self._ask("(&(objectClass=posixAccount)(|" + "".join(f"(uid={name})" for name in members) + "))", "uid")
        # By the exact spelling: the directory finds a name in any, and the hosts compare it as it is written.
        found = [uid for entry in people for uid in entry.attrs.get("uid", []) if uid in members]
        errors += [f"the directory has {'no' if name not in found else 'more than one'} person with the login {name}" for name in members if found.count(name) != 1]
        # Files that belong to a person's own group would be open to its members.
        if self._ask(f"(&(objectClass=posixAccount)(uid={self.name}))", "uid"):
            errors.append(f"{self.name} is a person's login in the directory, so a group of that name is theirs; take another one")
        if new:
            close = self.similar()
            if close:
                print(f"Note: {self.name} would be a new group. Groups with a similar name are there: {', '.join(close)}.")
            for entry in self._ask(f"(|(cn={self.name})(ou={self.name})(uid={self.name}))", "objectClass"):
                kind = ", ".join(entry.attrs.get("objectclass", []))
                if self._here(entry):
                    errors.append(f"{entry.dn} is there already as another kind of entry ({kind}); take another name")
                else:
                    print(f"Note: the name {self.name} also belongs to {entry.dn} ({kind}).")
            if not self._ask("(&(objectClass=organizationalUnit)(ou=Groups))", "ou"):
                errors.append("the directory has no ou=Groups")
            if self._ask(f"(|(gidNumber={gid})(uidNumber={gid}))", "objectClass"):
                errors.append(f"the number {gid} is in use in the directory; take another one")
        return errors


def change(dn: str, name: str, gid: int, members: list[str], now: tuple[int, list[str]] | None) -> tuple[str, list[str]]:
    """The LDIF, empty when nothing changes, and what it does in words."""
    if now is None:
        lines = [f"dn: {dn}", "changetype: add", "objectClass: posixGroup", f"cn: {name}", f"gidNumber: {gid}", *(f"memberUid: {m}" for m in members)]
        return "\n".join(lines) + "\n", [f"new group {name}, number {gid}", *(f"  + {m}" for m in members)]
    come, go = [m for m in members if m not in now[1]], [m for m in now[1] if m not in members]
    parts = [f"{word}: memberUid\n" + "\n".join(f"memberUid: {m}" for m in names) for word, names in (("add", come), ("delete", go)) if names]
    if not parts:
        return "", []
    return (f"dn: {dn}\nchangetype: modify\n" + "\n-\n".join(parts) + "\n",
            [f"group {name}, number {gid}", *(f"  + {m}" for m in come), *(f"  - {m}" for m in go)])


def write(servers: list[Group], ldif: str, wanted: tuple[int, list[str]], leavers: bool, wait) -> None:
    """The change on the first server, then a look at every one. Whatever goes wrong here, the change may be there."""
    first, again = servers[0], "Run the same command again: it shows what is there and writes only what is missing"
    failure = None
    try:
        first.ldap.modify(ldif, "admin")
    except (LdapError, OSError, KeyboardInterrupt) as exc:
        if getattr(exc, "code", None) in (WRONG_PASSWORD, NO_RIGHT, NOTHING_SENT):
            raise LdapError(f"{first.uri} refused the change: {exc}\nNothing was changed.") from None
        failure = str(exc) or "stopped"
    if leavers:  # before the look, which can fail; a second run no longer knows that somebody left
        print("Somebody left the group. Hosts and nodes that copied the members keep them until their next run: "
              "make proxmox-ldap-realm for each node, at once.", flush=True)
    if failure:
        raise LdapError(f"{first.uri}: {failure}\nThe change may have been made on {first.uri} all the same. {again}")
    missing = []
    try:
        for server in servers:
            for _ in range(10):
                try:
                    if server.read() == wanted:
                        print(f"{server.uri} has it")
                        break
                except (LdapError, OSError) as exc:
                    missing.append(str(exc) if server.uri in str(exc) else f"{server.uri}: {exc}")
                    break
                wait(2)
            else:
                missing.append(f"{server.uri} doesn't have it after 20 seconds")
    except KeyboardInterrupt:
        missing.append(f"stopped while looking at {server.uri}")
    if missing:
        raise LdapError("\n".join(missing) + f"\nThe change was made on {first.uri}. Look at the servers and their replication "
                        f"(make validate SERVICE=identity). {again}")


def run(args: argparse.Namespace, environ: dict | None = None, runner=None, asking=ask, wait=time.sleep) -> int:
    try:
        servers, ldif, leavers = prepare(args, dict(os.environ if environ is None else environ), runner, asking)
    except LdapError as exc:
        raise LdapError(f"{exc}\nNothing was changed.") from None
    except KeyboardInterrupt:
        raise LdapError("stopped. Nothing was changed.") from None
    if ldif:
        write(servers, ldif, (args.gid, sorted(set(args.member))), leavers, wait)
    return 0


def prepare(args: argparse.Namespace, environ: dict, runner, asking) -> tuple[list[Group], str, bool]:
    """Everything before the write: the servers, the confirmed LDIF (empty when there is nothing to write), and whether somebody leaves."""
    root = tree()
    settings = (yaml.safe_load((root / DIRECTORY).read_text()) or {})["ldap"]
    members = sorted(set(args.member))
    wrong = [m for m in members if not MEMBER.fullmatch(m)]
    if not GROUP.fullmatch(args.name) or wrong:
        raise LdapError(f"no name for a group or a login: {', '.join(wrong) or args.name}")
    if not members:
        raise LdapError("name at least one member: an empty group would let nobody in, and the hosts refuse it")
    ours = accounts_of_ours(root)
    if SYSTEM.fullmatch(args.name) or args.name in ours:
        raise LdapError(f"{args.name} is a name that hosts use for a group or an account of their own; take another one")
    if ours & set(members):
        raise LdapError(f"no person's account, so no member: {', '.join(sorted(ours & set(members)))}")
    if ansible_login(root) in members:
        print(f"Note: {ansible_login(root)} is Ansible's login on the hosts. As a member it gets what the group gives.")
    servers = [Group(Ldap({**environ, "LDAP_URI": uri, "LDAP_BASE_DN": settings["base_dn"]}, run=runner), settings["base_dn"], args.name)
               for uri in settings["uris"]]
    states = [server.read() for server in servers]
    if any(state != states[0] for state in states):
        raise LdapError("the servers don't have the same group now. Wait until their replication is done, or repair it, then run this again")
    now, first = states[0], servers[0]
    if now and now[0] != args.gid:
        raise LdapError(f"the group {args.name} is there with the number {now[0]}, not {args.gid}; a number is never changed here")
    problems = (number_errors(args.gid, root) if now is None else []) + first.problems(args.gid, members, now is None)
    if problems:
        raise LdapError("; ".join(problems))
    ldif, words = change(first.dn, args.name, args.gid, members, now)
    if not ldif:
        print(f"{args.name} has the number {args.gid} and exactly these members: {', '.join(members)}. Nothing to change.")
        return servers, "", False
    print("\n".join(words))
    if args.command == "plan":
        print(f"\n{ldif}\nOnly a preview; nothing was changed.")
        return servers, "", False
    first.try_admin()
    if (asking(f"\nType '{args.name}' to write this to the directory: ") or "").strip() != args.name:
        raise LdapError("not confirmed by a person at a terminal")
    return servers, ldif, bool(now and set(now[1]) - set(members))


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="ldap-group", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["plan", "set"])
    parser.add_argument("name")
    parser.add_argument("--gid", type=int, required=True, help="the group's number; for a group that is there, the one it has")
    parser.add_argument("--member", action="append", default=[], help="a person's login; again for each one")
    try:
        return run(parser.parse_args(argv))
    except (LdapError, OSError) as exc:
        print(f"ldap-group: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
