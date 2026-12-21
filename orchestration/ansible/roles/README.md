# Ansible Roles

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-15

> See [`README.md`](../../../README.md) for the documentation hub and [`../README.md`](../README.md) for the higher-level Ansible guidance.

## Purpose

Reusable **configuration-management logic** belongs here.

These roles are intended to make a host or reusable host profile converge to a desired state. Ordered, multi-host workflows should stay in `orchestration/ansible/playbooks/`.

## Current roles

- `agent_access/` — one agent account, its keys, and time-limited sudo
- `agent_accounts/` — both agent accounts, with the repository's keys; part of the base, so every converge applies it
- `agent_host/` — a host for Claude Code sessions: account, rootless Podman, locked Claude settings
- `cloud_init_base/` — cloud-init completion and cleanup on cloud VMs
- `common_baseline/`
- `package_updates/`
- `qemu_guest_agent/`
- `local_users/`
- `ufw_firewall/`
- `service_addresses/` — extra IPv4 addresses a VM carries for a service, such as `ns1`'s
- `autofs_client/`
- `udhcpd_server/`
- `nginx_webserver/`
- `synology/`
- `podman_runtime/`
- `podman_bitwarden_secrets/`
- `podman_quadlet_deploy/`
- `template_provision/` — cloud template build provisioning and cleanup
- `pve_host/` — Proxmox VE on Debian, for the derived `pve-9` template
- `proxmox_access/` — Proxmox pools, roles, tokens, and ACLs from `proxmox-access.yaml`
- `sandbox_host/` — nested agent sandbox host convergence
- `bind9_server/` — private authoritative BIND 9, primary or secondary (the DNS roles of the infrastructure VMs)
- `openldap_server/` — one OpenLDAP server of a replicating pair (the `ldap` role of the infrastructure VMs)
- `ldap_client/` — personal directory logins on ordinary hosts (sssd over LDAPS); never on a directory server or an agent host

## Status

Most current roles are **active, migration-oriented baselines** derived from the SaltStack-to-Ansible transition work. Additional roles may be added over time for concerns such as:

- `proxmox/`
- `opnsense/`
- `kubernetes/`

## Guidance

- keep roles reusable and host-focused
- prefer role variables and metadata-driven inputs over host-specific task branching
- place sequencing, maintenance windows, and cross-host coordination in playbooks rather than role internals