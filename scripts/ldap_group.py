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
GROUP = re.compile(r"[a-z][a-z0-9-]{1,31}")
MEMBER = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}")
# docs/access-specification.md#account-uid-and-gid-allocation
MANAGED, CONTAINERS = range(65536, 100000), range(70500, 71000)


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

    def _ask(self, query: str, *attributes: str) -> list[Entry]:
        return self.ldap.search(query, list(attributes), "bind")

    def read(self) -> tuple[int, list[str]] | None:
        """Its number and members, or None when there is no such group."""
        found = self._ask(f"(&(objectClass=posixGroup)(cn={self.name}))", "cn", "gidNumber", "memberUid")
        if not found:
            return None
        if len(found) > 1 or found[0].dn.replace(", ", ",").lower() != self.dn.lower():
            raise LdapError(f"the directory has a group {self.name} in another place, or more than one: {'; '.join(e.dn for e in found)}")
        return int(found[0].attrs["gidnumber"][0]), sorted(found[0].attrs.get("memberuid", []))

    def problems(self, gid: int, members: list[str], new: bool) -> list[str]:
        errors = []
        people = self._ask("(&(objectClass=posixAccount)(|" + "".join(f"(uid={name})" for name in members) + "))", "uid")
        # By the exact spelling: the directory finds a name in any, and the hosts compare it as it is written.
        found = [uid for entry in people for uid in entry.attrs.get("uid", []) if uid in members]
        errors += [f"the directory has {'no' if name not in found else 'more than one'} person with the login {name}" for name in members if found.count(name) != 1]
        if new:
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


def run(args: argparse.Namespace, environ: dict | None = None, runner=None, asking=ask, wait=time.sleep) -> int:
    root, environ = tree(), dict(os.environ if environ is None else environ)
    settings = (yaml.safe_load((root / DIRECTORY).read_text()) or {})["ldap"]
    members = sorted(set(args.member))
    wrong = [m for m in members if not MEMBER.fullmatch(m)]
    if not GROUP.fullmatch(args.name) or wrong:
        raise LdapError(f"no name for a group or a login: {', '.join(wrong) or args.name}")
    if not members:
        raise LdapError("name at least one member: an empty group would let nobody in, and the hosts refuse it")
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
        return 0
    print("\n".join(words))
    if args.command == "plan":
        print(f"\n{ldif}\nOnly a preview; nothing was changed.")
        return 0
    if (asking(f"\nType '{args.name}' to write this to the directory: ") or "").strip() != args.name:
        raise LdapError("not confirmed by a person at a terminal; nothing was changed")
    first.ldap.modify(ldif, "admin")
    for server, uri in zip(servers, settings["uris"]):
        for attempt in range(10):
            if server.read() == (args.gid, members):
                print(f"{uri} has it")
                break
            wait(2)
        else:
            raise LdapError(f"it was written to {settings['uris'][0]}, but {uri} doesn't have it after 20 seconds; look at the replication "
                            "(make ansible-validate-identity)")
    if now and set(now[1]) - set(members):
        print("Somebody left the group. Hosts and nodes that copied the members keep them until their next run: "
              "make proxmox-ldap-realm for each node, at once.")
    return 0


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
