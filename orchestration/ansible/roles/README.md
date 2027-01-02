# Ansible Roles

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2027-01-01

> See [`README.md`](../../../README.md) for the documentation hub and [`../README.md`](../README.md) for the higher-level Ansible guidance.

## The roles

- `agent_access/` — one agent account, its keys, and time-limited sudo
- `agent_accounts/` — both agent accounts, with the repository's keys; part of the base, so every converge applies it
- `agent_host/` — a host for Claude Code sessions: account, rootless Podman, locked Claude settings
- `github_app/` — turns a GitHub App's key into tokens of at most one hour, for the agent hosts and the automation hosts
- `cloud_init_base/` — cloud-init completion and cleanup on cloud VMs
- `common_baseline/`
- `package_updates/`
- `package_cache_client/` — lets apt and dnf ask the package cache first, and the distribution's own servers when it doesn't answer
- `qemu_guest_agent/`
- `local_users/`
- `ansible_login_keys/` — extra keys for Ansible's login, each accepted from its own address; part of the base
- `sshd/` — sshd's settings in one file, and root's listed keys; part of the base
- `ufw_firewall/` — the host firewall on Debian-family hosts
- `firewalld_firewall/` — the host firewall on RedHat-family hosts
- `service_addresses/` — extra IPv4 addresses a VM carries for a service, such as `ns1`'s
- `autofs_client/`
- `udhcpd_server/`
- `nginx_webserver/`
- `lab_watcher/` — Gatus behind nginx: the page that shows which hosts and services fail
- `mail_relay/` — each host's own mail program, which hands everything to the mail hub
- `mail_hub/` — the one way out for the lab's mail: exim in a container, to an outside provider over verified TLS
- `package_cache/` — the package cache itself, a container that fetches each package from the internet once
- `playbook_runner/` — what runs Ansible on the automation hosts: an image, two checkouts, and the command `run-playbook`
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

A role is reusable and about one host. It gets its values from variables, not from branches for single hosts. Sequence, maintenance windows, and work across hosts belong in a playbook ([rules](../../../docs/specifications/ansible-specification.md#converge-layers)).
