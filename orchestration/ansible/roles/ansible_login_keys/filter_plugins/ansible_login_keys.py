"""The extra keys for Ansible's login, as lines of authorized_keys, and what else the file has."""

BEGIN, END = "# BEGIN extra keys (ansible_login_keys)", "# END extra keys (ansible_login_keys)"


def login_keys_lines(keys: list) -> list[str]:
    """One line for each key, accepted from its address only. The name takes the place of the key's own comment."""
    return ['from="{}" {} {} {}'.format(key["address"], *key["public_key"].split()[:2], key["name"]) for key in keys]


def login_keys_others(text: str) -> list[str]:
    """The key lines outside the block that the role writes."""
    others, inside = [], False
    for line in (text or "").splitlines():
        if line.strip() in (BEGIN, END):
            inside = line.strip() == BEGIN
        elif not inside and line.strip() and not line.lstrip().startswith("#"):
            others.append(line)
    return others


def login_keys_twice(keys: list, text: str) -> list[str]:
    """The names of the keys that also stand outside the block, where another address may be accepted."""
    words = {word for line in login_keys_others(text) for word in line.split()}
    return [key["name"] for key in keys if key["public_key"].split()[1] in words]


class FilterModule:
    def filters(self):
        return {"login_keys_lines": login_keys_lines, "login_keys_others": login_keys_others, "login_keys_twice": login_keys_twice}
