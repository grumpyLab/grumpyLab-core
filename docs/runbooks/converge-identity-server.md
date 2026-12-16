# Converge the LDAP Servers

**Kind:** runbook (in review)  
**Status:** Active runbook  
**Intended path:** `docs/runbooks/converge-identity-server.md`  
**Last updated:** 2026-12-14  
**Audience:** Operators, agents  
**Scope:** Converging, validating, restoring and rebuilding OpenLDAP on the foundation VMs (in the [example lab](../example-lab.yaml), `infra01` and `infra02`), and renewing its certificates

The servers are the VMs with the `ldap` role in the configuration's `hosts/infra/infra-vms.yaml`, configured from its `metadata/config/private/ldap/directory.yaml` by the [`openldap_server`](../../orchestration/ansible/roles/openldap_server/README.md) role. Moving a directory from older servers is an installation's own migration plan. Tiers are in [`technical-specification.md`](../technical-specification.md#access-tiers).

## How it fits together

- **Both servers hold the same directory and accept changes.** Each copies from the other over LDAPS. Clients list both, the first service name (`ldap<NN>` from `01`) first, so that changes go to one server while it is up.
- **Ansible owns the configuration, not the directory.** A converge never creates, changes or deletes an entry. People and groups change through LDAP.
- **Clients** use LDAPS on 636, or StartTLS on 389 while old clients need it, and share one bind account (`cn=service-bind` in the example lab; [rules](../access-specification.md#the-directory-ldap)). The DMZ is refused. Anonymous access is refused, and so is a password sent without encryption.
- **No login on the servers uses the directory.** They stay reachable with local accounts when LDAP is down; validation checks it.
- **BIND on the same VM is left alone.** The playbook applies the same baseline as [`converge-dns-server.yml`](converge-dns-server.md), and adds only its own firewall rules.

## 1. Before the first converge

1. Settle the `DECIDE` and `DISCOVER` values in `directory.yaml`; `make config-validate` lists what is pending, and the production converge refuses to run until they are set.
2. Check that `LDAP_READER_DN` and `LDAP_READER_PASSWORD` are set in the toolbox environment. The converge stops if the DN differs from `reader_dn` in `directory.yaml`.

## 2. Converge (Tier 3)

One server at a time, the first one (`infra01`) first:

```bash
make identity-server-converge LDAP_LIMIT=infra01 ANSIBLE_CHECK=1
make identity-server-converge LDAP_LIMIT=infra01
make identity-server-converge LDAP_LIMIT=infra01    # must report changed=0
```

- **A new server starts with a temporary certificate** that nothing trusts. Until the real one is there, the servers do not replicate.
- **A new server has no entries.** Until the directory is loaded, the daily backup fails: an empty directory is not backed up.
- **After the first converge of both servers,** in this order. Validation fails until all three are done:
  1. [Install the certificates](#5-certificates).
  2. Load the directory on the first server (`grumpylab-ldap-load`). The other copies it.
  3. Make a first backup on each server: `systemctl start grumpylab-ldap-backup` as root, or wait for 04:00.
- On a VM without OpenLDAP, check mode ends that role after its package step and prints `NOT PREVIEWED` with what is missing. The same goes for the firewall if `ufw` is missing. The run must still end with `failed=0`. To see the rest first, run the playbook on a [sandbox guest](#sandbox-tier-2).
- `--limit` does not work here; use `LDAP_LIMIT`. Without it, the servers are converged one after the other, and a failure stops the run before the second.
- The converge applies the base too. What check mode shows for the base roles is changed as well.
- Tags narrow a run: `baseline` (or one base role's name), `firewall`, `ldap`.

A converge that changes slapd's configuration restarts slapd: about a second, and up to 7 during a first converge. BIND is not restarted. If slapd does not start, the previous configuration is put back and the run fails.

## 3. Validate

```bash
make ansible-validate-identity
```

On each server: slapd runs; the certificate slapd sends is trusted by the system's CAs, covers the VM's name and every service name, and lasts at least `tls_min_days` more; LDAPS and StartTLS work; anonymous access and passwords without encryption are refused; both servers have the same `contextCSN` (the last change each has seen); the last backup is under 26 hours old; the host's own logins do not use the directory; and `named`, if present, still answers. Nothing is changed. Validate after both servers hold the directory: an empty one fails.

Then check that agents can log in. It needs no admin login, and must print `PASS` with the system logs readable:

```bash
scripts/agent-login-check infra01.lab.example.net
```

## 4. Restore or rebuild

Run the commands on the servers as root (Tier 3). Restoring one server alone does nothing: the other one still has the newer entries and sends them back.

**One server lost.** Rebuild the VM, converge DNS and then LDAP on it, and [install its certificate](#5-certificates). It starts empty and copies the directory from the other server, about 200 entries a second in the sandbox; validation passes once the copy is complete. To start over without a rebuild: `grumpylab-ldap-load --empty --replace`.

**Entries deleted or changed by mistake.** To go back to a backup on both servers:

1. On `infra02`: `systemctl stop slapd`
2. On `infra01`: choose a commit from `git -C /var/backups/ldap log`, then `grumpylab-ldap-load --backup <commit> --replace`
3. On `infra02`: `grumpylab-ldap-load --empty --replace`. It starts slapd and copies `infra01`.
4. `make ansible-validate-identity`

Every change since that backup is lost. The replaced database is kept in `/var/lib/ldap.replaced-<time>` on each server; delete it once the result is confirmed. It holds password hashes.

**Both servers lost.** Their backups are lost with them, unless a copy is kept off both servers, which an installation **MUST** have before it relies on them.

### Undo LDAP on a server that stays a DNS server

Run as root (Tier 3). Undo both servers, or the one left keeps trying to reach the other. BIND answers throughout.

**Switch it off.** This keeps everything, and the next LDAP converge turns it on again:

1. `systemctl disable --now grumpylab-ldap-backup.timer slapd`
2. `ufw status numbered`, then `ufw delete <number>` for each rule with the comment `LDAP (directory.yaml)`, the highest number first.

**Remove it** as well, only if LDAP is not coming back to this server:

1. Move `/var/lib/ldap/data.mdb` and `/var/backups/ldap` to a directory only root can read. They hold password hashes; delete them when nobody needs them.
2. `apt-get purge slapd ldap-utils`. It reports an error about the LDAP directory, because step 1 moved the data; that is harmless. Git and a few libraries stay.
3. Delete what the purge leaves:
   - `/etc/ldap` and `/var/backups/slapd-*`, which **hold the replication password**
   - `/var/lib/ldap`
   - `grumpylab-ldap-backup.service`, `grumpylab-ldap-backup.timer` and `slapd.service.d` in `/etc/systemd/system`, then `systemctl daemon-reload`
   - `/usr/local/sbin/grumpylab-ldap-*`
   - the block `grumpyLab LDAP servers` in `/etc/hosts` and `/etc/cloud/templates/hosts.debian.tmpl`
   - the account: `deluser --system openldap`
4. Take the `ldap` role off the VM in `hosts/infra/infra-vms.yaml`, or the next LDAP converge installs it again.

Afterwards run `make ansible-validate-dns`.

## 5. Certificates

Let's Encrypt signs them, through the [`cert_get_put`](https://github.com/grumpyLab/grumpyLab-ansible-cert_get_put) collection, with a DNS challenge at Cloudflare. Each server has its own certificate and key. Every name in them is public, in the certificate logs.

The LDAP part of the installation's certificate list, where the names must equal the VM's own name plus `tls_service_names` in `directory.yaml`:

```yaml
- name: infra01-ldap           # and the same for infra02
  names:
    - infra01.lab.example.net
    - ldap<NN>.lab.example.net   # one line for each of tls_service_names
  renew_before_days: 45        # earlier than tls_min_days, so validation fails only when renewal did
  targets:
    - hosts: [infra01]
      files:
        - {content: fullchain, path: /etc/ldap/tls/server.crt}
        - {content: key, path: /etc/ldap/tls/server.key, group: openldap, mode: "0640"}
      services:
        - {name: slapd, action: restart}
      tls_check: {port: 636}
```

- **Converge LDAP first.** The `openldap` group and a running slapd must exist.
- **Install on one server at a time.** slapd reads its certificate only at start, so it restarts, for about a second. `cert_get_put` puts the old files back if slapd does not start or does not send the new certificate.
- **LDAP does not need the internet or the host that runs `cert_get_put` to run.** Only getting a certificate does, and that can be a one-off run from any Podman host. A renewal that keeps failing leaves 45 days, and validation fails for the last 30.

## Sandbox (Tier 2)

The same playbooks run against sandbox guests through `make sandbox-converge`. They use the `sandbox` profile: a throwaway CA (a root and an intermediate, like a public one) and passwords, kept in a private temporary directory in the toolbox, and an invented directory of 600 people. `identity_server_seed=true` loads it on one guest; the other copies it.

```bash
make sandbox-create SANDBOX_ARGS='ldap-a --memory 2048 --ttl 4'
make sandbox-create SANDBOX_ARGS='ldap-b --memory 2048 --ttl 4'
make sandbox-ssh-config                                                # note both NAT addresses
A=sbx-ldap-a:<address of a>; B=sbx-ldap-b:<address of b>
G='--group identity_servers'
make sandbox-converge SANDBOX_ARGS="sbx-ldap-a converge-identity-server.yml $G -e identity_server_peer=$B -e identity_server_seed=true"
make sandbox-converge SANDBOX_ARGS="sbx-ldap-b converge-identity-server.yml $G -e identity_server_peer=$A"
make sandbox-converge SANDBOX_ARGS="sbx-ldap-a validate-identity-server.yml $G -e identity_server_peer=$B"
make sandbox-converge SANDBOX_ARGS="sbx-ldap-b validate-identity-server.yml --group identity_clients -e identity_server_peer=$A"
make sandbox-destroy SANDBOX_ARGS='<VMID>'                            # each guest
```

To test next to BIND, first converge the guests as [DNS servers](converge-dns-server.md#sandbox-tier-2). In the sandbox, validation also makes a backup, and adds and deletes an entry on each server to see it reach the other. From the client guest it shows that the bind account finds a person, gets no password hash, and cannot change anything, its own password included.
