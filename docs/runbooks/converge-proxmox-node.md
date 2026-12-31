# Converge a Proxmox VE Node

**Kind:** runbook  
**Audience:** Operator  
**Last updated:** 2026-12-28  
**Status:** Active runbook (the playbook is tested on a nested Proxmox VE guest in the agent sandbox)  
**Scope:** The first login on a freshly installed standalone Proxmox VE hypervisor, and converging and validating its base with [`converge-proxmox-node.yml`](../../orchestration/ansible/playbooks/converge-proxmox-node.yml). Patching the node is a separate runbook: [Test Proxmox VE updates](test-proxmox-patches.md).

What the playbook does, how it connects and what the validation checks: [technical specification, Proxmox VE nodes](../specifications/technical-specification.md#proxmox-ve-nodes). Names here are examples: `node01` stands for a node in the `proxmox` group of the private inventory. Tiers are in the [access specification](../specifications/access-specification.md#access-tiers).

## 1. Have it rehearsed in the sandbox (Tier 2)

An agent runs the playbook on a nested Proxmox VE guest first ([specification](../specifications/technical-specification.md#proxmox-ve-nodes)). Read its result before converging a real node.

## 2. Log in to a new node for the first time (Tier 3, the operator)

For a node that was just installed, or installed again. The rule, and what this creates: [first login on a node](../specifications/access-specification.md#first-login-on-a-node). You need the node's console and the `root` password from its installer.

1. **The node is in the configuration:** in the `proxmox` group of the private inventory with its address as `ansible_host`, in `proxmox-standalone-nodes.yaml` with an `api_ca_file`, and with a section in `proxmox-access.yaml`. Storage that this section names is set up on the node.
2. **At the node's console,** show the fingerprint: `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`
3. **In a terminal on your machine:**

   ```bash
   scripts/toolbox make node-first-login NODE=node01
   ```

   It shows the fingerprint it was offered. Type `yes` only if it is the console's, then the password when `ssh` asks. For a node that was installed again it asks for the word `reinstalled` instead.
   **On a node that is set up already,** a run sets `agent-rw`'s sudo to end 8 hours from now, so it also shortens a grant that would last longer. `AGENT_SUDO_HOURS=<hours>` gives another time.
4. **Afterwards:** commit the two pins (`known_hosts` and the file under `metadata/config/private/proxmox/ca/`) in a pull request, and store each new token secret in the secrets manager, as the output says.

| What you see | What to do |
|---|---|
| `no host key from …` | The node isn't reachable from the toolbox: check its address and the network |
| `no login as root` | The password was wrong, or the node refuses root's password over SSH. At the console, `sshd -T` shows `permitrootlogin` and `passwordauthentication`; both must be `yes` for this one login. Set them back afterwards if you want them closed |
| A playbook failed | The host key stays pinned. Correct the cause and run the same command again |

## 3. Before the first converge of a node

1. **The node is in the inventory and the metadata:** it is in the `proxmox` group of the private inventory, and has an entry in `proxmox-standalone-nodes.yaml` with its address, bridges, storage and version.
2. **Its SSH host key is pinned.** The first login did it. For a node that has its accounts but no pinned key, compare the key at the node's console; `make pve-host-key` reads only VMs, through their guest agent. At the console, as root:

   ```bash
   ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
   ```

   Compare that fingerprint with the one of the line that you add to the configuration's `metadata/config/private/ssh/known_hosts`, in a pull request ([rule](../specifications/access-specification.md#agent-access-requirements)).
3. **Read-only checks pass first:** `make ansible-validate-proxmox PROXMOX_LIMIT=node01`. A failure here means the metadata or the node is wrong. Settle which before converging.
4. **Open an elevated-access grant** for the node: `make agent-access-sudo-grant` ([rule](../specifications/access-specification.md#elevated-access)).

## 4. Converge (Tier 3)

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

## 5. Validate

```bash
make ansible-validate-proxmox PROXMOX_LIMIT=node01
```

Then check that agents can log in with `scripts/agent-login-check node01.lab.example.net` (the node's full name): it must print `PASS` with the system logs readable.

## 6. Let directory admins log in (optional)

The members of one directory group can log in to the node's web interface as admins ([how it works](../specifications/technical-specification.md#directory-logins-on-proxmox)). `root@pam` stays as it is, and is the way in while the directory is down.

0. The group has to be in the directory, with at least one member. Make it, or change its members, in the toolbox: `plan` shows it, `set` asks before it writes (Tier 3). The list is exact: who isn't named goes out. The number of a new group is a free one of the [managed block](../specifications/access-specification.md#account-uid-and-gid-allocation).

   ```bash
   make ldap-group LDAP_GROUP_ARGS='plan lab-admins --gid 70010 --member LOGIN --member LOGIN'
   make ldap-group LDAP_GROUP_ARGS='set lab-admins --gid 70010 --member LOGIN --member LOGIN'
   ```

1. Decide the group and its role, and add them to the node in the configuration's `metadata/config/private/proxmox-access.yaml`, in a pull request:

   ```yaml
       ldap_realm:
         name: lab                     # what the login page calls it, after the @
         group: lab-admins             # the group on the node
         directory_group: lab-admins   # the group in the directory
         role: Administrator
   ```

2. In the same pull request, look at `metadata/config/private/ldap/directory.yaml`. It has to name the variable with the bind account's password, or the run stops:

   ```yaml
   identity_client:
     bind_password_env: LDAP_BIND_PASSWORD
   ```

   The section's other settings are for [directory logins on ordinary hosts](../specifications/technical-specification.md#ldap-clients), and can wait.
3. With an elevated-access grant for the node, preview it, then set it (Tier 3). The password is `LDAP_BIND_PASSWORD` in the operator's `.env`:

   ```bash
   make proxmox-ldap-realm PROXMOX_LIMIT=node01 ANSIBLE_CHECK=1
   make proxmox-ldap-realm PROXMOX_LIMIT=node01
   ```

4. Log in to the web interface as one of the admins, with the realm that step 1 names.

**When the group changes, run it again,** at once when somebody leaves: until then they stay admins on the node. The run switches their login off, which also ends their sessions and API tokens there.

**Another role** in the settings replaces the old one with the next run. **For another `name` or `group`, take the old one back first:** the run makes the new one and leaves the old one as it is, with its members' logins and rights.

**To take it back,** remove `ldap_realm` from the node's settings, and the realm, its users and the group on the node's web interface (Datacenter, Permissions). Nothing removes them by itself.

## 7. Afterwards

- **Record the result per node,** and any metadata the validation proved wrong (bridges, addresses, version), in the node's ticket.
- **After a node was reinstalled,** it has a new SSH host key and a new API CA. The first login pins both. If only the CA is new, `make proxmox-access-bootstrap PROXMOX_ACCESS_LIMIT=node01` pins the CA again, with `ANSIBLE_CHECK=1` first: it shows the old and the new fingerprint and changes nothing. A run without it writes the new pin before it shows them. Commit the file under `metadata/config/private/proxmox/ca/` in a pull request. Until it is merged, tools in other checkouts refuse the node's API.
- **If the web interface has a wrong or broken certificate** of the public CA, or doesn't answer although `systemctl is-active pveproxy` says `active`: as root on the node, take the two files away and reload. The node then serves its own certificate again, which the tools accept all the time. SSH and the VMs go on meanwhile.
  ```bash
  rm -f /etc/pve/local/pveproxy-ssl.pem /etc/pve/local/pveproxy-ssl.key && systemctl reload-or-restart pveproxy
  ```
  The next `make certificates-put` for this node installs the right one again. Never touch `pve-ssl.pem`, `pve-ssl.key` or `pve-root-ca.pem`.
- **If a run fails half-way,** run it again. A failure in the validation changes nothing on the node. Correct the metadata or the node, then validate again.
