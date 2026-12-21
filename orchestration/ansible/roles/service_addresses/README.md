# `service_addresses` role

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-21

> See [`README.md`](../../../../README.md) for the documentation hub, [`../README.md`](../README.md) for the role collection overview, and [`../../README.md`](../../README.md) for Ansible guidance.

Extra IPv4 addresses that a VM carries for a service, beside its own address, so that the address can move from one VM to another while the service's name stays the same. Today the DNS converge (`converge-dns-server.yml`) uses it for the `service_addresses` of a VM in the configuration's `hosts/infra/infra-vms.yaml`. `ns1`, `ns2`, … are given those addresses ([technical specification](../../../../docs/technical-specification.md#private-dns-servers)).

What it does:

- adds each address to the interface of the VM's own address now, with the same prefix length;
- writes `/etc/netplan/60-grumpylab-service-addresses.yaml`, which netplan merges into cloud-init's own file, so the addresses come back after a restart;
- removes an address that was taken out of the list, and the file when the list is empty;
- **refuses an address that another host still answers on** (`arping -D`), so it never takes an address that is still in use, for example by the old server before a cut-over.

It needs netplan (Debian and Ubuntu cloud images) and refuses a host without it. A service that listens on every address, like named (`listen-on { any; }`), answers on a new address without a restart.

| Variable | Default | Meaning |
|---|---|---|
| `service_addresses` | `[]` | The addresses, without a prefix length |
| `service_addresses_interface` | the default route's interface | Where they go |
| `service_addresses_prefix` | that interface's prefix length | Their prefix length |

In the sandbox: `-e dns_server_service_address_list=<free NAT address>` on a DNS converge. Take it outside the NAT's DHCP range, so that no new guest is given it.

## Rehearsed with a pair (core#275)

A primary and a secondary, each with a service address, on sandbox guests (2026-12-21; the pair commands are in `converge-dns-server.yml`'s header):

- **Both converge, transfer and validate.** Each converged twice (`changed=0` the second time), the secondary waited for its first transfer, and `validate-dns-server.yml` passed on both. Each answered the zone's SOA, with the same serial, on its own address and on its service address.
- **The servers talk on their own addresses.** NOTIFY went from the primary's own address to the secondary's, and the secondary's transfers came from its own address. Neither used a service address. The kernel picks the interface's primary address as the source, and a service address is a secondary address on the same subnet. So the ACLs and firewall rules keyed on the VMs' own addresses hold.
- **A rebuilt primary's serial read** (its zone file removed, then converged again) asked the secondary at its own address and seeded one above the secondary's serial. The secondary then served the new serial on its service address too.
- **Moving an address:** with the address on a third guest standing in for the old server, the converge stopped at "is in use: another host answered for it". Once the address was removed there, the next converge took it, and the run after that reported `changed=0`.

Each address it adds is announced with a gratuitous ARP (`arping -U`), so neighbours that cached the old server's MAC address update their entry at once. Not covered: a restart of the VM (netplan's file was written but not re-read), and a client that ignores gratuitous ARP: it keeps sending to the old MAC until its ARP entry expires, usually within minutes.
