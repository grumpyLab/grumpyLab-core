# `agent_access` role

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2027-01-01

> See [`README.md`](../../../../README.md) for the documentation hub and [`docs/specifications/access-specification.md`](../../../../docs/specifications/access-specification.md#access) for agent access tiers.

## Purpose

Create a grumpyLab agent account (`agent-ro` or `agent-rw`) on hypervisors and VMs with the same UID/GID as its LDAP placeholder, a local home under `/local/home`, and a key accepted only from the jump host. Playbooks don't use it directly: [`agent_accounts`](../agent_accounts/README.md) applies it once per account.

## What it does

- refuses to run if the UID or GID belongs to another account or group
- creates the account's group and user with home `/local/home/<user>` (0750); `ro` accounts may join the groups for reading logs, where the host has them
- on a host with SELinux (Rocky), labels `/local/home` like `/home`: without that, sshd cannot read the key
- installs the one or two public keys exclusively, with `from=` set to the jump host, optional `expiry-time=`, and agent/X11 forwarding disabled, in a root-owned file, `/etc/ssh/authorized_keys.d/<user>`: the account can't add a key of its own or drop those options. The role [`sshd`](../sshd/README.md), which comes later in the base, has sshd read only that file for the account
- for `rw` accounts with `agent_access_sudo_hours > 0`, installs sudo if needed and grants passwordless sudo that a persistent systemd timer removes after that many hours, even across reboots; `0` removes any grant, and by default a running one is left alone; `ro` accounts never receive one

The jump host itself (`bastion01` in the [example lab](../../../../docs/example-lab.yaml)) uses [`scripts/bootstrap-agent-jump-host.sh`](../../../../scripts/bootstrap-agent-jump-host.sh), because its LDAP client setup needs the placeholder-aware account creation done there.

## Main variables

| Variable | Default | Purpose |
|---|---|---|
| `agent_access_user` / `agent_access_role` | `""` | Account name and `ro` or `rw` |
| `agent_access_uid` / `agent_access_gid` | `null` | Must match the LDAP placeholder; GID defaults to the UID |
| `agent_access_home_base` / `agent_access_shell` | none | Settings (`metadata/config/shared/defaults/agent-access.yaml`): the homes' folder and the login shell. Without them the run stops |
| `agent_access_public_keys` | `[]` | The account's one or two public keys; any other key is removed |
| `agent_access_groups` | `[]` | `ro` only: `systemd-journal` and `adm`; one the host lacks is skipped |
| `agent_access_key_sources` | `[]` | Addresses allowed to use the key |
| `agent_access_key_expiry` | `""` | Optional `YYYYMMDD` key expiry |
| `agent_access_sudo_hours` | `""` | Hours of passwordless sudo (`rw` only); `0` removes it, empty leaves it alone |

VMs get it from their converge, and the Proxmox nodes from [`bootstrap-agent-access.yml`](../../playbooks/bootstrap-agent-access.yml), with `make node-first-login` on a new node and `make agent-access-bootstrap AGENT_ACCESS_CONNECT_USER=agent-rw` later. Host keys are pinned in `metadata/config/private/ssh/known_hosts`; day-to-day agent logins use [`scripts/agent-ssh`](../../../../scripts/agent-ssh).

How the jump hosts are named and tried is in the [access specification](../../../../docs/specifications/access-specification.md#agent-jump-hosts).

## Granting sudo

`agent-rw`'s sudo is an [elevated-access](../../../../docs/specifications/access-specification.md#elevated-access) grant. The operator's steps are in the runbook [Grant agents sudo for a limited time](../../../../docs/runbooks/grant-agent-sudo.md).

[`scripts/agent-access-sudo-grant.sh`](../../../../scripts/agent-access-sudo-grant.sh) does the work on the host and writes the same files as this role; [`tests/test_agent_access_sudo.py`](../../../../tests/test_agent_access_sudo.py) fails when the two differ. The sandbox host is not covered. `make sandbox-host-converge SANDBOX_CONNECT_USER=agent-rw` renews a grant there only while one is still running, because it needs that sudo itself. Once the grant has ended, only a [rebuild](../../../../docs/runbooks/agent-sandbox.md#rebuild-the-sandbox-host) brings it back.

[`test-agent-access-sudo.yml`](../../playbooks/test-agent-access-sudo.yml) rehearses a change to the script on a sandbox guest, and [`test-agent-rw-sudo.yml`](../../playbooks/test-agent-rw-sudo.yml) the VM path through Ansible.
