# Converge a Proxmox VE Node

**Status:** Active runbook (the playbook is tested on a nested Proxmox VE guest in the agent sandbox; production nodes not yet converged)  
**Intended path:** `docs/runbooks/converge-proxmox-node.md`  
**Last updated:** 2026-12-14  
**Audience:** Operators, agents  
**Scope:** Rehearsing, converging and validating the base on a standalone Proxmox VE hypervisor with [`converge-proxmox-node.yml`](../../orchestration/ansible/playbooks/converge-proxmox-node.yml). Patching the node is a separate runbook: [Test and apply Proxmox VE patches](test-proxmox-patches.md).

Names here are examples: `node01` stands for a node in the `proxmox` group of the private inventory. Tiers are in the [technical specification](../technical-specification.md#access-tiers).

## What the playbook does

A Proxmox node has no platform role yet, so the playbook is the [base](../technical-specification.md#base-configuration) with its exceptions for hypervisors, followed by the read-only validation:

- **[`converge-base.yml`](../../orchestration/ansible/playbooks/converge-base.yml)** for `base_hosts: proxmox`:
  - `agent_accounts`: `agent-ro` and `agent-rw`, with keys accepted only from the jump hosts;
  - `common_baseline`: the baseline packages, sshguard with its whitelist, the jump hosts exempt from sshd's per-source penalties, and the timezone;
  - `local_users`;
  - `qemu_guest_agent`, which does nothing on bare metal.
- **On a hypervisor:**
  - `cloud_init_base` is skipped;
  - unattended upgrades stay off, because nodes are patched in stages;
  - the play first checks that `pveversion` runs.
- **[`validate-proxmox.yml`](../../orchestration/ansible/playbooks/validate-proxmox.yml)** checks the node against `hosts/hypervisors/proxmox-standalone-nodes.yaml` and changes nothing:
  - the management address;
  - each bridge and its address;
  - each storage, active, and the shared NFS datastore mounted;
  - the Proxmox VE major version.

Tags narrow a run: `baseline`, and each role's name.

## 1. Rehearse in the sandbox (Tier 2)

A nested Proxmox VE guest needs about 4 GiB of memory and a 64 GiB disk from the sandbox's guest quota.

```bash
make template-refresh TEMPLATE_TARGET=sandbox TEMPLATE_IMAGE=pve-9
make sandbox-create SANDBOX_ARGS='vm-pve --image pve-9 --memory 4096 --ttl 4'
make sandbox-ssh-config
make sandbox-converge SANDBOX_ARGS='sbx-vm-pve validate-proxmox.yml'
make sandbox-converge SANDBOX_ARGS='sbx-vm-pve converge-proxmox-node.yml --check'
make sandbox-converge SANDBOX_ARGS='sbx-vm-pve converge-proxmox-node.yml'
make sandbox-converge SANDBOX_ARGS='sbx-vm-pve converge-proxmox-node.yml'    # expect changed=0
make sandbox-destroy SANDBOX_ARGS='<vmid>'
```

The guest has no entry in the node metadata, so validation checks only its `local` storage and the major version. Bridges, addresses and the NFS datastore are checked on real nodes only.

## 2. Before the first converge of a node

1. **The node is in the inventory and the metadata:** it is in the `proxmox` group of the private inventory, and has an entry in `proxmox-standalone-nodes.yaml` with its address, bridges, storage and version.
2. **Its SSH host key is pinned:** `make pve-host-key HOST_KEY_ARGS='node01 --write'`.
3. **Read-only checks pass first:** `make ansible-validate-proxmox PROXMOX_LIMIT=node01`. A failure here means the metadata or the node is wrong. Settle which before converging.
4. **Connection:** `make proxmox-converge` and `make ansible-validate-proxmox` connect as `agent-rw` through the jump host, with the node's pinned host key, as the access bootstrap does. `agent-rw` has root on a node only while an [elevated-access grant](../access-specification.md#elevated-access) is open there, so open one for the node first (`make agent-access-sudo-grant`); each converge stays Tier 3. A sandbox guest keeps the connection that `make sandbox-converge` gives it.

## 3. Converge (Tier 3)

One node at a time. Start with the node that carries the least: a node with the firewalls goes last.

```bash
make proxmox-converge PROXMOX_LIMIT=node01 ANSIBLE_CHECK=1    # review the diff
make proxmox-converge PROXMOX_LIMIT=node01
make proxmox-converge PROXMOX_LIMIT=node01 ANSIBLE_CHECK=1    # expect changed=0
```

**Always pass `PROXMOX_LIMIT`.** Without it the run covers every node.

**Expected first run:**
- the baseline packages, Debian 13 without `software-properties-common`;
- sshguard and its whitelist;
- the timezone;
- the agent accounts;
- the validation passing.

Unattended upgrades are not installed.

## 4. Validate

```bash
make ansible-validate-proxmox PROXMOX_LIMIT=node01
```

It uses `become` on the node to read `pvesm`, and changes nothing. Then check that agents can log in with `scripts/agent-login-check node01.lab.example.net` (the node's full name): it must print `PASS` with the system logs readable.

## 5. Afterwards

- **Record the result per node,** and any metadata the validation proved wrong (bridges, addresses, version), in the node's ticket.
- **If a run fails half-way,** run it again: every task is safe to repeat. A failure in the validation changes nothing on the node. Correct the metadata or the node, then validate again.
