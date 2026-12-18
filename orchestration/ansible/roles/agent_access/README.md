# `agent_access` role

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-15

> See [`README.md`](../../../../README.md) for the documentation hub and [`docs/access-specification.md`](../../../../docs/access-specification.md#access) for agent access tiers.

## Purpose

Create a grumpyLab agent account (`agent-ro` or `agent-rw`) on hypervisors and VMs with the same UID/GID as its LDAP placeholder, a local home under `/local/home`, and a key accepted only from the jump host. Playbooks don't use it directly: [`agent_accounts`](../agent_accounts/README.md) applies it once per account.

## What it does

- refuses to run if the UID or GID belongs to another account or group
- creates the account's group and user with home `/local/home/<user>` (0750); `ro` accounts may join the groups for reading logs, where the host has them
- on a host with SELinux (Rocky), labels `/local/home` like `/home`: without that, sshd cannot read the key
- installs the one or two public keys exclusively, with `from=` set to the jump host, optional `expiry-time=`, and agent/X11 forwarding disabled, in a root-owned file, `/etc/ssh/authorized_keys.d/<user>`: the account can't add a key of its own or drop those options. A `Match User` block in `/etc/ssh/sshd_config.d/` makes sshd read only that file for the account; the role stops first if the host's `sshd_config` doesn't include that folder, and removes the account's old `~/.ssh/authorized_keys`
- for `rw` accounts with `agent_access_sudo_hours > 0`, installs sudo if needed and grants passwordless sudo that a persistent systemd timer removes after that many hours, even across reboots; `0` removes any grant, and by default a running one is left alone; `ro` accounts never receive one

The jump host itself (`bastion01` in the [example lab](../../../../docs/example-lab.yaml)) uses [`scripts/bootstrap-agent-jump-host.sh`](../../../../scripts/bootstrap-agent-jump-host.sh), because its LDAP client setup needs the placeholder-aware account creation done there.

## Main variables

| Variable | Default | Purpose |
|---|---|---|
| `agent_access_user` / `agent_access_role` | `""` | Account name and `ro` or `rw` |
| `agent_access_uid` / `agent_access_gid` | `null` | Must match the LDAP placeholder; GID defaults to the UID |
| `agent_access_public_keys` | `[]` | The account's one or two public keys; any other key is removed |
| `agent_access_groups` | `[]` | `ro` only: `systemd-journal` and `adm`; one the host lacks is skipped |
| `agent_access_key_sources` | `[]` | Addresses allowed to use the key |
| `agent_access_key_expiry` | `""` | Optional `YYYYMMDD` key expiry |
| `agent_access_sudo_hours` | `""` | Hours of passwordless sudo (`rw` only); `0` removes it, empty leaves it alone |

VMs get it from their converge, and the Proxmox nodes from [`bootstrap-agent-access.yml`](../../playbooks/bootstrap-agent-access.yml) with `make agent-access-bootstrap`. Host keys are pinned in `metadata/config/private/ssh/known_hosts`; day-to-day agent logins use [`scripts/agent-ssh`](../../../../scripts/agent-ssh).

`agent-access.yaml` names the jump hosts: `agent_access_jump_host` for one, or `agent_access_jump_hosts` for a list, in the order to try them. Every hop, in `scripts/agent-ssh` and in the playbooks, goes through [`scripts/agent-jump`](../../../../scripts/agent-jump), which uses the first jump host whose SSH port answers. For recovery while DNS is down, `agent_access_jump_addresses` gives a jump host's address: when its name doesn't resolve, the hop goes to that address and ssh checks the host key pinned under the name (`HostKeyAlias`). The address must be one of `agent_access_key_sources`.

**All jump hosts must be names in one domain.** With an entry from another domain, or an IP address in the list, every connection behind a jump host is refused, also those that another entry could have carried. `make config-validate` refuses such a list.

A new jump host also needs its host key pinned, its address in `agent_access_key_sources`, and its name on the `Match !host` line of `metadata/config/private/ssh/agent_ssh_config`; `make check` fails when that line and the setting differ.

## Granting sudo

`agent-rw` sudo is an [elevated-access](../../../../docs/access-specification.md#elevated-access) grant: the operator approves the hosts and the hours every time (Tier 3), and it ends by itself after at most 72 hours. To grant, renew, or revoke it on a host that already has the account, run these on the operator's machine, not in the toolbox:

```bash
make agent-access-sudo-grant AGENT_SUDO_HOSTS='NODE JUMPHOST VM' HOURS=72
make agent-access-sudo-revoke AGENT_SUDO_HOSTS='NODE'
make agent-access-sudo-report        # when each grant ends; Tier 1 read as agent-ro
```

- On the Proxmox nodes and the jump hosts it logs in as the operator (root on the nodes, the operator's account with sudo on a jump host) and uses no agent credential, so it works when every agent grant has lapsed. `AGENT_SUDO_OPERATOR=<name>` sets the jump host login if it differs from ssh's own choice.
- On VMs it runs the same script through Ansible, as Ansible's login ([`agent-rw-sudo.yml`](../../playbooks/agent-rw-sudo.yml)), one VM at a time. Ansible is in the toolbox, so the command hands the VMs to it after the other hosts; `make` prepares Ansible's key there.
- The hosts come from the configuration: the inventory's `proxmox` group, the jump hosts in `metadata/config/private/agent-access.yaml`, and the inventory's `cloud_vms` and `managed_linux` VMs. A VM in a group whose `agent_access_withheld` entry names `agent-rw`, such as the agent VMs, is refused, and so is every other host. Each host needs a pinned host key. There is no "all" and no default for `HOURS`.
- A VM that holds the LDAP directory (the `ldap` role in `hosts/infra/infra-vms.yaml`) is named before the grant, because root there reaches every account in the directory; the operator types `directory` to go on. Without a terminal nothing is granted there.
- ssh and sudo ask for passwords on the terminal. Without a terminal, such as in an agent's shell, only keys and passwordless sudo work.
- **One login through a jump host:** `AGENT_SUDO_VIA=<jump host>` (also for revoke) logs in to that jump host once, with one sudo password, and reaches the Proxmox nodes from there as root, the jump host's own path to them. Root there checks each node's key against the keys this repository pins (`metadata/config/private/ssh/known_hosts`), never its own known hosts, and never accepts a new one (`StrictHostKeyChecking=yes`, `BatchMode=yes`). The pinned keys of the nodes in that run go to the jump host in a temporary file, which is removed afterwards; nothing is added to root's files there. A node that isn't pinned is refused before any login. The jump host itself, if named, is granted in the same login. It relies on the jump host root's key on the nodes, which already exists, so it adds no trust. When the jump host is down, leave `AGENT_SUDO_VIA` out: each node is then reached directly.
- `DRY_RUN=1` logs in and prints every change without making it.
- A renewal starts a new period from now. It removes the old grant first, so `agent-rw` has no sudo for a moment; if the renewal fails part-way, `agent-rw` is left without sudo.
- Record the new expiry time where your installation tracks its open work.
- The report reads the expiry timer. Debian closes `/etc/sudoers.d` to `agent-ro`, so sudo given some other way does not show in it.

[`scripts/agent-access-sudo-grant.sh`](../../../../scripts/agent-access-sudo-grant.sh) does the work on the host and writes the same files as this role; [`tests/test_agent_access_sudo.py`](../../../../tests/test_agent_access_sudo.py) fails when the two differ. The sandbox host is not covered. `make sandbox-host-converge SANDBOX_CONNECT_USER=agent-rw` renews a grant there only while one is still running, because it needs that sudo itself. Once the grant has ended, only a [rebuild](../../../../docs/agent-sandbox.md#rebuild-the-sandbox-host) brings it back.

[`test-agent-access-sudo.yml`](../../playbooks/test-agent-access-sudo.yml) rehearses a change to the script on a sandbox guest, and [`test-agent-rw-sudo.yml`](../../playbooks/test-agent-rw-sudo.yml) the VM path through Ansible.
