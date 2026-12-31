"""What metadata/config/private/sshd.yaml says for one host, in the form of the role sshd (playbooks/converge-base.yml).

`sshd` holds sshd's options for `all`, then for `groups`, then for `hosts`; the later one wins, and null leaves the
option to the host. `root_keys` holds root's keys, each with its `hosts`. scripts/sshd_config.py checks the file.
"""

from __future__ import annotations


def sshd_for_host(data: dict, host: str, groups: list) -> dict:
    levels = data.get("sshd") or {}
    settings = dict(levels.get("all") or {})
    for name, values in (levels.get("groups") or {}).items():
        settings.update(values or {} if name in groups else {})
    settings.update((levels.get("hosts") or {}).get(host) or {})
    return {"settings": {option: value for option, value in settings.items() if value is not None},
            "root_keys": [{field: entry[field] for field in ("name", "public_key", "addresses")}
                          for entry in data.get("root_keys") or [] if {host, *groups} & set(entry["hosts"])]}


class FilterModule:
    def filters(self):
        return {"sshd_for_host": sshd_for_host}
