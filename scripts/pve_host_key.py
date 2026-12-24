"""Read a Proxmox VM's SSH host keys out of band and pin them (scripts/pve-host-key).

  pve-host-key HOST [--node NODE] [--vmid VMID] [--type ed25519 ...] [--write [--replace]]

HOST is the name to pin (an FQDN or short name); the VM is found by the first
label of HOST (or --vmid) on the configured hypervisors, using each node's
host-key-reader token from metadata/config/private/proxmox-access.yaml. The
keys come from the guest agent through the TLS-pinned API, never from the
network. The first converge after the pin ends such reads in the VM (role
qemu_guest_agent), until it is rebuilt. IPv4 addresses HOST resolves to are pinned too, but only those the
guest agent reports on the VM.

Without --write the known_hosts lines are printed for review. --write adds them
to metadata/config/private/ssh/known_hosts; a different key already pinned for
the same name is refused unless --replace (verify why it changed first).
--json prints what was read as one JSON object instead, and writes nothing:
scripts/host-key-repin uses it after a rebuild.
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
from typing import Callable

from proxmox_config import PATHS, Config, ConfigError, node_api
from pve_guest import HOST_KEY_TYPES, GuestError, apply_known_hosts, find_vms, fingerprint, guest_ipv4, \
    plan_known_hosts, read_host_key

IDENTITY = "host-key-reader"


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="pve-host-key", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("host")
    parser.add_argument("--node", action="append", help="hypervisor to search (default: all configured)")
    parser.add_argument("--vmid", type=int)
    parser.add_argument("--type", dest="types", action="append", choices=sorted(HOST_KEY_TYPES),
                        help="host key type to pin (default: ed25519)")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--replace", action="store_true")
    parser.add_argument("--json", action="store_true", help="print what was read as JSON; never writes")
    return parser.parse_args(argv)


def resolve_ipv4(host: str) -> set[str]:
    try:
        return {info[4][0] for info in socket.getaddrinfo(host, None, socket.AF_INET)}
    except socket.gaierror:
        return set()


def main(argv: list[str], config: Config | None = None, api_factory: Callable | None = None,
         resolve: Callable[[str], set[str]] = resolve_ipv4, out=print, err=None) -> int:
    err = err or (lambda message: print(message, file=sys.stderr))
    args = parse_args(argv)
    if args.replace and not args.write:
        err("--replace needs --write")
        return 2
    if args.json and args.write:
        err("--json only reads: leave out --write")
        return 2
    try:
        config = config or Config()
        api_factory = api_factory or (lambda node: node_api(config, node, IDENTITY))
        short = args.host.split(".")[0]
        nodes = args.node or config.hypervisor_names()
        matches, skipped = [], []
        for node in nodes:
            try:
                api = api_factory(node)
            except ConfigError as exc:
                skipped.append(f"{node}: {exc}")
                continue
            matches += [(node, api, vmid) for vmid in find_vms(api, node, name=short, vmid=args.vmid)]
        if not matches:
            where = f"VMID {args.vmid}" if args.vmid is not None else f"a VM named {short!r}"
            err(f"no {where} found on {', '.join(nodes)}")
            for reason in skipped:
                err(f"  skipped {reason}")
            return 1
        if len(matches) > 1:
            err("ambiguous: " + ", ".join(f"{node}/{vmid}" for node, _, vmid in matches) + "; pass --node or --vmid")
            return 1
        node, api, vmid = matches[0]

        keys = []
        for key_type in args.types or ["ed25519"]:
            reasons: list[str] = []
            key = read_host_key(api, node, vmid, key_type, reasons)
            if not key and any("has been disabled" in reason for reason in reasons):
                err(f"{node}/{vmid}: file reads through the guest agent are blocked in this VM. The converge does that "
                    "once the VM's key is pinned. A VM rebuilt from its template can be read again; otherwise compare the "
                    "key on the VM's console: ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub")
                return 1
            if not key:
                err(f"{node}/{vmid}: no {key_type} host key readable through the guest agent "
                    "(is qemu-guest-agent running, and does the token have VM.GuestAgent.FileRead?)")
                return 1
            keys.append(key)

        names = [args.host] + ([short] if short != args.host else [])
        resolved = resolve(args.host)
        on_guest = guest_ipv4(api, node, vmid)
        names += sorted(resolved & on_guest)
        for address in sorted(resolved - on_guest):
            err(f"warning: {args.host} resolves to {address}, which the guest does not report; not pinned")

        for key in keys:
            err(f"{node}/{vmid}: {key.split()[0]} {fingerprint(key)}")
        known_hosts = config.tree / PATHS["known_hosts"]
        if args.json:
            lines = known_hosts.read_text().splitlines() if known_hosts.exists() else []
            plan = plan_known_hosts(lines, names, keys)
            out(json.dumps({
                "host": args.host, "node": node, "vmid": vmid, "names": names,
                "keys": [{"key": key, "fingerprint": fingerprint(key)} for key in keys],
                "pinned": [fingerprint(" ".join(old.split()[1:3])) for old, _ in plan.conflicts],
            }, sort_keys=True))
            return 0
        if args.write:
            plan = apply_known_hosts(known_hosts, names, keys, replace=args.replace)
            for line in plan.add:
                out(f"pinned: {line}")
            for key in plan.present:
                out(f"already pinned: {key.split()[0]} {fingerprint(key)}")
        else:
            lines = known_hosts.read_text().splitlines() if known_hosts.exists() else []
            plan = plan_known_hosts(lines, names, keys)
            for line in plan.add:
                out(line)
            for old, new in plan.conflicts:
                err(f"warning: differs from pinned {fingerprint(' '.join(old.split()[1:3]))} ({old.split()[0]})")
            for key in plan.present:
                err(f"already pinned: {key.split()[0]} {fingerprint(key)}")
        return 0
    except (ConfigError, GuestError) as exc:
        err(str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
