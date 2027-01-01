# `pve_host` role

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2026-12-23

> See [the technical specification](../../../../docs/specifications/technical-specification.md#agent-sandbox) for the nested sandbox design.

Install Proxmox VE on Debian 13 following the official "Install Proxmox VE on Debian" procedure: verified archive keyring, no-subscription repository, Proxmox kernel, `proxmox-ve`, removal of the Debian kernel, and reboots. With `pve_host_template_cleanup` (default) it then removes per-host PVE state (cluster database, root SSH keys, build hosts entry) so each clone creates its own node certificates and CA.

Used for the derived `pve-9` template through [`build-pve-template.yml`](../../playbooks/build-pve-template.yml). `pve_host_keyring_sha256` holds the keyring's verified SHA-256 (set 2026-12-08 in [`defaults/main.yml`](defaults/main.yml)); the role refuses to run without it.
