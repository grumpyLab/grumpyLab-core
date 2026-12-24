# Converge a Proxmox VE Node

**Kind:** runbook  
**Audience:** Operator  
**Last updated:** 2026-12-15  
**Status:** Active runbook (the playbook is tested on a nested Proxmox VE guest in the agent sandbox)  
**Scope:** Converging and validating the base on a standalone Proxmox VE hypervisor with [`converge-proxmox-node.yml`](../../orchestration/ansible/playbooks/converge-proxmox-node.yml). Patching the node is a separate runbook: [Test Proxmox VE updates](test-proxmox-patches.md).

What the playbook does, how it connects and what the validation checks: [technical specification, Proxmox VE nodes](../technical-specification.md#proxmox-ve-nodes). Names here are examples: `node01` stands for a node in the `proxmox` group of the private inventory. Tiers are in the [access specification](../access-specification.md#access-tiers).

## 1. Have it rehearsed in the sandbox (Tier 2)

An agent runs the playbook on a nested Proxmox VE guest first ([specification](../technical-specification.md#proxmox-ve-nodes)). Read its result before converging a real node.

## 2. Before the first converge of a node

1. **The node is in the inventory and the metadata:** it is in the `proxmox` group of the private inventory, and has an entry in `proxmox-standalone-nodes.yaml` with its address, bridges, storage and version.
2. **Its SSH host key is pinned,** compared at the node's console: `make pve-host-key` reads only VMs, through their guest agent. At the console, as root:

   ```bash
   ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
   ```

   Compare that fingerprint with the one of the line that you add to the configuration's `metadata/config/private/ssh/known_hosts`, in a pull request ([rule](../access-specification.md#agent-access-requirements)).
3. **Read-only checks pass first:** `make ansible-validate-proxmox PROXMOX_LIMIT=node01`. A failure here means the metadata or the node is wrong. Settle which before converging.
4. **Open an elevated-access grant** for the node: `make agent-access-sudo-grant` ([rule](../access-specification.md#elevated-access)).

## 3. Converge (Tier 3)

One node at a time. Start with the node that carries the least: a node with the firewalls goes last. **Always pass `PROXMOX_LIMIT`.**

```bash
make proxmox-converge PROXMOX_LIMIT=node01 ANSIBLE_CHECK=1    # review the diff
make proxmox-converge PROXMOX_LIMIT=node01
make proxmox-converge PROXMOX_LIMIT=node01                   # second run: expect changed=0
```

**Expected first run:**
- the baseline packages;
- sshguard and its whitelist;
- the timezone;
- the agent accounts;
- the validation passing.

Unattended upgrades are not installed.

## 4. Validate

```bash
make ansible-validate-proxmox PROXMOX_LIMIT=node01
```

Then check that agents can log in with `scripts/agent-login-check node01.lab.example.net` (the node's full name): it must print `PASS` with the system logs readable.

## 5. Afterwards

- **Record the result per node,** and any metadata the validation proved wrong (bridges, addresses, version), in the node's ticket.
- **After a node was reinstalled,** it has a new SSH host key and a new API CA. Once the host key is pinned, `make proxmox-access-bootstrap PROXMOX_ACCESS_LIMIT=node01` pins the CA again, with `ANSIBLE_CHECK=1` first: it shows the old and the new fingerprint and changes nothing. A run without it writes the new pin before it shows them. Commit the file under `metadata/config/private/proxmox/ca/` in a pull request. Until it is merged, tools in other checkouts refuse the node's API.
- **If a run fails half-way,** run it again. A failure in the validation changes nothing on the node. Correct the metadata or the node, then validate again.
