# `sandbox_host` role

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2026-12-23

> See [the technical specification](../../../../docs/specifications/technical-specification.md#agent-sandbox) for the nested sandbox design.

Converge a nested Proxmox VE host cloned from the `pve-9` template: host name and the `/etc/hosts` mapping Proxmox VE requires, a regenerated node certificate, IPv4 forwarding, a NAT bridge with masquerading, `dnsmasq` DHCP/DNS bound to that bridge only, and the pinned API CA certificate on the controller (written on first run; a later mismatch fails).

It also installs the idle check: a timer runs `grumpylab-sandbox-idle`, which shuts the host down when nobody uses it ([rules](../../../../docs/specifications/technical-specification.md#sandbox-host-rules)). `--dry-run` shows what it would do. [`test-sandbox-idle.yml`](../../playbooks/test-sandbox-idle.yml) rehearses it on a nested `pve-9` guest.

It switches automatic updates off, because the [weekly patch test](../../../../docs/specifications/technical-specification.md#patch-test) updates the host, and gives `agent-rw` [standing sudo](../../../../docs/specifications/access-specification.md#standing-sudo) if `sandbox_host_standing_sudo_user` names it.

All values come from `metadata/config/private/agent-sandbox.yaml` through [`converge-sandbox-host.yml`](../../playbooks/converge-sandbox-host.yml).
