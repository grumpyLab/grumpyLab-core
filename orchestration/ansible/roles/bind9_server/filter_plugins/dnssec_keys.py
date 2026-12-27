"""Which DNSSEC signing keys a primary has, and which its secondary keeps for it.

named names a key K<zone>.+<algorithm>+<number>, and gives it three files: .key, .state and .private. The contents come in as
`slurp` gives them. What goes out is only names of files and zones, and why a file is no good: never anything that is in one.
"""

from __future__ import annotations

import base64
import binascii
import os.path
import re

KEY = re.compile(r"K(?P<zone>.+)\.\+(?P<algorithm>\d{3})\+(?P<number>\d{5})\Z")
ENDS = (".key", ".state", ".private")  # in the order in which they are written: a key with its private half is a whole one
# The numbers of bytes in the halves of a key, by its algorithm. RSA keys vary.
PRIVATE_SIZE = {13: 32, 14: 48, 15: 32, 16: 57}
# BIND 9.18 writes the private half of an ECDSA key as a number, without the zero bytes at its beginning; 9.20 fills them up. So one key
# in 256 lacks a byte there and is whole. More than three are lacking in one of four thousand million, so that is a cut-off file.
MAY_LACK = {13: 3, 14: 3}
PUBLIC_SIZE = {13: 64, 14: 96, 15: 32, 16: 57}
RSA = ("Modulus", "PublicExponent", "PrivateExponent", "Prime1", "Prime2", "Exponent1", "Exponent2", "Coefficient")


def _bytes(text: str) -> bytes:
    try:
        return base64.b64decode("".join(text.split()), validate=True)
    except (binascii.Error, ValueError):
        return b""


def _tag(rdata: bytes) -> int:
    """The number of a key, from its public half (RFC 4034, appendix B)."""
    total = sum(byte << 8 if at % 2 == 0 else byte for at, byte in enumerate(rdata))
    return (total + (total >> 16)) & 0xFFFF


def _private(text: str, algorithm: int, number: int) -> tuple[str, object]:
    fields = {name.strip(): value.strip() for name, _, value in (line.partition(":") for line in text.splitlines())}
    if fields.get("Algorithm", "").split(" ")[0] != str(algorithm):
        return "names no or another algorithm", None
    names = ("PrivateKey",) if algorithm in PRIVATE_SIZE else RSA
    material = tuple(_bytes(fields.get(name, "")) for name in names)
    lacking = PRIVATE_SIZE.get(algorithm, len(material[0])) - len(material[0])
    # named ends each line, so a file without a last line end was cut off, also when only a few bytes are missing.
    if not all(material) or not 0 <= lacking <= MAY_LACK.get(algorithm, 0) or not text.endswith("\n"):
        return "holds no whole private key", None
    return "", tuple(number.lstrip(b"\0") for number in material) if algorithm in MAY_LACK else material


def _public(text: str, algorithm: int, number: int) -> tuple[str, object]:
    for line in text.splitlines():
        words = line.split()
        if line.startswith(";") or "DNSKEY" not in words:
            continue
        flags, protocol, named, *key = words[words.index("DNSKEY") + 1:] + [""] * 3
        key = _bytes("".join(key))
        if (flags.isdigit() and int(flags) < 65536 and (protocol, named) == ("3", str(algorithm)) and key
                and len(key) == PUBLIC_SIZE.get(algorithm, len(key))
                and _tag(int(flags).to_bytes(2, "big") + bytes((3, algorithm)) + key) == number):
            return "", (flags, key)
        return "holds another public key than its name says, or not a whole one", None
    return "holds no public key", None


def _state(text: str, algorithm: int, number: int) -> tuple[str, object]:
    return ("" if re.search(rf"^Algorithm: {algorithm}\s*$", text, re.MULTILINE) else "holds no state of this key"), None


READ = {".key": _public, ".state": _state, ".private": _private}


def _keys(read: list[dict]) -> dict[str, dict[str, dict]]:
    """{zone: {key: {end: {path, fault, material, content}}}}"""
    found: dict[str, dict[str, dict]] = {}
    for one in read:
        name, end = os.path.splitext(os.path.basename(one["item"]))
        match = KEY.match(name)
        if not match or end not in ENDS:
            continue
        content = _bytes(one.get("content", ""))
        fault, material = READ[end](content.decode("utf-8", "replace"), int(match["algorithm"]), int(match["number"]))
        found.setdefault(match["zone"].lower(), {}).setdefault(name, {})[end] = {
            "path": one["item"], "fault": fault if content.strip() else "is empty", "material": material, "content": content}
    return found


def _whole(files: dict) -> bool:
    return ".key" in files and ".private" in files and not any(file["fault"] for file in files.values())


def _faults(name: str, files: dict) -> list[str]:
    return ([f"{name}{end} is missing" for end in (".key", ".private") if end not in files]
            + [f"{name}{end} {files[end]['fault']}" for end in ENDS if end in files and files[end]["fault"]])


def in_order(paths: list[str]) -> list[str]:
    """The files of keys, the private halves last."""
    return sorted((path for path in paths if KEY.match(os.path.splitext(os.path.basename(path))[0])),
                  key=lambda path: (path.endswith(".private"), path))


def zones_with_keys(paths: list[str]) -> list[str]:
    """The zones that have a private half, by the names of the files alone: named writes that one last."""
    split = [os.path.splitext(os.path.basename(path)) for path in paths]
    return sorted({match["zone"].lower() for name, end in split if end == ".private" and (match := KEY.match(name))})


def look(zones: list[str], own: list[dict], kept: list[dict]) -> dict[str, list[str]]:
    """For the zones that a primary serves, from the files of its own keys and of the kept ones:

    broken       its own files that are no good, and why. A key whose private half isn't there yet is none of them while a
                 whole one is kept: bringing the keys back was cut off, and begins again
    other        its own files that hold another key than the kept file of the same name
    new          the zones without a whole key of its own
    strange      the zones whose own keys are none of the kept ones, although there are kept ones
    back         the kept files that belong to the new ones, the private halves last
    kept_broken  the kept files that would belong to the new ones and are no good, and why
    unkept       the zones that are new and get nothing back
    whole        the files of its own whole keys, the private halves last
    uncopied     its own private halves that the copy doesn't have just so
    old          keys in the copy that it doesn't have, although it has others for the zone
    """
    mine, theirs = _keys(own), _keys(kept)
    said = {name: [] for name in ("broken", "other", "new", "strange", "back", "kept_broken", "unkept", "whole", "uncopied", "old")}
    for zone in zones:
        here, there = mine.get(zone.lower(), {}), theirs.get(zone.lower(), {})
        whole, good = ({name for name, files in keys.items() if _whole(files)} for keys in (here, there))
        for name, files in sorted(here.items()):
            if name not in whole and (".private" in files or name not in good):
                said["broken"] += _faults(name, files)
            for end, file in files.items():
                old = there.get(name, {}).get(end)
                if old and None not in (file["material"], old["material"]) and file["material"] != old["material"]:
                    said["other"].append(f"{name}{end}")
        for name in sorted(whole):
            said["whole"] += [file["path"] for file in here[name].values()]
            if here[name][".private"]["content"] != there.get(name, {}).get(".private", {}).get("content"):
                said["uncopied"].append(f"{name}.private")
        if whole:
            said["old"] += sorted(set(there) - set(here))
            if good and not whole & good:
                said["strange"].append(zone)
            continue
        said["new"].append(zone)
        said["back"] += [file["path"] for name in good for file in there[name].values()]
        said["kept_broken"] += [fault for name in sorted(set(there) - good) for fault in _faults(name, there[name])]
        if not good:
            said["unkept"].append(zone)
    said["back"], said["whole"] = in_order(said["back"]), in_order(said["whole"])
    return said


class FilterModule:
    def filters(self):
        return {"dnssec_look": look, "dnssec_in_order": in_order, "dnssec_zones_with_keys": zones_with_keys}
