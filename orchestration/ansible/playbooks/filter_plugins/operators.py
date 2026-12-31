"""The operators of one host, in local_users' form, from metadata/config/private/operators.yaml.

Used by playbooks/converge-base.yml. An entry applies to a host that its `hosts`
names, directly or by inventory group. scripts/operators_config.py checks the file.
"""

from __future__ import annotations


def operators_for_host(operators: list, host: str, groups: list) -> list[dict]:
    if not isinstance(operators, list):
        # `operators:` with nothing after it would otherwise remove everybody.
        raise ValueError("operators.yaml: `operators` must be a list; write `operators: []` for none")
    names = {host, *groups}
    return [{"name": entry["name"], "uid": entry["uid"], "group": entry["name"], "group_id": entry["gid"],
             "groups": list(entry.get("groups") or []), "shell": entry.get("shell", "/bin/bash"),
             "home": f"/home/{entry['name']}", "public_keys": list(entry.get("public_keys") or []),
             "state": entry.get("state", "present"),
             # There the account, its groups and its home come from the directory, and only the key from here.
             **({"directory": True} if "ldap_clients" in groups else {})}
            for entry in operators if names & set(entry.get("hosts") or [])]


class FilterModule:
    def filters(self):
        return {"operators_for_host": operators_for_host}
