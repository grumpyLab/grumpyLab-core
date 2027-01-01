# `openldap_server` role

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2026-12-31

> See [`docs/runbooks/converge-identity-server.md`](../../../../docs/runbooks/converge-identity-server.md) for the operator flow.

Converge one server of a pair that replicates both ways, on a Debian-family host that may also run BIND. It never touches `named`.

**The certificate comes from outside the role.** In production, `cert_get_put` writes the certificate with its chain and the key to `/etc/ldap/tls/`, and restarts slapd. Until it has run once, the role fills the gap with a self-signed pair: slapd runs, but no client or peer trusts it. Later runs leave the files alone and only check that they fit each other.

In check mode on a host without OpenLDAP, the role ends after the package step and says what was not previewed.

## Design

The reference is an earlier multi-master OpenLDAP setup. What differs, and why:

| Reference (an earlier setup) | This role | Why |
|---|---|---|
| Replicates `cn=config` too | Ansible owns `cn=config` on each server; only the data replicates | Two owners would undo each other. A bad setting would also reach both servers at once, while Ansible converges one at a time and puts the old configuration back if slapd does not start. |
| StartTLS between the servers, by name | LDAPS between the servers, by name, with the names in `/etc/hosts` | Public certificates name no private address. With the names in `/etc/hosts` (and in cloud-init's template of it), replication works while DNS, which the same VMs serve, is down. The certificate is always checked (`tls_reqcert=demand`). |
| `retry="5 5 300 5"` | `retry="5 12 60 +"` | The reference gives up for good after about 25 minutes without the other server. |
| Anonymous bind off | Also no reads without a bind, and no password accepted without encryption | `bind_anon` alone still answers a client that does not bind at all. |
| Administrator's password in `cn=config` | Only on its directory entry | Ansible does not need it. Root on the host manages the data through the local socket. |
| The client bind account may change its own password | It may not, and cannot read its own hash | All clients share it, so one of them could lock out the rest (found in the sandbox, 2026-12-12). The administrator changes it. |
| `ldap-git-backup`, from cron | Own script and systemd timer, one `slapcat` export per commit | The package keeps entries that were deleted, so a restore would bring them back (found in the sandbox, 2026-12-11). Debian 13's cloud image has no cron. |

Kept: syncrepl for the data in both directions, a read-only replication account, a separate client bind account, and the indexes (plus `entryCSN` and `entryUUID`, which syncrepl searches).

## On the host

| Path | What |
|---|---|
| `/etc/ldap/grumpylab/config.ldif` | The whole `cn=config`, from `templates/config.ldif.j2`. Holds the replication password: root only, and never in Ansible's output. |
| `/etc/ldap/tls/` | `server.crt` (certificate and chain) and `server.key` (`root:openldap`, `0640`), from `cert_get_put` |
| `/var/backups/ldap` | Daily exports in a local Git repository. They hold password hashes: root only, no remote. |
| `grumpylab-ldap-config` | Rebuilds `cn=config` when the file changed; restores the old one if slapd does not start |
| `grumpylab-ldap-load` | Loads an export or a backup, or empties the directory so that it copies the other server's. With `--note ENTRIES PEOPLE [SUM]` it leaves `/var/lib/grumpylab-ldap-bring-up.json`, by which [`make identity-bring-up`](../../../../docs/runbooks/converge-identity-server.md#a-new-directory) knows its own unfinished run |
| `grumpylab-ldap-compare` | Compares two exports; names entries and attributes, never values |
| `grumpylab-ldap-backup` | Runs daily from its timer |

The firewall is not this role's job: [`converge-identity-server.yml`](../../playbooks/converge-identity-server.yml) passes the rules for ports 389 and 636 to [`ufw_firewall`](../ufw_firewall/README.md). All values come from `metadata/config/private/ldap/directory.yaml` through the playbook; the variables are in [`defaults/main.yml`](defaults/main.yml).
