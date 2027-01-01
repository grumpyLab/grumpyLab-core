# Converge the Private DNS Server

**Kind:** runbook  
**Audience:** Operator  
**Last updated:** 2027-01-01  
**Status:** Active runbook  
**Scope:** Provisioning, converging, and validating the private authoritative DNS on the foundation VMs (in the [example lab](../example-lab.yaml), `infra01` primary on `node02`, `infra02` secondary on `node03`); cutting over to RFC2136, rotating its key, signing the zone transfers, and rolling back

How the servers work, what the converge refuses, and what the validation checks: [technical specification, private DNS servers](../specifications/technical-specification.md#private-dns-servers). Changing records has its own runbook, [Change a DNS zone](./change-a-dns-zone.md); tiers are in the [access specification](../specifications/access-specification.md#access-tiers).

## 1. Before the first converge

1. Settle the `DECIDE` and `DISCOVER` values in `dns-server.yaml` and `hosts/infra/infra-vms.yaml`, including the VM names (`name_confirmed`). `make config-validate` lists what is still pending.
2. Provision the VMs (Tier 3): the private root plans each VM in `hosts/infra/infra-vms.yaml` that is listed in `enabled_vms` in its `vms.tf`. Run `make tf-plan-private`, review, `make tf-apply-private`. Uncomment the `dns_servers` group in `metadata/inventory/private/hosts.yml`.
3. Pin each SSH host key: `make pve-host-key HOST_KEY_ARGS='<fqdn> --write'`, then `make pins-pr`, and merge that pull request before the converge. After a rebuild the VM has a new key: `scripts/toolbox make host-key-repin REPIN_HOST=<fqdn>` reads it through the guest agent and opens a held PR that pins it; compare its fingerprint with the VM's console, then merge it. On an agent host the guard may ask the operator first: the step is the operator's.
4. **The update key.** Set `update_key` in `dns-server.yaml`, for example `{generate: true, name: grumpylab-update, algorithm: hmac-sha256}`. The primary makes the key at its first converge and keeps it; nothing goes into `.env` or Secrets Manager ([rules](../specifications/access-specification.md#the-dns-update-key)).

   An installation that has the key in `.env` from before: give `update_key` the name and algorithm it uses now, and the converge keeps the primary's key as it is. If they differ from the key on the primary, it stops before it changes named's configuration.

## 2. Converge (Tier 3)

On the first build, the primary first: converge and validate it, then the secondary, whose converge waits for its first zone transfer from the primary. `LIMIT=infra01` limits a run to one VM.

```bash
make dns-server-converge ANSIBLE_CHECK=1     # review the diff
make dns-server-converge
make dns-server-converge                     # must report changed=0
```

On a fresh VM, check mode shows `NOT PREVIEWED` for the firewall and BIND, and must still end with `failed=0`.

## 3. Validate

```bash
make validate SERVICE=dns
```

If recursion is on and some outside names resolve only later, see [Recursion without IPv6](../../orchestration/ansible/roles/bind9_server/README.md#recursion-without-ipv6). To test a change to the resolver settings, run `rndc flush` on the server first (Tier 3).

Then check that agents can log in. It must print `PASS` with the system logs readable:

```bash
scripts/agent-login-check infra01.lab.example.net
```

## 4. Cut over octoDNS to RFC2136 (Tier 3)

Before the cut-over: the RFC2136 provider package is installed, the reverse zones are seeded, and any other service the old servers provide has moved.

1. In the configuration's `services/dns/config.yaml`, uncomment the `internal_rfc2136` provider, with `key_name` and `key_algorithm` as in `dns-server.yaml` and `key_secret: env/INTERNAL_DNS_KEY_SECRET`, which `scripts/octodns` fills from the primary. Then change the private zone's target (`lab.example.net.` in the example lab) from `private_yaml` to `internal_rfc2136`.
2. `make dns-plan`: the server was seeded from the same YAML, so the plan should show **no changes**. Any change is drift between the seed and the source: resolve it before applying.
3. If a plan had changes that are right, `make dns-apply DNS_CHECKSUM=<the plan's checksum>`. Then `make dns-serials WAIT=30`: every DNS server has the change within 30 seconds, the outside secondaries too. Then `make validate SERVICE=dns`.
4. Point the derived service names (`ns<N>` and `ldap<NN>`; `scripts/dns_server_config.py --names`) at the new VMs in the zone, and move clients and NS delegation to them.

## 5. Change records

The steps are in [Change a DNS zone](./change-a-dns-zone.md#change-records).

## 6. Rotate the RFC2136 key

In a terminal, with no `make dns-apply` running (Tier 3):

```bash
scripts/toolbox make dns-key-rotate ANSIBLE_CHECK=1   # reaches the primary, changes nothing
scripts/toolbox make dns-key-rotate                   # asks you to type a word
```

On the primary, it makes a new key, reloads named, and checks that the new key works and the old one is refused. Good: `ROTATED: the new key works, the old one is refused`. If a step fails or it is interrupted, it puts the old key back.

- **What notices it:** only an octoDNS run in those seconds; repeat it. Lookups and zone transfers don't use the key, and the next octoDNS run reads the new one.
- **If the primary went down in the middle,** run it again: it first makes named take the key that is in the file.

## 7. Sign the zone transfers

Once this is on, a secondary gets the zones only with a key; its address alone no longer counts ([rules](../specifications/access-specification.md#the-dns-transfer-key)). Outside secondaries aren't affected.

**Turn it on (Tier 3), in one run over all DNS VMs:** without `LIMIT`. The primary's step comes first, and all of them switch within seconds.

1. In `dns-server.yaml`, set `transfer_key` in the production profile: `{name: grumpylab-transfer, algorithm: hmac-sha256}`. It holds no secret: the primary makes the key.
2. Preview, then converge:

   ```bash
   make dns-server-converge ANSIBLE_CHECK=1
   make dns-server-converge
   ```

   The preview says `NOT PREVIEWED` for the secondary's key, because the primary has none yet.
3. **Check 1, in the converge itself:** each secondary waits until its zones are as new as the primary's, and then transfers one with the key. The output must not say `NOT COMPARED`. Without this you wouldn't notice a secondary that is behind: it looks for changes by itself only once an hour (`refresh`), and until then everything seems fine.
4. **Check 2:** `make validate SERVICE=dns`. It transfers each zone with the key, and checks that the primary refuses it without. A secondary whose transfers fail goes on answering with its old copy for 14 days (`expire`) and only then stops, so lookups that work prove nothing.
5. `make dns-server-converge` again must report `changed=0`.

**If the run stops halfway,** lookups go on: a secondary keeps answering with the copy it has, for up to 14 days. But it gets no changes, so change no records until it is settled. Correct the cause and run it again over all: the converge also reloads a named that hasn't read its new files yet. If it stops with "refuses a transfer" or "doesn't get the newest zone", the message names the primary to look at.

**If converging the primary doesn't help,** however often, reload named there (Tier 3): `sudo rndc reload`. That happens when its clock was set back after named's last look at its files: a file that changed since then seems older than that look, so the converge doesn't reload. Without a transfer key nothing reports it: the converge passes, and the server goes on with its old settings.

**If the primary is down,** the secondaries can still be converged. The run then says `KEY KEPT` or `NOT COMPARED`: nobody has checked the transfers, so converge all once more when the primary is back.

**One VM at a time** works too, the primary first. Then a secondary gets no changes until its own converge, so keep the time between them short. A secondary before the primary stops with "Converge the primary first", before it changes named's configuration.

**After a rebuild of the primary** it has a new key: run the converge over all DNS VMs, not only the primary. The same goes for replacing the key: remove `/etc/bind/keys/transfer.key` on the primary, then converge all.

**Take it back:** remove `transfer_key` from `dns-server.yaml` and converge all DNS VMs in one run, then validate. Transfers are limited by address again. The key files stay behind, unused.

## 8. Stop signing the zones

This takes a good day for zones that were signed longer than a few hours, and two if there is a DS record. Most of it is waiting. All of it is Tier 3. `<zone>` is each zone of `dns-server.yaml`, reverse zones included; the `rndc` commands run on the primary unless a step says otherwise.

1. **Remove the trust first:** every DS record in a parent zone, and every trust anchor in a resolver. Skip this step if there never was any. Before you go on, ask each of the parent zone's name servers. Every one must print nothing:

   ```bash
   dig +short <parent zone> NS
   dig @<name server> +short <zone> DS
   ```

   An error can print nothing too: without `+short` the answer must say `status: NOERROR`. Only when all of them have dropped the record does the wait start: until it is out of all caches, which is its TTL (often a day). A resolver that still has it refuses the whole zone once the signatures are gone.
2. **Take the signatures away.** Set `dnssec_policy: insecure` in the production profile of `dns-server.yaml`, converge, and look at a zone:

   ```bash
   make dns-server-converge
   sudo rndc dnssec -status <zone>
   ```

   A zone that was signed for days is still signed, and shows this for its key. `goal: hidden` means that named wants to take the key out, and `ds: unretentive` that it waits for word about the DS record:

   ```text
   key: <id> (ECDSAP256SHA256), CSK
     published:      yes - since …
     Rollover is due since …
     - goal:           hidden
     - dnskey:         omnipresent
     - ds:             unretentive
   ```

   A zone that was signed only for a short time says `published: no` and `Key has been removed from the zone`: it is unsigned already, and needs no step 3.
3. **Tell named that there is no DS record, for each zone,** also if there never was one. Until then a zone stays signed, without an end and without a message. `<id>` is the number after `key:` of the key whose `published` says `yes`:

   ```bash
   sudo rndc dnssec -checkds -key <id> withdrawn <zone>
   ```

   It answers `KSK <id>: Marked DS as withdrawn since …`, and named's log gives the time of the `next key event`, 25 hours later.
4. **Wait 25 hours.** named takes the keys and signatures out by itself: a day for old DS records, and an hour for safety. Then `rndc dnssec -status` says `published: no`, `Key has been removed from the zone`, and `ds: hidden`, and every zone must be unsigned, on the primary and on each secondary. Both commands must print nothing:

   ```bash
   dig @<server> +short <zone> DNSKEY
   dig @<server> +dnssec +short <zone> SOA | grep "SOA "
   ```

5. **Move the keys out** of named's key folder, the role's `bind9_server_dnssec_key_dir`. The converge refuses the next step while they are there. This is for Debian; on a RedHat-family host the folder is `/var/named/dynamic/keys`:

   ```bash
   sudo install -d -m 0700 /root/old-dnssec-keys
   sudo sh -c 'mv /var/lib/bind/keys/K* /root/old-dnssec-keys/'
   ```

   Do the same with their copy on the first secondary, in `/var/lib/grumpylab-dnssec-keys`. While it is there, a zone that is signed again later has to use the old keys.
6. **Switch it off:** set `dnssec_policy: none`, and converge.
7. **Fetch every zone again on each secondary.** With `none` the primary goes back to the lower serial of its own unsigned file, so a secondary would keep its copy and take no more changes. The converge names such a zone with `SERIAL TOO HIGH`:

   ```bash
   sudo rndc retransfer <zone>
   ```

   An outside secondary needs the same, in its own way.
8. **Check:** `make validate SERVICE=dns` passes. It compares the serials of all DNS VMs. `make dns-serials` compares those of the outside secondaries too.

**Changed your mind?** Before step 6, a zone that is unsigned already can be signed again: set `default` and converge. It gets a new key, so a DS record or trust anchor from before no longer fits. Going back during the 25 hours, while a zone is still signed, has not been tried.

## 9. Sign the zones, and rebuild a primary that signs

The primary's signing keys have their only copy on the first secondary ([rules](../specifications/technical-specification.md#dnssec-signing-keys)).

### Turn signing on (Tier 3)

**In one run over all DNS VMs,** without `LIMIT`, and with the secondary converged and running before: the primary asks it for kept keys first, makes its own, and hands them over in the same run. Its steps come before the secondary's.

1. Set `dnssec_policy: default` in the production profile of `dns-server.yaml`, preview, then converge:

   ```bash
   make dns-server-converge ANSIBLE_CHECK=1
   make dns-server-converge
   ```

2. **In the first real converge, look at this.** The hand-over between two machines was tested only in local plays, not between two real hosts:
   - The run ends with `failed=0` and says neither `SIGNING KEYS NOT COPIED` nor `NO COPY OF THE SIGNING KEYS`.
   - The task `Write them on the secondary` ran against the secondary (`primary -> secondary`), and shows no key, only that its output is hidden.
   - On the secondary, `sudo ls -l /var/lib/grumpylab-dnssec-keys` lists three files for each zone, all `-rw------- root root`.
3. `make validate SERVICE=dns` passes. It checks that each zone has a whole key, and that both servers have the same ones.
4. `make dns-server-converge` again reports `changed=0`.

Only after that may a DS record or trust anchor be published.

After `rndc dnssec -checkds published`, named writes the key's `.private` file again, with the date. The validation then says `SIGNING KEY WITHOUT A COPY` until the next converge.

### Rebuild the primary (Tier 3)

**If no DNS server answers at that moment** and `api_url` names the nodes, Terraform and the tools can't find them. First one line per node goes into the workstation's hosts file ([the commands](../specifications/access-specification.md#nodes-without-dns)).

Its keys come back from the first secondary, so **keep that secondary running** until the primary's converge has ended.

1. **Before the rebuild,** `make validate SERVICE=dns` must pass: it checks that the copy has every key.
2. Rebuild the primary, and converge all DNS VMs in one run. The output says `SIGNING KEYS COME BACK` and names them.
3. `make validate SERVICE=dns` again. DS records and trust anchors stay as they are.

| It stops with | What to do |
|---|---|
| `has no signing keys for …, and … can't be reached` | Bring the secondary up and converge again |
| `has signing keys for …, but not those that … keeps` | The primary made new ones. If a DS record or trust anchor exists, the kept ones are right: do what the message says |
| `BROKEN SIGNING KEY` | A key file on the primary is empty or cut off; the copy was left alone. Do what the message says, and the good one comes back |
| `ANOTHER SIGNING KEY UNDER THE SAME NAME` | Compare the public halves (`.key`) on both servers with the DS record or trust anchor, and move the wrong key's files away |
| `the copy on …, is no good` | Look for the keys in a backup of either machine, and put them into the primary's key folder or the copy |

**If both servers are lost,** look for the keys in a backup of one of the two machines first. Without them, make new ones.

### After new signing keys

`make dns-server-converge DNS_NEW_SIGNING_KEYS=1` lets named make new keys. Give it on the command line of this one run; set in the environment, it stops the converge.

1. **Note the zones** that the run names under `NEW SIGNING KEYS`.
2. **Replace every DS record and trust anchor** for them, before any resolver validates again.
3. **If the secondary was down,** bring it up and converge again. Has it still got the old keys, the converge stops with `but not those that … keeps`, and step 4 comes first.
4. **Move the old keys out of the copy.** A rebuilt primary would otherwise get both back, and named would begin to retire one of them. On the primary, list the keys that are right; on the first secondary, move every other one away, with all three files:

   ```bash
   sudo ls /var/lib/bind/keys                       # on the primary: the keys that stay
   sudo ls /var/lib/grumpylab-dnssec-keys           # on the secondary: more than those?
   sudo install -d -m 700 /root/old-dnssec-keys
   sudo sh -c 'mv /var/lib/grumpylab-dnssec-keys/K<zone>.+013+<old number>.* /root/old-dnssec-keys/'
   ```

5. `make dns-server-converge` and `make validate SERVICE=dns`: neither may say `OLD SIGNING KEYS IN THE COPY` any more.
6. Delete `/root/old-dnssec-keys` once nothing trusts the old keys.

## 10. Roll back

- **Records:** [undo the change](./change-a-dns-zone.md#undo-a-change).
- **octoDNS target:** revert the cut-over commit so the private zone targets `private_yaml` again. The server keeps the records it last received.
- **Server:** point clients and NS back at the older servers (if they still serve the zone). To re-seed the primary from the YAML, stop named, remove `/var/lib/bind/db.<zone>` and its `.jnl`, and converge again.

To try a change first, an agent runs it on sandbox guests ([specification](../specifications/technical-specification.md#private-dns-servers)).
