"""Out-of-band reads from Proxmox VMs through the QEMU guest agent.

SSH host keys are read here instead of trusted on first use: the hypervisor
API (pinned TLS) asks the guest agent for the public key file, so the key does
not come over the network path being verified. Used by scripts/pve-host-key,
the template builder, and the sandbox tools.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
from dataclasses import dataclass
from pathlib import Path

# Key type -> (public key file, accepted algorithm prefix in that file).
HOST_KEY_TYPES = {
    "ed25519": ("/etc/ssh/ssh_host_ed25519_key.pub", "ssh-ed25519"),
    "ecdsa": ("/etc/ssh/ssh_host_ecdsa_key.pub", "ecdsa-sha2-"),
    "rsa": ("/etc/ssh/ssh_host_rsa_key.pub", "ssh-rsa"),
}


class GuestError(RuntimeError):
    pass


def read_host_key(api, node: str, vmid: int, key_type: str = "ed25519", errors: list | None = None) -> str | None:
    """A VM's SSH host public key ("<algorithm> <base64>"), or None if unreadable.

    When `errors` is given, the reason a read failed is appended to it.
    """
    path, prefix = HOST_KEY_TYPES[key_type]
    try:
        data = api.get(f"/nodes/{node}/qemu/{vmid}/agent/file-read", {"file": path}) or {}
    except Exception as exc:
        if errors is not None:
            errors.append(str(exc))
        return None
    parts = (data.get("content") or "").split()
    if len(parts) < 2 or not parts[0].startswith(prefix):
        return None
    try:
        base64.b64decode(parts[1], validate=True)
    except ValueError:
        return None
    return f"{parts[0]} {parts[1]}"


def guest_ipv4(api, node: str, vmid: int) -> set[str]:
    """Global IPv4 addresses the guest agent reports (loopback and link-local excluded)."""
    data = api.get(f"/nodes/{node}/qemu/{vmid}/agent/network-get-interfaces") or {}
    addresses = set()
    for interface in data.get("result") or []:
        for entry in interface.get("ip-addresses") or []:
            if entry.get("ip-address-type") != "ipv4":
                continue
            ip = ipaddress.ip_address(entry["ip-address"])
            if not (ip.is_loopback or ip.is_link_local):
                addresses.add(str(ip))
    return addresses


def find_vms(api, node: str, name: str | None = None, vmid: int | None = None) -> list[int]:
    """VMIDs on a node matching a VM name or VMID (templates excluded)."""
    found = []
    for vm in api.get(f"/nodes/{node}/qemu") or []:
        if vm.get("template"):
            continue
        if (vmid is not None and int(vm["vmid"]) == vmid) or (vmid is None and vm.get("name") == name):
            found.append(int(vm["vmid"]))
    return found


def fingerprint(key: str) -> str:
    """OpenSSH-style SHA256 fingerprint of "<algorithm> <base64>"."""
    digest = hashlib.sha256(base64.b64decode(key.split()[1])).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


@dataclass
class KnownHostsPlan:
    add: list[str]
    present: list[str]
    conflicts: list[tuple[str, str]]  # (existing line, new key)


def _entries(lines: list[str]):
    for index, line in enumerate(lines):
        fields = line.split()
        if len(fields) < 3 or line.lstrip().startswith(("#", "@", "|")):
            continue
        yield index, set(fields[0].split(",")), f"{fields[1]} {fields[2]}"


def plan_known_hosts(lines: list[str], names: list[str], keys: list[str]) -> KnownHostsPlan:
    """What pinning `keys` for `names` would change in a known_hosts file."""
    plan = KnownHostsPlan([], [], [])
    wanted = set(names)
    for key in keys:
        algorithm = key.split()[0]
        same = [(lines[index], existing) for index, hosts, existing in _entries(lines)
                if hosts & wanted and existing.split()[0] == algorithm]
        if any(existing == key for _, existing in same):
            plan.present.append(key)
        else:
            plan.conflicts += [(line, key) for line, existing in same]
            plan.add.append(f"{','.join(names)} {key}")
    return plan


def apply_known_hosts(path: Path, names: list[str], keys: list[str], replace: bool = False) -> KnownHostsPlan:
    """Pin keys in a known_hosts file; refuse to change a different pinned key unless `replace`."""
    lines = path.read_text().splitlines() if path.exists() else []
    plan = plan_known_hosts(lines, names, keys)
    if plan.conflicts and not replace:
        detail = "; ".join(f"pinned {fingerprint(' '.join(old.split()[1:3]))} vs guest {fingerprint(new)}"
                           for old, new in plan.conflicts)
        raise GuestError(f"a different host key is already pinned for {', '.join(names)} ({detail}); "
                         "verify the change, then pass --replace")
    if plan.add:
        stale = {old for old, _ in plan.conflicts}
        lines = [line for line in lines if line not in stale] + plan.add
        path.write_text("\n".join(lines) + "\n")
    return plan
