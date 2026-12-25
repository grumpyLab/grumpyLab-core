"""The extra keys for Ansible's login, as lines of authorized_keys, and what else the files have.

Everything that could lose the first key, or keep a key that left the list, is decided here before the
role changes anything: blockinfile itself takes the last BEGIN and the last END, whichever comes first.
"""

BLOCK = "extra keys (ansible_login_keys)"
BEGIN, END = f"# BEGIN {BLOCK}", f"# END {BLOCK}"


def login_keys_lines(keys: list) -> list[str]:
    """One line for each key, accepted from its address only. The name takes the place of the key's own comment."""
    return ['from="{}" {} {} {}'.format(key["address"], *key["public_key"].split()[:2], key["name"]) for key in keys]


def _key_lines(lines: list[str]) -> list[str]:
    return [line for line in lines if line.strip() and not line.lstrip().startswith("#")]


def _parts(text: str) -> tuple[list[str], list[str] | None]:
    """The lines outside the block, and those in it (None: there is no block). Only for a file with sound markers."""
    lines = (text or "").split("\n")
    if BEGIN not in lines:
        return lines, None
    begin, end = lines.index(BEGIN), lines.index(END)
    return lines[:begin] + lines[end + 1:], lines[begin + 1:end]


def login_keys_damage(text: str) -> str:
    """What is wrong with the block's markers, or "". Sound is: none at all, or one BEGIN and after it one END."""
    marked = [line for line in (text or "").split("\n") if BLOCK in line]
    if marked and text.endswith(BLOCK):
        return "the file ends with a marker that has no line break, and blockinfile wouldn't know it"
    if not marked or marked == [BEGIN, END]:
        return ""
    if any(line not in (BEGIN, END) for line in marked):
        return "a marker line was changed"
    begins, ends = marked.count(BEGIN), marked.count(END)
    if begins == ends == 1:
        return "END stands before BEGIN"
    return f"there are {begins} BEGIN and {ends} END lines instead of one each"


def login_keys_others(text: str) -> list[str]:
    """The key lines outside the block that the role writes."""
    return _key_lines(_parts(text)[0])


def login_keys_change(keys: list, text: str) -> bool:
    """Whether the block has to change."""
    return _parts(text)[1] != (login_keys_lines(keys) or None)


def login_keys_twice(keys: list, text: str, others: list) -> list[str]:
    """The names of the keys that also stand outside the block, or in another file that sshd reads for the login."""
    lines = login_keys_others(text) + [line for other in others for line in _key_lines((other or "").split("\n"))]
    words = {word for line in lines for word in line.split()}
    return [key["name"] for key in keys if key["public_key"].split()[1] in words]


def login_keys_files(answers: list, login: str, home: str) -> list[str]:
    """The files that sshd reads for the login, from what `sshd -T` says for each address."""
    found = []
    for answer in answers:
        for line in answer.splitlines():
            if line.startswith("authorizedkeysfile "):
                for name in line.split()[1:]:
                    path = name.replace("%h", home).replace("%u", login).replace("%%", "%")
                    path = path if path.startswith("/") else f"{home}/{path}"
                    if name != "none" and path not in found:
                        found.append(path)
    return found


class FilterModule:
    def filters(self):
        return {function.__name__: function for function in (
            login_keys_lines, login_keys_damage, login_keys_others, login_keys_change, login_keys_twice, login_keys_files)}
