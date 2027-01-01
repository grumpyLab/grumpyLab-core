# Agent Sandbox

**Kind:** runbook  
**Audience:** Operator  
**Last updated:** 2027-01-01  
**Status:** Active runbook  
**Scope:** The operator's steps for the agent sandbox host: bring it up, rebuild it, and rotate its tokens; and how to reset it

What the sandbox is, its rules, and <a id="daily-use-tier-2"></a>how agents use it every day: [technical specification, Agent sandbox](../specifications/technical-specification.md#agent-sandbox). The decision is ADR-008 in the [architecture specification](../specifications/architecture-specification.md#architectural-decision-summary). Every value comes from the configuration's `metadata/config/private/agent-sandbox.yaml`. Tiers are in the [access specification](../specifications/access-specification.md#access-tiers).

## Bring-up (Tier 3, once)

1. Complete [`vm-template-workflow.md`](vm-template-workflow.md) for the outer target, through a promoted `pve-9` template.
2. Set `outer.network.address`, `outer.name`/`fqdn`, and `outer.vmid` in `agent-sandbox.yaml`, and add the DNS record.
3. `make sandbox-host-init`, then `make sandbox-host-plan`. Read the plan, then `make sandbox-host-apply`.
4. `make sandbox-host-key`. Verify the key, then add the printed line to the configuration's `metadata/config/private/ssh/known_hosts` in a pull request, and merge it before step 5.
5. `make sandbox-host-converge` (first run, as `outer.bootstrap_user`). It also pins the inner CA as `metadata/config/private/proxmox/ca/sandbox.pem` and creates the `agent@pve` token:
   - if `SANDBOX_TOKEN_SECRET` is set, the token gets that secret, and the converge checks that the host's API accepts it;
   - otherwise the new secret is in the configuration's `secrets/runtime/proxmox-tokens/`. Store it as `SANDBOX_TOKEN_SECRET`.
6. `make template-build TEMPLATE_TARGET=sandbox`, then test and promote the inner templates.
7. `make sandbox-baseline` takes the snapshot `clean-baseline` of the converged host (`SANDBOX_ARGS=--replace` retakes it).

To move the sandbox to another node, change `outer.target` and plan again.

## Reset and rebuild

An agent may do the reset too, with standing approval ([Tier 2](../specifications/access-specification.md#the-sandbox-host)). `make sandbox-reset` first looks for other sessions' guests, and refuses while one has time left or when the host can't be asked; for a broken host, `SANDBOX_ARGS=--host-broken` goes past that, and needs the operator's yes each time. Then it rolls the host back to `clean-baseline` and starts it. All guests and everything done inside since the snapshot are lost, also the updates that a patch test installed: have the [patch test](../specifications/technical-specification.md#patch-test) run again.

Rebuild it instead when it is 30 days old, when it no longer converges cleanly, or when a patch test broke it.

### Rebuild the sandbox host

It takes about an hour, most of it for the templates. What each step does, and which ones are yours: [the rebuild's steps](../specifications/technical-specification.md#sandbox-rebuild).

1. **Check that the agent key in use** is listed in the configuration's `agent-access.yaml`.
2. **Start it** on your workstation, in the checkout that has the keys and the Terraform state, and not in the toolbox:

   ```bash
   make sandbox-host-rebuild
   ```

3. **At `apply`,** type the step's name, read the plan, and answer `yes` only if it replaces the VM and its four firewall resources and nothing else.
4. **At `token`,** if it isn't skipped, type the step's name. It asks for the Bitwarden write token.
5. **Commit the two pinned files** in a pull request: `metadata/config/private/ssh/known_hosts` and `metadata/config/private/proxmox/ca/sandbox.pem`.
6. **If the `token` step ran,** each agent host has the old token until its next daily fetch. To give it the new one at once, as root on the agent host: `systemctl restart grumpylab-agent-secrets.service`. The toolbox keeps no token, so it needs nothing.

**If a step fails,** the command prints how to go on from there, for example `make sandbox-host-rebuild SANDBOX_REBUILD_FROM=converge`. If the old host is too broken for `check`, make sure that nobody has a guest there and start from `plan`.

## Token rotation

Each identity's token is listed in the configuration's `metadata/config/private/proxmox-access.yaml`.

1. Delete the token on its node: `pveum user token remove <user> grumpylab`.
2. Run the bootstrap or converge playbook again. It creates a new one. For the sandbox host's own token use `make sandbox-host-converge SANDBOX_NEW_TOKEN=1`: without that setting the new token gets the stored secret again.
3. Store the new secret under the same `secret_env`.
4. Delete its file in the configuration's `secrets/runtime/proxmox-tokens/`.
