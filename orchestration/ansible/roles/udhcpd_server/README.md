# `udhcpd_server` role

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2027-01-01

> See [`README.md`](../../../../README.md) for the documentation hub, [`../README.md`](../README.md) for the role collection overview, and [`../../README.md`](../../README.md) for Ansible guidance.

## Purpose

Manages BusyBox `udhcpd` service configuration first translated from an earlier SaltStack setup.

## Status

Active migration-oriented role for the small number of hosts that should provide DHCP services.

## What it does

- installs the `udhcpd` package
- merges a host profile from `udhcpd_server_profiles` with `udhcpd_server_settings`
- renders `/etc/default/udhcpd`
- renders `/etc/udhcpd.conf`, with as many leases (`max_leases`) as the range has addresses
- ensures the service state matches `udhcpd_server_manage` and the effective profile

Use `udhcpd_server_manage: true` only on intended DHCP servers.

## Profiles by hostname or label

`udhcpd_server_profiles` is keyed by inventory hostname or by label, an inventory group. A host's effective settings are `udhcpd_server_settings`, then the profile of each of its groups that has one (in sorted order), then its own profile (`udhcpd_server_profile`, the hostname by default). So a label such as `dhcp_lan` can carry what its servers share, and each host only its range:

```yaml
udhcpd_server_profiles:
  dhcp_lan:
    domain: lab.example.net
    router: 192.0.2.1
    dns_servers: [192.0.2.53, 192.0.2.54]
    static_leases:
      - {mac: "02:00:00:00:00:01", ip: 192.0.2.20, comment: printer}
  dhcp-a:
    range_start: 192.0.2.170
    range_end: 192.0.2.179
  dhcp-b:
    range_start: 192.0.2.180
    range_end: 192.0.2.189
```

Two servers on one network share it by **split ranges**, not failover: each hands out its own range, and both know every reservation.

## Validation

Before anything is installed, the role stops when a server's range runs backwards, an address or a MAC is reserved twice, a reservation lies inside the dynamic range, or two servers in the play have overlapping ranges.

## Preview

`make dhcp-server-converge` runs the role on the inventory group `dhcp_servers` ([runbook](../../../../docs/runbooks/converge-dhcp-server.md)); the legacy hosts still get it from `converge-network-services.yml`. Preview with `ANSIBLE_CHECK=1` first. That shows the rendered `/etc/udhcpd.conf` and `/etc/default/udhcpd`, and changes nothing.
