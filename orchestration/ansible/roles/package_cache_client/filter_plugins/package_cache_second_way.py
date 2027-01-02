"""A file of apt's sources with a second way for each source that the cache fetches.

apt takes the cache or the direct way once for a server, and keeps to it for the whole run. So the same source is named
once more with https://, which never goes through the cache. apt then has both lists, and fetches a package from the
second address when the first one fails. The port belongs to it: without one apt takes the two for the same source.
"""

from __future__ import annotations

import re

# The servers that answer over https:// with the same files. Ubuntu's don't.
SECURE = ("deb.debian.org", "security.debian.org", "download.proxmox.com")
MARK = "# package_cache_client: the https:// address is the second way, and Ansible's"


def _second(address: str, places: list) -> str:
    """The https:// form of a source that the cache fetches, or nothing."""
    place = address.removeprefix("http://")
    known = place != address and place.split("/")[0] in SECURE and any(f"{place}/".startswith(f"{known}/") for known in places)
    server, _, folder = place.partition("/")
    return f"https://{server}:443/{folder}" if known else ""


def _without(text: str) -> str:
    """Without what this role added. Another https:// address in the same field is somebody's choice, and stays."""
    def theirs(found: re.Match) -> str:
        addresses = found[2].split()
        ours = {re.sub("^http://([^/]+)", r"https://\1:443", address) for address in addresses if address.startswith("http://")}
        return found[1] + " ".join(address for address in addresses if address not in ours)
    text = re.sub(rf"(?m)^{re.escape(MARK)}\n(URIs:\s*)(.*)$", theirs, text)
    return re.sub(rf"(?m)^.*{re.escape(MARK)}\n", "", text)


def package_cache_second_way(text: str, places: list, use: bool) -> str:
    """`text` is a whole file, of either form: *.sources with fields, or *.list with one source in a line."""
    text = _without(text)
    if not use:
        return text
    lines = []
    for line in text.splitlines(keepends=True):
        field = re.fullmatch(r"(URIs:\s*)(\S.*?)\s*", line)
        single = re.fullmatch(r"(deb(?:-src)?\s+(?:\[[^]]*\]\s+)?)(http://\S+)(\s+[^#]*?)\s*(?:#.*)?", line.rstrip())
        if field:
            addresses = field[2].split()
            more = [second for second in (_second(address, places) for address in addresses) if second and second not in addresses]
            line = f"{MARK}\n{field[1]}{' '.join(addresses + more)}\n" if more else line
        elif single and (second := _second(single[2], places)) and f" {second} " not in text:
            line = f"{line.rstrip()}\n{single[1]}{second}{single[3]} {MARK}\n"
        lines.append(line)
    return "".join(lines)


class FilterModule:
    def filters(self):
        return {"package_cache_second_way": package_cache_second_way}
