"""Root's public keys for one host, from metadata/config/private/root-keys.yaml, and what root's other key files hold.

Used by converge-base.yml, the role root_keys, converge-agent-host.yml and validate-root-keys.yml.
A converge doesn't run make config-check first, so the list goes through the same check here (scripts/root_keys_config.py).
No message quotes a value from the list.
"""

from __future__ import annotations

import base64
import binascii
from fnmatch import fnmatchcase
import hashlib
import ipaddress
from pathlib import Path
import re
import shlex
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "scripts"))
import root_keys_config  # noqa: E402

FILE = "/etc/ssh/authorized_keys.d/root"
HEAD = "# Managed by Ansible (root_keys), from the configuration's root-keys.yaml. Root's own keys are in its home."
OURS = re.compile(r'from="[0-9.]+(?:,[0-9.]+)*" [a-z][a-z0-9@.-]* [A-Za-z0-9+/]+=* [a-z0-9][a-z0-9-]{0,62}')
KEY = re.compile(r"(?:^|\s)((?:sk-)?(?:ssh|ecdsa)-[a-z0-9@.-]+)\s+([A-Za-z0-9+/]+=*)(?:\s+(.*))?$")
# What cloud-init writes for root: whoever comes with that key is only told to use the other login.
ONLY_TELLS = re.compile(r"""command="echo 'Please login as the user""")


def root_keys_read(text: str) -> list[dict]:
    """The list from the file's text, checked as make config-check does it, apart from the inventory."""
    return root_keys_config.read(text)


def root_keys_for(keys, host: str, groups: list) -> list[dict]:
    if errors := root_keys_config.list_problems(keys):
        # `root_keys:` with nothing after it would otherwise take every key away.
        raise ValueError("; ".join(f"root-keys.yaml {error}" for error in errors))
    names = {host, *groups}
    return [entry for entry in keys if names & set(entry["hosts"])]


def _line(entry: dict) -> str:
    addresses = [str(ipaddress.IPv4Address(address)) for address in entry["addresses"]]
    line = 'from="{}" {} {} {}'.format(",".join(addresses), *entry["public_key"].split()[:2], entry["name"])
    if not addresses or not OURS.fullmatch(line):
        raise ValueError
    return line


def root_keys_refused(entries: list) -> list[str]:
    """What is wrong with the entries for this host, each by its place from 0 and the field."""
    return [f"[{place}]{'.' if field else ''}{field}: {problem}" for place, entry in enumerate(entries) for field, problem in root_keys_config.entry_problems(entry)]


def root_keys_text(entries: list) -> str:
    """The whole file, or nothing when there is no key."""
    return "".join(f"{line}\n" for line in [HEAD, *map(_line, entries)]) if entries else ""


def root_keys_from(entries: list) -> list[str]:
    """Every address that one of the keys is accepted from. It is shown and goes into settings, so nothing else gets through."""
    entries = entries or []
    if refused := root_keys_refused(entries):
        raise ValueError("; ".join(f"root-keys.yaml, the entries for this host, {problem}" for problem in refused))
    return list(dict.fromkeys(str(address) for entry in entries for address in entry["addresses"]))


def root_keys_files(answer: str) -> list[str]:
    """The key files that sshd names for root (sshd -T -C user=root,...), as it writes them."""
    return next((line.split()[1:] for line in answer.splitlines() if line.lower().startswith("authorizedkeysfile ")), [])


def root_keys_paths(files: list, home: str = "/root") -> list[str]:
    """Those files as paths, without the one that the role writes."""
    found = []
    for name in files:
        path = name.replace("%h", home).replace("%u", "root").replace("%%", "%")
        path = path if path.startswith("/") else f"{home}/{path}"
        if name != "none" and path != FILE and path not in found:
            found.append(path)
    return found


def _matches(patterns: str) -> bool:
    """Whether root is in sshd's list of patterns; one with ! that fits keeps it out."""
    fits = [pattern for pattern in patterns.split(",") if fnmatchcase("root", pattern.removeprefix("!"))]
    return bool(fits) and not any(pattern.startswith("!") for pattern in fits)


def _value(answer: str, name: str) -> str:
    """One setting as sshd says it, in small letters; prohibit-password has an older name, which sshd still uses."""
    value = next((line.split(None, 1)[1] for line in answer.lower().splitlines() if line.startswith(name + " ")), "")
    return "prohibit-password" if value == "without-password" else value


SHUT = ("no", "forced-commands-only")
PASSWORDS = {"password", "keyboard-interactive"}
# The block that the role writes for the listed addresses.
OPENING = re.compile(r"^Match User root Address ([0-9.,]+)\n((?:    [^\n]*\n)+)", re.M)


def _ways(answer: str) -> list[list[str]]:
    """The ways in that sshd leaves root here, each as the methods that it takes one after the other."""
    permit = _value(answer, "permitrootlogin") or "prohibit-password"
    if permit == "no":
        return []
    on = {"publickey": _value(answer, "pubkeyauthentication") != "no", "hostbased": _value(answer, "hostbasedauthentication") == "yes", "gssapi-with-mic": _value(answer, "gssapiauthentication") == "yes",
          "password": permit == "yes" and _value(answer, "passwordauthentication") == "yes", "keyboard-interactive": permit == "yes" and _value(answer, "kbdinteractiveauthentication") == "yes"}
    if permit == "forced-commands-only":
        on = {"publickey": on["publickey"]}
    methods = _value(answer, "authenticationmethods")
    # keyboard-interactive:pam is keyboard-interactive in one of its forms.
    asked = [[name] for name in on] if methods in ("", "any") else [[name.split(":")[0] for name in chain.split(",")] for chain in methods.split()]
    return [chain for chain in asked if all(on.get(name) for name in chain)]


def root_keys_password(answer: str) -> bool:
    """Whether a password lets root in here. One that is asked for beside a key doesn't: such a host is stricter than a key alone."""
    return any("publickey" not in chain and PASSWORDS & set(chain) for chain in _ways(answer))


def root_keys_no_key(answer: str) -> str:
    """Why a key alone lets nobody in here, whatever PermitRootLogin says, or nothing."""
    if _value(answer, "pubkeyauthentication") == "no":
        return "PubkeyAuthentication is no"
    methods = _value(answer, "authenticationmethods")
    return "" if methods in ("", "any") or "publickey" in methods.split() else f"AuthenticationMethods is {methods}"


def root_keys_read_files(said: str, ours: str) -> list[str]:
    """The files that sshd reads, as it names them itself (sshd -t -dd), without the role's own."""
    return [path for path in dict.fromkeys(re.findall(r"load_server_config: filename (.+?)\s*$", said, re.M)) if path != ours]


# What a Match block may set for some addresses without a word on how root gets in. Everything else counts.
HARMLESS = {"acceptenv", "allowagentforwarding", "allowstreamlocalforwarding", "allowtcpforwarding", "banner", "clientalivecountmax", "clientaliveinterval", "gatewayports", "ipqos", "loglevel",
            "permitlisten", "permitopen", "permittty", "permittunnel", "permituserrc", "rekeylimit", "setenv", "streamlocalbindmask", "streamlocalbindunlink", "x11displayoffset", "x11forwarding", "x11uselocalhost"}


def _by_address(criteria: str) -> bool:
    """Whether a Match is for root from some places only. One for everybody, or by user names alone, holds from everywhere."""
    try:
        words = shlex.split(criteria.replace("=", " "))
    except ValueError:
        return True
    names = {name.lower(): value for name, value in zip(words[::2], words[1::2])}
    if len(words) % 2 or not words or "[" in names.get("user", ""):
        return [word.lower() for word in words] != ["all"]
    return "user" not in names or _matches(names["user"]) and len(names) > 1


def root_keys_blocks(files: list) -> list[str]:
    """The Match blocks for which root's way in may differ by address, port, host or group: "path, line n (Match ...)".

    `files` is [[path, base64 or nothing], ...] of all that sshd reads. What can't be read for certain counts as such a block.
    """
    if not files:
        return ["sshd doesn't say which files it reads"]
    found = []
    for path, content in files:
        if content is None:
            found.append(f"{path}, which can't be read")
            continue
        block = None
        for number, line in enumerate(base64.b64decode(content).decode(errors="replace").splitlines(), 1):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            said = re.match(r'\s*"?([A-Za-z][A-Za-z0-9]*)"?(?:\s*=\s*|\s+|$)(.*)', line)
            if not said:
                found.append(f"{path}, line {number}, which can't be read for certain")
            elif said[1].lower() == "match":
                criteria = re.sub(r"\s#.*", "", said[2]).strip()
                block = f"{path}, line {number} (Match {criteria})" if _by_address(criteria) else None
            elif block and said[1].lower() not in HARMLESS:
                found.append(block)
                block = None
    return found


def root_keys_left(blocks: list, own: str, permit: str, entries: list) -> str:
    """Why the role doesn't decide on this host, or nothing. Then it leaves how root gets in, and a person has to decide."""
    if not permit and not entries:
        return ""  # a Proxmox node without a listed key, where it says nothing anyway
    if blocks:
        return f"how root gets in depends on where a login comes from, by {'; '.join(blocks)}"
    if permit and root_keys_no_key(own) and any(PASSWORDS & set(chain) for chain in _ways(own)):
        return f"a key alone lets nobody in ({root_keys_no_key(own)}), so without the password root would have no way in"
    return ""


def root_keys_settings(entries: list, own: str, permit: str, file: str = FILE, own_files: bool = True) -> dict:
    """What sshd has to be told: {text, opened, stops}. `own` is its answer without this text, the same from every address.

    Only a listed address gets the listed keys, and only where the host's own setting keeps root out does root's login open
    for it. Everything else that the host says stays: nothing here can loosen it. A password is refused as such, so that a
    stricter PermitRootLogin isn't replaced. opened: what that setting was, if root's login opens. stops: whether a password
    lets root in by the host's own settings, and with this text no more. own_files: whether root's own key files are read
    for the listed addresses too.
    """
    was, text, opened = _value(own, "permitrootlogin"), "", ""
    if entries:
        # Where root doesn't get in at all, no key of its own files works today, so none begins to.
        files = [] if was == "no" or not own_files else [name for name in root_keys_files(own) if name not in ("none", file)]
        opened = was if was in SHUT and not root_keys_no_key(own) else ""
        # Where the password is refused, this says no more than what holds already, unless root's login opens. It is always
        # said, so that the text stays the same when another role sets the same for the whole host later in the run.
        by_key = not root_keys_no_key(own) and (bool(permit) or was in SHUT)
        text = f"Match User root Address {','.join(root_keys_from(entries))}\n    AuthorizedKeysFile {' '.join([*files, file])}\n" + ("    PermitRootLogin prohibit-password\n" if by_key else "")
    if permit:
        text += "Match User root\n" + ("    PermitRootLogin no\n" if permit == "no" else "") + "    PasswordAuthentication no\n    KbdInteractiveAuthentication no\n"
    return {"text": f"# Managed by Ansible (root_keys): root's listed keys, from their addresses alone, and no password for root.\n{text}" if text else "",
            "opened": opened, "stops": bool(permit) and root_keys_password(own)}


def _by_key(entries: list) -> dict:
    return {entry["public_key"].split()[1]: entry for entry in entries}


def _installed(text: str) -> list[tuple[str, str]]:
    """(key material, name) of each line in the role's own keys' file."""
    return [(found[2], found[3] or "no name") for line in text.splitlines() if not line.startswith("#") and (found := KEY.search(line))]


def root_keys_gone(text: str, entries: list) -> list[str]:
    """The installed keys that the list no longer has, as a person finds them."""
    return [f"{name} ({_fingerprint(blob)})" for blob, name in _installed(text) if blob not in _by_key(entries)]


def root_keys_leave(now: dict, entries: list) -> dict:
    """Both files where the role doesn't decide: {keys, sshd}.

    A key stays as long as the list has it, with the addresses and the name that it has there now, and none is added. The
    role's own opening goes from each address that no such key comes from any more; then the host's own word holds there
    again. Everything else in sshd's settings stays as it is.
    """
    listed = _by_key(entries)
    kept = [listed[blob] for blob in dict.fromkeys(blob for blob, _ in _installed(now["keys"])) if blob in listed]
    needed = root_keys_from(kept)

    def fewer(block):
        addresses = [address for address in block[1].split(",") if address in needed]
        return f"Match User root Address {','.join(addresses)}\n{block[2]}" if addresses else ""

    sshd = OPENING.sub(fewer, now["sshd"])
    return {"keys": root_keys_text(kept), "sshd": sshd if "\nMatch " in f"\n{sshd}" or sshd == now["sshd"] else ""}


def root_keys_opening(sshd: str) -> list[str]:
    """The addresses for which the role's own settings say that a key may let root in, whatever the host says there."""
    return [address for block in OPENING.finditer(sshd) if "PermitRootLogin" in block[2] for address in block[1].split(",")]


def root_keys_working(both: dict, own: str, file: str = FILE) -> dict:
    """{key material: the addresses it lets root in from} for the installed keys, by both files and what the host says itself."""
    if root_keys_no_key(own):
        return {}
    shut = _value(own, "permitrootlogin") in SHUT
    blocks = {address: "PermitRootLogin" in block[2] or not shut for block in OPENING.finditer(both["sshd"]) for address in block[1].split(",")}
    # A host whose sshd reads the file for everybody needs no block for it.
    everywhere = not shut and any(name.replace("%u", "root") == file for name in root_keys_files(own))
    found = {}
    for line in both["keys"].splitlines():
        if OURS.fullmatch(line):
            addresses = [address for address in line.split('"')[1].split(",") if blocks.get(address, everywhere)]
            if addresses:
                found[KEY.search(line)[2]] = addresses
    return found


def root_keys_would_lose(now: dict, wanted: dict, entries: list, own: str, file: str = FILE) -> dict:
    """The installed keys whose change would leave no listed key that works, though the list still has one. Then a person has to decide first.

    changed: the names of those whose key is still listed, with other addresses. replaced: of those whose entry has another key now.
    withdrawn: of those whose entry is gone.
    """
    working = root_keys_working(now, own, file)
    if not entries or not working or root_keys_working(wanted, own, file):
        return {"changed": [], "replaced": [], "withdrawn": []}
    listed, names = _by_key(entries), {entry["name"] for entry in entries}
    those = [(blob, name) for blob, name in _installed(now["keys"]) if blob in working]
    return {"changed": [listed[blob]["name"] for blob, _ in those if blob in listed],
            "replaced": [name for blob, name in those if blob not in listed and name in names],
            "withdrawn": [name for blob, name in those if blob not in listed and name not in names]}


def root_keys_remain(wanted: dict, own: str, by_hand: list, file: str = FILE, own_files: bool = True) -> list[str]:
    """The ways in over SSH that root has with both files as they are wanted, as far as sshd's answer for one address shows them.

    by_hand: the keys in its own files (root_keys_others). own_files: whether they count. On an agent host they don't: the rest
    of its converge shuts them out, and every other way but the listed keys.
    """
    working = [address for addresses in root_keys_working(wanted, own, file).values() for address in addresses]
    ways = [f"the listed keys from {', '.join(dict.fromkeys(working))}"] if working else []
    if not own_files or "\n    PermitRootLogin no\n" in wanted["sshd"]:
        return ways
    permit = _value(own, "permitrootlogin")
    if permit != "no" and not root_keys_no_key(own):
        if any(key["command"] == (permit == "forced-commands-only") and "as sshd reads one" not in key["what"] for key in by_hand):
            ways.append("the keys in root's own files, as named above")
        ways += root_keys_other_ways(own)
    if root_keys_password(own) and "PasswordAuthentication no" not in wanted["sshd"]:
        ways.append("the password")
    return ways


def root_keys_other_ways(answer: str) -> list[str]:
    """What lets root in beside the keys in files, as far as sshd's settings show it."""
    return [said for name, said in (("authorizedkeyscommand", "AuthorizedKeysCommand"), ("trustedusercakeys", "TrustedUserCAKeys"), ("hostbasedauthentication", "HostbasedAuthentication"))
            if _value(answer, name) not in ("", "none", "no")]


def root_keys_fault(said: str) -> str:
    """What it means when sshd couldn't be asked, from its error output."""
    said = "; ".join(line.strip() for line in said.splitlines() if line.strip() and not line.startswith("debug"))
    if re.match(r"(unshare|mount):", said):
        return f"sshd couldn't be asked without the base's own settings: that needs a mount of its own, which this host doesn't permit ({said}). A container often doesn't"
    return f"sshd refuses its settings: {said or 'no reason given'}. sshd -t names the fault"


def _login(pattern: str, address: str) -> bool:
    """Whether a pattern of AllowUsers or DenyUsers is for root from this address."""
    user, _, host = pattern.partition("@")
    if not fnmatchcase("root", user):
        return False
    try:
        return not host or ipaddress.ip_address(address) in ipaddress.ip_network(host, strict=False)
    except ValueError:
        return fnmatchcase(address, host)


def root_keys_shut_out(answer: str, address: str, file: str = FILE) -> str:
    """Why sshd keeps root out with a listed key from this address, or nothing."""
    names = {name: [word for line in answer.lower().splitlines() if line.startswith(name + " ") for word in line.split()[1:]] for name in ("allowusers", "denyusers")}
    if why := root_keys_no_key(answer):
        return f"{why}, so a key alone isn't enough"
    if file not in root_keys_files(answer):
        return "it doesn't read the listed keys there"
    if _value(answer, "permitrootlogin") in SHUT:
        return f"PermitRootLogin is {_value(answer, 'permitrootlogin')} there, in a setting that comes before this one"
    if any(_login(pattern, address) for pattern in names["denyusers"]):
        return "DenyUsers names root"
    if names["allowusers"] and not any(_login(pattern, address) for pattern in names["allowusers"]):
        return "AllowUsers doesn't name root"
    return ""


def _fingerprint(blob: str) -> str:
    try:
        digest = hashlib.sha256(base64.b64decode(blob, validate=True)).digest()
    except (binascii.Error, ValueError):
        return "a damaged key"
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


def root_keys_others(texts: list, entries: list) -> list[dict]:
    """The keys in root's other files: {what: how a person finds it, open: a listed key that more addresses may use,
    command: whether it may only run a command}."""
    listed = {entry["public_key"].split()[1]: entry for entry in entries}
    found = []
    for path, text in texts:
        for number, line in enumerate((text or "").split("\n"), 1):
            if not line.strip() or line.lstrip().startswith("#") or ONLY_TELLS.search(line):
                continue
            key = KEY.search(line)
            if not key:
                found.append({"what": f"{path}, line {number}: not a key as sshd reads one", "open": False, "command": True})
                continue
            options, entry = line[:key.start()].strip(), listed.get(key[2])
            source = re.search(r'(?:^|,)from="([^"]*)"', options)
            allowed = set(source[1].split(",")) if source else {"*"}
            comment = re.sub(r"[^\w@.:+ -]", "?", root_keys_config.LONG.sub("?", key[3] or "no comment"))
            found.append({"what": f"{path}, line {number}: {_fingerprint(key[2])} ({comment})",
                          "open": bool(entry) and not allowed <= set(map(str, entry["addresses"])), "command": bool(re.search(r'(?:^|,)command="', options))})
    return found


class FilterModule:
    def filters(self):
        return {function.__name__: function for function in (
            root_keys_read, root_keys_for, root_keys_refused, root_keys_text, root_keys_from, root_keys_files, root_keys_paths, root_keys_password, root_keys_read_files,
            root_keys_blocks, root_keys_left, root_keys_settings, root_keys_gone, root_keys_leave, root_keys_opening, root_keys_would_lose, root_keys_remain, root_keys_other_ways, root_keys_fault, root_keys_shut_out, root_keys_others)}
