# Grant Agents Sudo for a Limited Time

**Kind:** runbook  
**Audience:** Operator  
**Last updated:** 2027-01-01  
**Status:** Active runbook  
**Scope:** Granting, renewing, revoking, and listing `agent-rw`'s sudo on hosts that already have the account

The rules, and what a grant reaches: [access specification, elevated access](../specifications/access-specification.md#elevated-access). A grant is Tier 3, ends by itself after at most 72 hours, and names its hosts and hours: there is no "all" and no default. The [sandbox host](../specifications/access-specification.md#standing-sudo) is not covered. A VM in a group whose `agent_access_withheld` entry names `agent-rw` is refused; the agent VMs are in one.

## Before you start

- **Work in a terminal:** ssh and sudo ask for passwords there.
- **In the toolbox** (`scripts/toolbox make …`), it reaches the Proxmox nodes as `root` and asks for that node's password each time, and the VMs through Ansible. A jump host that is a VM of the inventory counts as a VM.
- **On your own machine** (the same `make` without the toolbox), it uses your own SSH login, for example a key that `root` on the nodes accepts. This is the only way for a jump host that isn't a VM of the inventory, and for `AGENT_SUDO_VIA`. It hands the VMs over to Ansible in the toolbox by itself.
- **Each host has a pinned host key** and is in the inventory (`proxmox`, `cloud_vms`, or `managed_linux`) or a jump host in the configuration's `metadata/config/private/agent-access.yaml`. Any other host is refused.

## Grant or renew

1. **Preview it.** This logs in and prints every change without making it:

   ```bash
   make agent-access-sudo-grant AGENT_SUDO_HOSTS='node01 bastion01 app01' HOURS=72 DRY_RUN=1
   ```

2. **Grant it:** the same without `DRY_RUN=1`. A host that holds the LDAP directory is named first, because root there reaches every account in the directory. Type `directory` to go on. For a host that holds one of root's listed keys, the command names the hosts that the key opens, in the preview too. Type `root` to go on. Without a terminal, nothing is granted on either kind of host.
3. **Record when it ends,** where your installation tracks its open work.

A renewal is the same command. It starts a new period from now and removes the old grant first, so `agent-rw` has no sudo for a moment.

**Options**

| Setting | When |
|---|---|
| `AGENT_SUDO_OPERATOR=<name>` | Your login on the jump host differs from what ssh would choose |
| `AGENT_SUDO_VIA=<jump host>` | One login and one sudo password for all Proxmox nodes: they are reached from that jump host as root. Also for revoke. Leave it out when the jump host is down |

## Revoke, and see what is open

```bash
make agent-access-sudo-revoke AGENT_SUDO_HOSTS='node01'
make agent-access-sudo-report        # when each grant ends
```

The report reads the expiry timer on each host. Sudo that was given some other way does not show in it.

## When it fails

| What you see | What to do |
|---|---|
| A renewal stops part-way | `agent-rw` is left without sudo on that host. Run it again |
| A node is refused because it isn't pinned | Pin its host key first (`make pve-host-key` for a VM, the console for a node), then run it again |
| A node refuses `root`'s password | [The first login's table](converge-proxmox-node.md#2-log-in-to-a-new-node-for-the-first-time-tier-3-the-operator) says what to look at on the console |
| It asks for a password and there is no terminal | Run it in a terminal. Without one, only keys and passwordless sudo work |
