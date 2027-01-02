"""Compare a Synology NAS's NFS service and its version of DSM with hosts/storage/nfs-server.yaml (nfs_service, dsm.version)."""

import json
import re

# What nfs_service may say, and DSM's own word for it in the answer of SYNO.Core.FileServ.NFS. That names no version below 4;
# the kernel's list does.
SIZES = {"read_packet_bytes": ("read_size", "reading"), "write_packet_bytes": ("write_size", "writing")}
KEYS = ("enabled", "versions", *SIZES)


def _number(value):
    return isinstance(value, int) and not isinstance(value, bool)


def nfs_service_errors(wanted):
    """What is wrong with the description. make config-check asks the same (scripts/storage_config.py)."""
    if wanted is None:
        return []
    if not isinstance(wanted, dict) or set(wanted) - set(KEYS):
        return [f"nfs_service has nothing but {', '.join(KEYS)}"]
    errors, versions = [], wanted.get("versions", [3])
    if not isinstance(wanted.get("enabled", True), bool):
        errors.append("nfs_service: enabled is true or false")
    if not isinstance(versions, list) or not versions or any(not _number(version) or version not in (2, 3, 4) for version in versions) or len(set(versions)) < len(versions):
        errors.append("nfs_service: versions is a list of 2, 3, or 4, each once")
    errors += [f"nfs_service: {key} is a multiple of 1024, up to 1048576" for key in SIZES
               if key in wanted and not (_number(wanted[key]) and 0 < wanted[key] <= 1048576 and wanted[key] % 1024 == 0)]
    return errors


def nfs_service_unsaid(wanted):
    """What the description doesn't say, so it isn't compared."""
    return [key for key in KEYS if wanted and key not in wanted]


def nfs_service_differences(text, wanted):
    """One sentence for each difference. `text` is DSM's answer, and after it the kernel's list, such as "+3 +4 -4.1"."""
    try:
        answer, end = json.JSONDecoder().raw_decode(text, text.index("{"))
        there = answer["data"]
        if answer["success"] is not True or not isinstance(there["enable_nfs"], bool) or not all(_number(there[word]) for word, _ in SIZES.values()):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        return ["DSM gave no answer about the NFS service in a form that is known here, so nothing of it is compared"]
    enabled = there["enable_nfs"]
    if wanted.get("enabled", enabled) != enabled:
        return [f"the NFS service is {'on' if enabled else 'off'}, and in the configuration it is {'off' if enabled else 'on'}"]
    if not enabled:
        return []  # nobody is offered a version or a size
    problems = []
    if "versions" in wanted:
        listed = re.findall(r"(?<!\S)([+-])(\d+)(?!\S)", text[end:])
        offered = [int(version) for sign, version in listed if sign == "+"]
        if not listed:
            problems.append("which versions of NFS are offered can't be read, so they aren't compared")
        problems += [f"NFS version {version} is offered, and not in the configuration" for version in offered if version not in wanted["versions"]]
        problems += [f"NFS version {version} is in the configuration, and not offered" for version in wanted["versions"] if listed and version not in offered]
    return problems + [f"packets for {what} have up to {there[word]} bytes, and in the configuration {wanted[key]}"
                       for key, (word, what) in SIZES.items() if key in wanted and there[word] != wanted[key]]


def dsm_version(text):
    """The version as DSM shows it, such as 7.4.0-12345 Update 3, from its file VERSION; empty when that says none."""
    said = dict(re.findall(r'^(productversion|buildnumber|smallfixnumber)="?([0-9.]+)', text, re.M))
    if not {"productversion", "buildnumber"} <= set(said):
        return ""
    return f"{said['productversion']}-{said['buildnumber']}" + (f" Update {said['smallfixnumber']}" if said.get("smallfixnumber", "0") != "0" else "")


class FilterModule:
    def filters(self):
        return {"nfs_service_errors": nfs_service_errors, "nfs_service_unsaid": nfs_service_unsaid, "nfs_service_differences": nfs_service_differences, "dsm_version": dsm_version}
