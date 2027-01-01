# `service_addresses` role

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2026-12-23

> See [`README.md`](../../../../README.md) for the documentation hub, [`../README.md`](../README.md) for the role collection overview, and [`../../README.md`](../../README.md) for Ansible guidance.

Extra IPv4 addresses that a VM carries for a service, beside its own address, so that the address can move from one VM to another while the service's name stays the same. Today the DNS converge (`converge-dns-server.yml`) uses it for the `service_addresses` of a VM in the configuration's `hosts/infra/infra-vms.yaml`. `ns1`, `ns2`, … are given those addresses ([technical specification](../../../../docs/specifications/technical-specification.md#private-dns-servers)).

What it does:

- adds each address to the interface of the VM's own address now, with the same prefix length;
- writes `/etc/netplan/60-grumpylab-service-addresses.yaml`, which netplan merges into cloud-init's own file, so the addresses come back after a restart;
- removes an address that was taken out of the list, and the file when the list is empty;
- **refuses an address that another host still answers on** (`arping -D`), so it never takes an address that is still in use, for example by the old server before a cut-over.

It needs netplan (Debian and Ubuntu cloud images) and refuses a host without it. A service that listens on every address, like named (`listen-on { any; }`), answers on a new address without a restart.

| Variable | Default | Meaning |
|---|---|---|
| `service_addresses_list` | `[]` | The addresses, without a prefix length |
| `service_addresses_interface` | the default route's interface | Where they go |
| `service_addresses_prefix` | that interface's prefix length | Their prefix length |

In the sandbox: `-e dns_server_service_address_list=<free NAT address>` on a DNS converge. Take it outside the NAT's DHCP range, so that no new guest is given it.

Each address it adds is announced with a gratuitous ARP (`arping -U`), so neighbours that cached the old server's MAC address update their entry at once. A client that ignores it keeps sending to the old MAC until its ARP entry expires, usually within minutes.

Rehearsed on a pair of sandbox guests: both converge, transfer, and validate, and an address moves from a third guest once that one has given it up. Not tested: a restart of the VM.
