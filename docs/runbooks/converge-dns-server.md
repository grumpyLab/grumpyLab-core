# Converge the Private DNS Server

**Status:** Active runbook  
**Intended path:** `docs/runbooks/converge-dns-server.md`  
**Last updated:** 2026-12-14  
**Audience:** Operators, agents  
**Scope:** Provisioning, converging, and validating the private authoritative DNS on the foundation VMs (in the [example lab](../example-lab.yaml), `infra01` primary on `node02`, `infra02` secondary on `node03`); cutting over to RFC2136, rotating its key, and rolling back

The VMs are listed in the configuration's `hosts/infra/infra-vms.yaml` and configured from its `metadata/config/private/dns-server.yaml` by the [`bind9_server`](../../orchestration/ansible/roles/bind9_server/README.md) role. The DNS change workflow itself (validate, plan, apply) is in [`services/dns/README.md`](../../services/dns/README.md); tiers are in [`technical-specification.md`](../technical-specification.md#access-tiers).

## How it fits together

- Each VM hosts several roles, as the older servers (`old-dns-a`, `old-dns-b`) do; the `roles` list in `hosts/infra/infra-vms.yaml` decides its part. A `dns-primary` VM (`infra01`) is primary for each zone in `dns-server.yaml` (in the example lab `lab.example.net`); a `dns-secondary` VM (`infra02`) transfers every zone from the primaries. The `ldap` role has its own playbook ([LDAP runbook](converge-identity-server.md)).
- Service names come from the roles: the DNS VMs, primaries first, are `ns1`, `ns2`, … as A records (NS records may not point at a CNAME), and the `ldap` VMs are `ldap<NN>`, numbered from `01`, as CNAMEs. `python3 scripts/dns_server_config.py --names` prints them. They enter the zone at the cut-over, not before.
- Nothing changes what the older servers serve: they stay authoritative until the operator moves DNS to grumpyLab, at the cut-over (section 4).
- Reverse zones (`reverse_zones` in `dns-server.yaml`: in the example lab one per segment, such as `192.0.2.0/24`) are built from the forward zone's A records and seeded the same way. A PTR names the host rather than an alias that shares its address; `ptr_names` overrides that per address, for example to give `ns1`–`ns3` for the name-server addresses. Until the cut-over, changed A records reach them only by re-seeding.
- On the first converge the zone file is **seeded** from its octoDNS YAML. From then on named owns the file: records change only through octoDNS RFC2136 updates signed with the TSIG key (`INTERNAL_DNS_KEY_*`), never by editing the file or re-running the seed.
- On a primary, transfers are allowed to localhost, the TSIG key, and the secondaries' addresses, which are also sent NOTIFY. A secondary accepts NOTIFY only from the primaries and takes no updates. Recursion is off unless the profile turns it on.
- The firewall (`ufw`) allows SSH, and port 53 (TCP and UDP) from the profile's `query_sources` and from the other servers' addresses only. Port-53 rules for sources or peers that were removed are deleted on the next converge.

## 1. Before the first converge

1. Settle the `DECIDE` and `DISCOVER` values in `dns-server.yaml` and `hosts/infra/infra-vms.yaml` (including the VM names, `name_confirmed`); `make config-validate` lists what is still pending. The production converge and validate refuse to run while a DNS VM's address, the SOA RNAME, or the recursion or forwarders setting is empty (`forwarders: []` is a set value: no forwarders).
2. Provision the VMs (Tier 3): the private root plans each VM in `hosts/infra/infra-vms.yaml` that is listed in `enabled_vms` in its `vms.tf`. Run `make tf-plan-private`, review, `make tf-apply-private`. Uncomment the `dns_servers` group in `metadata/inventory/private/hosts.yml`.
3. Pin each SSH host key: `make pve-host-key HOST_KEY_ARGS='<fqdn> --write'`.
4. Create the TSIG key (operator): `make env-set ENV_SET_ARGS='tsig-key'` generates it, sets `INTERNAL_DNS_KEY_NAME`, `INTERNAL_DNS_KEY_SECRET` and `INTERNAL_DNS_KEY_ALGORITHM` in `.env`, and pushes the secret to Secrets Manager ([`secrets/README.md`](../../secrets/README.md#changing-env)). `INTERNAL_DNS_HOST` and `INTERNAL_DNS_PORT` are needed only for the cut-over (section 4). The playbooks read these from the environment: run them in the toolbox, or export them on the host.

## 2. Converge (Tier 3)

```bash
make dns-server-converge ANSIBLE_CHECK=1     # review the diff
make dns-server-converge
make dns-server-converge                     # must report changed=0
```

On the first build, converge and validate the primary before the secondary, which waits for its first zone transfer. `DNS_LIMIT=<name>` limits `dns-server-converge` and `ansible-validate-dns` to one VM, for example `DNS_LIMIT=infra01`. `--limit` does not work here: it applies before the playbooks add the VMs.

On a fresh VM, check mode previews the baseline only. The firewall and BIND roles end after their package step and print `NOT PREVIEWED` with what is missing; the run must still end with `failed=0`. To see the rest first, run the playbook on a [sandbox guest](#sandbox-tier-2). Tags narrow a run: `baseline`, `firewall`, `dns`.

## 3. Validate

```bash
make ansible-validate-dns
```

On the server: `named` is running and enabled, `named-checkconf -z` passes, each zone's SOA names the configured primary, a zone transfer to localhost serves every record in the octoDNS source, and recursion is refused when it is off. From each host in `validate_clients`: the SOA and the `validate_names` records over UDP and TCP, matching the source, and the same recursion check. On each secondary, every zone's SOA serial must match each primary's. The checks change nothing; they use `become` on the servers to read the key and check the configuration.

With recursion on, both also resolve each of `validate_outside_names` and require an answer at the first try, and check that `validate_broken_dnssec_name` is refused by DNSSEC validation. A failure lists the names that resolved later and those that never did. If some resolve later, named is probably running out of queries while its cache is cold: see [Recursion without IPv6](../../orchestration/ansible/roles/bind9_server/README.md#recursion-without-ipv6). Names still cached prove less, and a reload keeps the cache, so to test a change to the resolver settings, clear it first with `rndc flush` on the server (Tier 3 in production).

Then check that agents can log in. It needs no admin login, and must print `PASS` with the system logs readable:

```bash
scripts/agent-login-check infra01.lab.example.net
```

## 4. Cut over octoDNS to RFC2136 (Tier 3)

Before the cut-over: the RFC2136 provider package is installed, the reverse zones are seeded, and whatever else the older servers serve (LDAP, DHCP) has moved.

1. In the configuration's `services/dns/config.yaml`, uncomment the `internal_rfc2136` provider and change the private zone's target (`lab.example.net.` in the example lab) from `private_yaml` to `internal_rfc2136`.
2. `make dns-plan`: the server was seeded from the same YAML, so the plan should show **no changes**. Any change is drift between the seed and the source: resolve it before applying.
3. `make dns-apply`, then `make ansible-validate-dns`.
4. Point the derived service names (`ns<N>` and `ldap<NN>`; `scripts/dns_server_config.py --names`) at the new VMs in the zone, and move clients and NS delegation to them, when the operator moves DNS to grumpyLab.

## 5. Change records

Edit the zone's file under `services/dns/zones/` (`lab.example.net.yaml` in the example lab), then `make config-validate`, `make dns-plan`, review, `make dns-apply` (Tier 3), and resolve the changed names against the primary.

## 6. Rotate the RFC2136 key

1. Generate and store a new secret (operator): `make env-set ENV_SET_ARGS='tsig-key --replace'`, which updates `.env` and Secrets Manager; refresh the toolbox environment.
2. `make dns-server-converge`: the role rewrites the key file and reloads named. The old secret stops working at once; octoDNS uses the new one from the environment.
3. `make dns-plan` must succeed (the provider reads the zone with the key) and show no changes.

The role holds one update key. For an overlap window, give the new key a new `INTERNAL_DNS_KEY_NAME` and run steps 2 and 3 back to back.

## 7. Roll back

- **Records:** restore the previous zone YAML from Git, `make dns-plan`, and apply once the diff is a clean revert.
- **octoDNS target:** revert the cut-over commit so the private zone targets `private_yaml` again. The server keeps the records it last received.
- **Server:** point clients and NS back at the older servers (if they still serve the zone). To re-seed the primary from the YAML, stop named, remove `/var/lib/bind/db.<zone>` and its `.jnl`, and converge again.

## Sandbox (Tier 2)

The same playbooks run against sandbox guests through `make sandbox-converge`, which uses the `sandbox` profile (query sources from the nested NAT subnet, a TSIG key generated on the primary guest). Each run names the infra VM the guest stands in for, whose `roles` it takes, and its peers' NAT addresses: `-e infra_vm=… -e dns_server_peers=…`; without them a guest is a lone primary. Guests are named `sbx-dns-*` and destroyed after the test.

From a git worktree, run these in the toolbox; Make finds the operator `.env` and the agent keys in the main checkout. For check mode, add `--check`: on a fresh guest it previews the baseline only, and after the first converge it must report `changed=0`.

```bash
make sandbox-create SANDBOX_ARGS='dns-p --ttl 4'
make sandbox-create SANDBOX_ARGS='dns-s --ttl 4'
make sandbox-ssh-config                                                         # note both NAT addresses
P='-e infra_vm=infra01 -e dns_server_peers=<sbx-dns-s address>'
S='-e infra_vm=infra02 -e dns_server_peers=<sbx-dns-p address>'
make sandbox-converge SANDBOX_ARGS="sbx-dns-p converge-dns-server.yml --group dns_servers $P"
make sandbox-converge SANDBOX_ARGS="sbx-dns-s converge-dns-server.yml --group dns_servers $S"      # waits for the first transfer
make sandbox-converge SANDBOX_ARGS="sbx-dns-p converge-dns-server.yml --group dns_servers $P"      # changed=0
make sandbox-converge SANDBOX_ARGS="sbx-dns-s converge-dns-server.yml --group dns_servers $S"      # changed=0
make sandbox-converge SANDBOX_ARGS="sbx-dns-p validate-dns-server.yml --group dns_servers $P"
make sandbox-converge SANDBOX_ARGS="sbx-dns-s validate-dns-server.yml --group dns_servers $S"
make sandbox-converge SANDBOX_ARGS='sbx-dns-s validate-dns-server.yml --group dns_clients -e dns_server_validate_address=<sbx-dns-p address>'
make sandbox-list
make sandbox-destroy SANDBOX_ARGS='<VMID>'                                     # each guest
```

On the sandbox primary, validation also applies and removes a TSIG-signed RFC2136 update and checks that an unsigned one is refused. Those checks write to the zone, so they never run against production. The secondary's serial check runs after them, so it also shows that NOTIFY carried the update to the secondary.
