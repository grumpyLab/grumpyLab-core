# Agent Sandbox

**Kind:** runbook (in review)  
**Status:** Active runbook  
**Intended path:** `docs/agent-sandbox.md`  
**Last updated:** 2026-12-14  
**Audience:** Operators, agents  
**Scope:** The Tier 2 agent sandbox: a disposable nested Proxmox VE host where agents create, change, and destroy VMs under standing approval

The decision is ADR-008 in [`architecture-specification.md`](architecture-specification.md#architectural-decision-summary); the access rules are in [`technical-specification.md`](technical-specification.md#agent-sandbox). Every value below comes from the configuration's `metadata/config/private/agent-sandbox.yaml`. Names are those of the invented [example lab](example-lab.yaml).

## Design

```
outer node (outer.target)
  pool agent-sandbox (operator-owned)
    sandbox host VM (outer.name, outer.vmid), cloned from the current pve-9 template
      static address on outer.network.bridge, VM firewall:
        in:  outer.firewall.inbound_tcp_ports from the agent jump host only
        out: DNS to the configured resolvers; NTP/HTTP(S) to the internet; private ranges dropped
      nested Proxmox VE (agent-owned)
        NAT bridge inner.nat.bridge (inner.nat.cidr) with dnsmasq DHCP/DNS
        pool templates: debian-13, rocky-9, ubuntu-24.04, pve-9 (built by pve-template, target `sandbox`)
        pool sandbox: guests in inner.vmid_range, each with an expiry tag
```

- **Boundary.** The outer firewall and the outer node's ACLs bound the sandbox; agents hold no outer-node rights except through the `sandbox-operator` token (power, snapshot, rollback, and host-key reads on the sandbox pool). Inside, the `agent@pve` token can manage VMs, templates, storage, and networks, but not users, realms, or node system settings.
- **Reach.** Agents reach the sandbox host through the agent jump host as `agent-ro` / `agent-rw`, and guests through the sandbox host ([`make sandbox-exec`](#daily-use-tier-2)). Guest host keys are read through the guest agent, never trusted on first use.
- **Disposable.** The host lives [at most 30 days and is off when nobody uses it](#lifetime-and-idle-shutdown). The `clean-baseline` snapshot restores the converged host; rebuilding from the template is a Terraform replace plus a converge.
- **Capacity.** The host's memory and the guest quotas are sized for its node; move the sandbox by changing `outer.target` and re-planning.

## Bring-up (Tier 3, once)

1. Complete [`vm-template-workflow.md`](vm-template-workflow.md) for the outer target through a promoted `pve-9` template.
2. Set `outer.network.address`, `outer.name`/`fqdn`, and `outer.vmid` in `agent-sandbox.yaml`, and add the DNS record.
3. `make sandbox-host-init`, then `make sandbox-host-plan`; review, then `make sandbox-host-apply`.
4. `make sandbox-host-key`; verify it, then add the printed line to the configuration's `metadata/config/private/ssh/known_hosts`.
5. `make sandbox-host-converge` (first run, as `outer.bootstrap_user`). This also pins the inner CA as `metadata/config/private/proxmox/ca/sandbox.pem` and creates the `agent@pve` token. If `SANDBOX_TOKEN_SECRET` is set, the token gets that secret and the converge checks that the host's API accepts it. Otherwise the new secret is written to `secrets/runtime/proxmox-tokens/`; store it as `SANDBOX_TOKEN_SECRET`.
6. `make template-build TEMPLATE_TARGET=sandbox`, then test and promote the inner templates.
7. `make sandbox-baseline` to snapshot the converged host, with its [base](technical-specification.md#base-configuration), as `clean-baseline` (`SANDBOX_ARGS=--replace` retakes it).

## Daily use (Tier 2)

A sandbox test runs from start to end through these targets, without a confirmation. From the host, put `scripts/toolbox` in front of each, and give each its own command instead of chaining them in a shell wrapper.

```bash
make sandbox-up SANDBOX_ARGS='web --ttl 4'          # creates sbx-web, ready to use; optional --image/--cores/--memory/--disk
make sandbox-converge SANDBOX_ARGS='sbx-web converge-base.yml'          # with --check first
make sandbox-exec SANDBOX_ARGS='sbx-web -- sudo ss -ltnp | head'                     # the guest's shell reads all of it
make sandbox-exec SANDBOX_ARGS='sbx-web --script .sandbox/probe.sh -- one two'       # a script file, with arguments
make sandbox-copy SANDBOX_ARGS='sbx-web push tests/data.ldif /tmp/data.ldif'
make sandbox-copy SANDBOX_ARGS='sbx-web pull /etc/os-release'                        # into .sandbox/sbx-web/
make sandbox-down SANDBOX_ARGS='web'
```

- **`sandbox-up`** removes expired guests, creates the guest, waits until SSH works with the pinned host key and cloud-init is done, and writes the SSH config. If the guest does not become ready it stays, so that it can be looked at; remove it with `sandbox-down`.
- **`sandbox-down`** destroys the guest only if this worktree created it. Guests carry an `owner-<worktree>` tag, and `sandbox-list` shows it.
- **`sandbox-exec`** runs one command or one script file. Use a script file for anything longer than a simple command, and for any text that contains `ssh`, `scp` or `ansible` followed by a space: confirmation rules match the command's text, wherever those words are.
  - Keep scratch scripts in `.sandbox/` (gitignored). The toolbox sees only the repository, so a file in a system temp folder does not work.
  - `scripts/sandbox exec` returns the guest's exit code. Make turns every failure into exit code 2 and prints the guest's (`exit 7`). 124 means a timeout (`--timeout`, 900 seconds by default) and 255 usually a failed connection.
- **Limits.** The CLI refuses VMIDs outside `inner.vmid_range`, TTLs above `ttl.max_hours`, and anything over the quotas.

`sandbox-exec`, `sandbox-copy` and `sandbox-converge` refuse names other than `sbx-*`, guests missing from the generated SSH config, and addresses outside `inner.nat.cidr` or equal to its gateway. For `exec` and `copy`:

- every SSH setting comes from the repository configuration, host keys stay pinned, forwarding is off, and no option can be passed to SSH;
- only files of this checkout can be sent, never `.env`, `secrets/`, keys, Terraform state or Git data;
- files from a guest are untrusted and land only in `.sandbox/<guest>/`.

The single steps remain for guests that need them:

```bash
make sandbox-list
make sandbox-create SANDBOX_ARGS='web --ttl 8'      # create without waiting
make sandbox-ssh-config                             # rewrite the SSH config for every running guest
make sandbox-extend SANDBOX_ARGS='6000 --hours 24'
make sandbox-destroy SANDBOX_ARGS='6000'            # any sandbox guest, by VMID: check the owner first
make sandbox-gc                                     # destroys expired or untagged guests
```

`sandbox-converge` runs one playbook from `orchestration/ansible/playbooks/` against one guest. Besides the refusals above, it refuses playbook paths and extra variables that name `ansible_*` or load a file. The guest joins the groups in the playbook's `hosts:` patterns (`--group` overrides), and host keys stay strictly checked.

## Reset and rebuild

- **Reset** (operator): `make sandbox-reset` rolls the sandbox host back to `clean-baseline` and starts it. All guests and inner state are lost.
- **Rebuild:** [below](#rebuild-the-sandbox-host).

### Lifetime and idle shutdown

The [rules](technical-specification.md#sandbox-host-rules) in practice:

- `make sandbox-list` shows the host's age first. From day 25 it warns, and from day 30 `sandbox-up` refuses until the host is rebuilt.
- The host shuts itself down after 60 minutes without use. The next command that needs it starts it, which takes a minute or two. `sandbox-list` never starts it.
- `sandbox-exec`, `sandbox-copy` and `sandbox-converge` don't start it either: no guest runs on a host that is off, because every guest's time was over.
- Expired guests are removed just before the shutdown.
- **Why is it still up?** As `agent-ro`, `journalctl -u grumpylab-sandbox-idle -n 5` on the host shows the reasons.

**How it avoids stopping under someone's hands.** The check closes the SSH and API ports to new connections, waits a moment, and looks again. A command that got in before is seen, and the host stays up. A command that comes later is refused, waits until the host is off, and starts it again.

### Weekly updates

The host has no automatic updates. A [weekly test](runbooks/test-proxmox-patches.md) updates it, checks it, and records the versions for the real nodes.

### Rebuild the sandbox host

A full rebuild takes about an hour, most of it for the templates. It approves no command.

A rebuild replaces the VM with a new clone of the `current` `pve-9` template. All guests, inner templates and snapshots are lost. It is also the way back when a [patch test](runbooks/test-proxmox-patches.md#when-it-fails) broke the host.

**Before you start:** the agent key in use must be listed in the configuration's `agent-access.yaml`. One command runs all steps. Run it on the operator's workstation, in the checkout that has the keys and the Terraform state, and not in the toolbox:

```bash
make sandbox-host-rebuild
```

| Step | What it does | Who |
|---|---|---|
| `check` | No guest has time left; the firewall is as configured | Agent |
| `plan` | Shows the plan. It must replace the VM and its four firewall resources, and nothing else | Agent |
| `apply` | Terraform shows the plan again, waits for `yes`, and replaces them | **Operator** |
| `firewall` | Compares the new VM's firewall with the configuration | Agent |
| `host-key` | Pins the new SSH host key, read through the outer node's API and not from the network | Agent |
| `converge` | Forgets the old inner CA, then converges as the first login and pins the new one. `agent-rw` gets [standing sudo](access-specification.md#standing-sudo). The new host's token gets the stored `SANDBOX_TOKEN_SECRET`, so no new token file is written | Agent |
| `token` | Only if the converge wrote a new token file, because `SANDBOX_TOKEN_SECRET` wasn't set. A file left from an earlier run stops the rebuild before the converge: puts the new token in `.env` and Secrets Manager (asks for the Bitwarden write token), then deletes its file. Otherwise skipped | **Operator** |
| `boundary` | Tries from the new host: the internet answers; the hypervisors, jump hosts and gateway don't | Agent |
| `templates` | Builds, tests and promotes the inner templates | Agent |
| `baseline` | Takes the snapshot that a reset goes back to | Agent |
| `guest` | Creates a guest, runs a command on it, and removes it | Agent |

- **In the operator's terminal** it runs everything, and asks for the step's name before each operator step.
- **Run by an agent** it stops at each operator step, prints the commands, and says how to go on.
- **After a failure** it prints how to go on from that step, for example `make sandbox-host-rebuild SANDBOX_REBUILD_FROM=converge`. If the old host is too broken for `check`, make sure that nobody has a guest there and start from `plan`.
- **The four firewall resources** are replaced together with the VM because Proxmox VE deletes a VM's firewall rules with the VM. For a moment there are no rules, as at the first bring-up. No guest can be created until they are back.

**Afterwards,** commit the two pinned files in a pull request: `metadata/config/private/ssh/known_hosts` and `metadata/config/private/proxmox/ca/sandbox.pem`. Until it is merged, other worktrees refuse the new host. If the `token` step ran, the toolbox still holds the old token, so recreate it when no session needs it:

```bash
make bootstrap-recreate
```

## Token rotation

Each identity's token is listed in the configuration's `metadata/config/private/proxmox-access.yaml`. To rotate one, delete the token on its node (`pveum user token remove <user> grumpylab`), re-run the bootstrap or converge playbook to create a new one, store the new secret under the same `secret_env`, and delete the file in `secrets/runtime/proxmox-tokens/`. The sandbox host's converge gives a new token the stored secret, so to rotate `SANDBOX_TOKEN_SECRET`, converge with `make sandbox-host-converge SANDBOX_NEW_TOKEN=1`.
