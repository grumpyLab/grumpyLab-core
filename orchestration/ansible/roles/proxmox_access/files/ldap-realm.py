"""An LDAP realm on a Proxmox node, and one directory group as its admins.

Run on the node as root: python3 -c "$(cat ldap-realm.py)" plan|apply, with JSON on standard
input, never in an argument:

  realm     {"name": ..., "server1": ..., "server2": ..., "base_dn": ..., "bind_dn": ..., "ca": ...}
  password  of bind_dn
  group     the Proxmox group that gets `role` on /
  role      its role, the only one it has there: another role of the group on / is taken away
  members   the user names of the directory group (ldap-group.pl)

Prints {"changes": [...], "notes": [...]} and, with apply, makes the changes. Never the password.

Only members exist in the realm, as NAME@REALM in the group. Who leaves the directory group is
taken out of the Proxmox group and switched off, which also ends their sessions and API tokens.
Nothing else is touched: no user of another realm (root@pam above all), no other group, and no
other right. The realm never becomes the default one.

Exit 0: done, or the plan. 2: bad input, or Proxmox refuses something.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys

PASSWORDS = Path("/etc/pve/priv/realm")
NAME = re.compile(r"[a-z][a-z0-9-]{1,31}")
USER = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,59}")
ROLE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]*")
COMMENT = "from the directory group, by grumpyLab (proxmox-access.yaml)"


class RealmError(ValueError):
    pass


def pve(argv: list[str]) -> str:
    done = subprocess.run(argv, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise RealmError(f"{' '.join(argv[:4])}: {(done.stderr or done.stdout).strip()[:300]}")
    return done.stdout


def get(path: str, *options: str) -> list | dict:
    return json.loads(pve(["pvesh", "get", path, *options, "--output-format", "json"]))


def wanted_realm(data: dict) -> dict[str, str]:
    realm = data["realm"]
    values = {"server1": realm["server1"], "server2": realm.get("server2") or "", "port": "636", "mode": "ldaps",
              "verify": "1", "capath": realm["ca"], "base_dn": realm["base_dn"], "bind_dn": realm["bind_dn"],
              "user_attr": "uid", "comment": "Directory logins, by grumpyLab (proxmox-access.yaml)"}
    return {key: str(value) for key, value in values.items() if value != ""}


def check_input(data: dict) -> None:
    name = data["realm"]["name"]
    if not NAME.fullmatch(name) or name in ("pam", "pve"):
        raise RealmError(f"{name!r} can't be the realm's name")
    if not NAME.fullmatch(data["group"]):
        raise RealmError(f"{data['group']!r} can't be the group's name")
    if not ROLE.fullmatch(data["role"]):
        raise RealmError(f"{data['role']!r} is no role")
    if not data["password"]:
        raise RealmError("the password is empty")
    if not data["members"]:
        # Rather than locking everybody out: a group that lost all its members is more likely a mistake.
        raise RealmError("the directory group has no members, so nobody would be an admin; nothing was changed")
    for member in data["members"]:
        if not USER.fullmatch(member):
            raise RealmError(f"the directory group has a member that can't be a Proxmox user: {member!r}")


def groups_of(user: dict) -> list[str]:
    return [group for group in (user.get("groups") or "").split(",") if group]


def plan(data: dict, domains: list, realm: dict, groups: list, users: list, acls: list, password: str | None
         ) -> tuple[list[tuple[str, list[str] | None]], list[str]]:
    """The changes in order, each as its words and its command (None: the password file), and notes."""
    check_input(data)
    name, group, role, want = data["realm"]["name"], data["group"], data["role"], wanted_realm(data)
    changes: list[tuple[str, list[str] | None]] = []
    notes: list[str] = []
    options = [part for key, value in want.items() for part in (f"--{key}", value)]
    kind = next((domain["type"] for domain in domains if domain["realm"] == name), None)
    if kind not in (None, "ldap"):
        raise RealmError(f"the realm {name} exists and is of the type {kind}")

    store = (f"password of the realm {name}", None)
    if kind is None:
        changes.append((f"realm add {name}: {want['server1']} {want.get('server2', '')}".rstrip(),
                        ["pveum", "realm", "add", name, "--type", "ldap", *options]))
        # After it, also when the file is there already: Proxmox removes it when it adds a realm.
        changes.append(store)
    else:
        if password != data["password"]:
            changes.append(store)
        differ = sorted(key for key, value in want.items() if str(realm.get(key, "")) != value)
        gone = ["server2"] if realm.get("server2") and "server2" not in want else []
        if differ or gone:
            changes.append((f"realm change {name}: {', '.join(differ + gone)}",
                            ["pveum", "realm", "modify", name, *options, *(["--delete", ",".join(gone)] if gone else [])]))
        if realm.get("default"):
            notes.append(f"the realm {name} is the default on the login page; that was set by hand")

    if group not in {entry["groupid"] for entry in groups}:
        changes.append((f"group add {group}", ["pveum", "group", "add", group, "--comment", COMMENT]))
    rights = [acl for acl in acls if acl.get("type") == "group" and acl["ugid"] == group]
    if not any(acl["path"] == "/" and acl["roleid"] == role and str(acl.get("propagate", 1)) == "1" for acl in rights):
        changes.append((f"acl / {role} -> group {group}",
                        ["pveum", "acl", "modify", "/", "--groups", group, "--roles", role, "--propagate", "1"]))
    for acl in rights:
        if acl["path"] == "/" and acl["roleid"] != role:
            # The old role after a change of the setting: with both, a lowered role would lower nothing.
            changes.append((f"acl / {acl['roleid']} taken away from group {group}",
                            ["pveum", "acl", "delete", "/", "--groups", group, "--roles", acl["roleid"]]))
        elif acl["path"] != "/":
            notes.append(f"the group {group} also has {acl['roleid']} on {acl['path']}; that was set by hand and stays")

    have = {user["userid"]: user for user in users}
    for member in sorted(set(data["members"])):
        userid = f"{member}@{name}"
        user = have.get(userid)
        if user is None:
            changes.append((f"user add {userid}", ["pveum", "user", "add", userid, "--groups", group, "--comment", COMMENT]))
        elif group not in groups_of(user):
            changes.append((f"user back in {group}: {userid}",
                            ["pveum", "user", "modify", userid, "--groups", group, "--append", "1", "--enable", "1"]))
        elif not int(user.get("enable", 1)):
            notes.append(f"{userid} is in the directory group, but was switched off by hand; that stays")
    for userid, user in sorted(have.items()):
        if not userid.endswith(f"@{name}"):
            if group in groups_of(user):
                notes.append(f"{userid} is in the group {group}, set by hand; that stays")
        elif userid[:-len(name) - 1] not in data["members"]:
            if group in groups_of(user):
                rest = ",".join(other for other in groups_of(user) if other != group)
                changes.append((f"user out of {group} and switched off: {userid}",
                                ["pveum", "user", "modify", userid, "--groups", rest, "--enable", "0"]))
            elif int(user.get("enable", 1)):
                notes.append(f"{userid} is not in the directory group, but can log in: it was made by hand")
    return changes, notes


def main(argv: list[str], stdin=sys.stdin, passwords: Path = PASSWORDS) -> int:
    try:
        if argv not in (["plan"], ["apply"]):
            raise RealmError("say plan or apply")
        data = json.load(stdin)
        name = data["realm"]["name"]
        domains = get("/access/domains")
        exists = any(domain["realm"] == name for domain in domains)
        file = passwords / f"{name}.pw"
        changes, notes = plan(data, domains, get(f"/access/domains/{name}") if exists else {}, get("/access/groups"),
                              get("/access/users", "--full", "1"), get("/access/acl"), file.read_text() if file.is_file() else None)
        if argv == ["apply"]:
            for _, command in changes:
                if command is None:
                    # /etc/pve is the cluster file system: under priv/ every file is root's alone.
                    passwords.mkdir(exist_ok=True)
                    file.write_text(data["password"])
                else:
                    pve(command)
    except (RealmError, OSError, ValueError, KeyError, TypeError) as exc:
        text = str(exc) if isinstance(exc, (RealmError, OSError)) else f"bad input: {exc.__class__.__name__}"
        print(f"ldap-realm: {text}", file=sys.stderr)
        return 2
    print(json.dumps({"changes": [words for words, _ in changes], "notes": notes}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
