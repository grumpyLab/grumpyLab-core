# Converge the Private DNS Server

**Kind:** runbook  
**Audience:** Operator  
**Last updated:** 2026-12-15  
**Status:** Active runbook  
**Scope:** Provisioning, converging, and validating the private authoritative DNS on the foundation VMs (in the [example lab](../example-lab.yaml), `infra01` primary on `node02`, `infra02` secondary on `node03`); cutting over to RFC2136, rotating its key, and rolling back

How the servers work, what the converge refuses and what the validation checks: [technical specification, private DNS servers](../technical-specification.md#private-dns-servers). The DNS change workflow itself (validate, plan, apply) is in [`services/dns/README.md`](../../services/dns/README.md); tiers are in the [technical specification](../technical-specification.md#access-tiers).

## 1. Before the first converge

1. Settle the `DECIDE` and `DISCOVER` values in `dns-server.yaml` and `hosts/infra/infra-vms.yaml`, including the VM names (`name_confirmed`). `make config-validate` lists what is still pending.
2. Provision the VMs (Tier 3): the private root plans each VM in `hosts/infra/infra-vms.yaml` that is listed in `enabled_vms` in its `vms.tf`. Run `make tf-plan-private`, review, `make tf-apply-private`. Uncomment the `dns_servers` group in `metadata/inventory/private/hosts.yml`.
3. Pin each SSH host key: `make pve-host-key HOST_KEY_ARGS='<fqdn> --write'`. After a rebuild the VM has a new key: on the host (not in the toolbox), `make host-key-repin REPIN_HOST=<fqdn>` reads it through the guest agent and opens a held PR that pins it; compare its fingerprint with the VM's console, then merge it. On an agent host the guard may ask the operator first: the step is the operator's.
4. Create the TSIG key: `make env-set ENV_SET_ARGS='tsig-key'` generates it, sets `INTERNAL_DNS_KEY_NAME`, `INTERNAL_DNS_KEY_SECRET` and `INTERNAL_DNS_KEY_ALGORITHM` in `.env`, and pushes the secret to Secrets Manager ([`secrets/README.md`](../../secrets/README.md#changing-env)). `INTERNAL_DNS_HOST` and `INTERNAL_DNS_PORT` are needed only for the cut-over (section 4). Run the playbooks in the toolbox, or export these on the host.

## 2. Converge (Tier 3)

On the first build, the primary first: converge and validate it, then the secondary, whose converge waits for its first zone transfer from the primary. `DNS_LIMIT=infra01` limits a run to one VM.

```bash
make dns-server-converge ANSIBLE_CHECK=1     # review the diff
make dns-server-converge
make dns-server-converge                     # must report changed=0
```

On a fresh VM, check mode shows `NOT PREVIEWED` for the firewall and BIND, and must still end with `failed=0`.

## 3. Validate

```bash
make ansible-validate-dns
```

If recursion is on and some outside names resolve only later, see [Recursion without IPv6](../../orchestration/ansible/roles/bind9_server/README.md#recursion-without-ipv6). To test a change to the resolver settings, run `rndc flush` on the server first (Tier 3).

Then check that agents can log in. It must print `PASS` with the system logs readable:

```bash
scripts/agent-login-check infra01.lab.example.net
```

## 4. Cut over octoDNS to RFC2136 (Tier 3)

Before the cut-over: the RFC2136 provider package is installed, the reverse zones are seeded, and any other service the old servers provide has moved.

1. In the configuration's `services/dns/config.yaml`, uncomment the `internal_rfc2136` provider and change the private zone's target (`lab.example.net.` in the example lab) from `private_yaml` to `internal_rfc2136`.
2. `make dns-plan`: the server was seeded from the same YAML, so the plan should show **no changes**. Any change is drift between the seed and the source: resolve it before applying.
3. `make dns-apply`, then `make ansible-validate-dns`.
4. Point the derived service names (`ns<N>` and `ldap<NN>`; `scripts/dns_server_config.py --names`) at the new VMs in the zone, and move clients and NS delegation to them.

## 5. Change records

Edit the zone's file under `services/dns/zones/` (`lab.example.net.yaml` in the example lab), then `make config-validate`, `make dns-plan`, review, `make dns-apply` (Tier 3), and resolve the changed names against the primary.

## 6. Rotate the RFC2136 key

1. Generate and store a new secret: `make env-set ENV_SET_ARGS='tsig-key --replace'`, which updates `.env` and Secrets Manager. Refresh the toolbox environment.
2. `make dns-server-converge`: the role rewrites the key file and reloads named. The old secret stops working at once.
3. `make dns-plan` must succeed (the provider reads the zone with the key) and show no changes.

For an overlap window, give the new key a new `INTERNAL_DNS_KEY_NAME` and run steps 2 and 3 back to back.

## 7. Roll back

- **Records:** restore the previous zone YAML from Git, `make dns-plan`, and apply once the diff is a clean revert.
- **octoDNS target:** revert the cut-over commit so the private zone targets `private_yaml` again. The server keeps the records it last received.
- **Server:** point clients and NS back at the older servers (if they still serve the zone). To re-seed the primary from the YAML, stop named, remove `/var/lib/bind/db.<zone>` and its `.jnl`, and converge again.

To try a change first, an agent runs it on sandbox guests ([specification](../technical-specification.md#private-dns-servers)).
