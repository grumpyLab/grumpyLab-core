# `bind9_server` role

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-27

> See [`docs/runbooks/converge-dns-server.md`](../../../../docs/runbooks/converge-dns-server.md) for the operator flow and the [technical specification](../../../../docs/technical-specification.md#dns) for the octoDNS workflow.

Converge a private authoritative BIND 9 server on a Debian- or RedHat-family host ([differences](#debian-and-redhat)):

- installs BIND and its tools;
- writes `named.conf.options`: an allow-query ACL from the query sources plus localhost, authoritative only unless recursion is on (then recursion and the cache are open to the same ACL only, with optional forwarders; the role refuses recursion for any query source outside RFC 1918, so it is never an open resolver), no version or host name disclosure;
- writes `named.conf.local`. With `bind9_server_role: primary` (the default), each zone is `primary`: RFC2136 updates are allowed only with the TSIG update key, and transfers only to that key, localhost, `bind9_server_secondaries` and `bind9_server_outside_secondaries`, which are also sent NOTIFY (the outside ones from `bind9_server_outside_notify_source`, when it is set). With `bind9_server_role: secondary`, each zone is `secondary`, transferred from `bind9_server_primaries` into named's cache directory; NOTIFY is accepted only from those primaries, there is no update key, transfers go only to localhost and `bind9_server_outside_secondaries`, which are also sent NOTIFY (both roles answer their queries, whatever the query sources), and the role waits for each zone's first transfer, then until each zone is as new as its primary's;
- with `bind9_server_transfer_key`, signs transfers and NOTIFY between a primary and its own secondaries: the primary makes the key, each secondary gets a copy from `bind9_server_transfer_key_from`, and the address alone no longer counts ([rules](../../../../docs/access-specification.md#the-dns-transfer-key));
- with `generate: true`, makes the update key when the host has none and keeps the one it has; it stops when that one has another name or algorithm. `files/grumpylab-dns-key-rotate` replaces it. A key given as `secret` is written from the controller (`no_log`; old settings only);
- seeds each zone file once from its octoDNS YAML (`force: false`, checked with `named-checkzone`), with a serial above what the secondaries, outside ones included, still serve; afterwards named owns the file and records change through octoDNS RFC2136 updates;
- with `bind9_server_dnssec_policy` set on a primary, signs each zone inline with that built-in policy ([DNSSEC keys](#dnssec-keys));
- runs `named-checkconf -z` before named reloads, then enables and starts `named`.

In check mode on a host without BIND, the role ends after the package step and says what was not previewed.

## Debian and RedHat

| | Debian family | RedHat family |
|---|---|---|
| Packages | `bind9`, `bind9-utils`, `bind9-dnsutils` | `bind9.18`, `bind9.18-utils` (the family's plain `bind` is 9.16) |
| named runs as | `bind` | `named` |
| Configuration and keys | `/etc/bind` | `/etc/named`, with `/etc/bind` as a link to it, so that octoDNS and the key rotation find the key under one path |
| Zones, transferred zones | `/var/lib/bind`, `/var/cache/bind` | `/var/named/dynamic`, `/var/named/slaves`: SELinux lets named write only there |
| Recursion over IPv4 only | `query-source-v6 none` | `OPTIONS="-4"` in `/etc/sysconfig/named`, because BIND 9.18 doesn't know that setting |
| DNSSEC algorithms | BIND's own | The host's crypto policy decides |
| Firewall, from the playbook | [`ufw_firewall`](../ufw_firewall/README.md) | [`firewalld_firewall`](../firewalld_firewall/README.md) |

[`service_addresses`](../service_addresses/README.md) works with netplan only, so a RedHat-family server can't carry a service address yet.

## DNSSEC keys

`bind9_server_dnssec_policy: default` gives each zone one combined signing key (CSK, ECDSAP256SHA256) that does not expire, with NSEC. named makes the keys itself in `bind9_server_dnssec_key_dir` (`/var/lib/bind/keys`, `bind:bind`, mode 0750) and keeps the signed copy as `db.<zone>.signed` beside the unsigned file, so RFC2136 updates and the seed stay as they were. Secondaries need no keys: they transfer the signed zone.

**Their only copy** is on the secondary that `bind9_server_dnssec_copy_on` names, in `bind9_server_dnssec_copy_dir`, for root only ([rules](../../../../docs/technical-specification.md#dnssec-signing-keys)):

- **`tasks/dnssec-copy.yml`** hands the key files over at the end of each converge of the primary. Keys that named has taken away on the primary stay in the copy.
- **`tasks/dnssec-restore.yml`** brings them back to a primary that has none for a zone, before the zones are declared. The private half is written last, so a run that was cut off begins again.
- **`tasks/dnssec-check.yml`** is the validation's part: a whole key for each zone, the same ones in the copy, and no others there.
- **All three begin with `tasks/dnssec-look.yml`,** which reads both sides and stops at a file that is empty, cut off, or another key than the kept one of its name (`filter_plugins/dnssec_keys.py`). Only names come out of it.
- **`library/dnssec_key_file.py`** writes a key file, because Ansible's `copy` first puts what it writes into temporary files, on the controller and in the login's home on the host, and a killed run leaves them there. The module gets the key through the connection's standard input, which needs `pipelining` in `ansible.cfg`; it writes only in the key's own folder.
- **It stops** instead of letting named make new keys beside kept ones, or while the secondary can't be asked. `bind9_server_dnssec_new_keys: true` for one run lets named make them; then every DS record or trust anchor for the zones must be replaced, and until that is done, validators refuse the zones. [What to do after it](../../../../docs/runbooks/converge-dns-server.md#after-new-signing-keys).

When signing may be stopped is in the [technical specification](../../../../docs/technical-specification.md#private-dns-servers).

## Recursion without IPv6

With recursion on, the role writes `query-source-v6 none;` ([on RedHat](#debian-and-redhat) named's option `-4`) unless `bind9_server_query_ipv6` is true, so named asks other name servers over IPv4 only. Set the variable to true only on a host with working IPv6 to the internet, and set `ufw_firewall_ipv6` to true with it: while that is false (the [`ufw_firewall`](../ufw_firewall/README.md) default, which the DNS servers use), ufw drops all outgoing IPv6 except loopback. It does not affect AAAA records, which clients can still look up.

Without it, named on a host that cannot send IPv6 still tries the IPv6 addresses of name servers, and each failed attempt counts against `max-recursion-queries` (50 per name in Debian 13's BIND 9.20). While the cache is cold, some first lookups then run out and return SERVFAIL, and the same name resolves a few seconds later. The role leaves that limit at its default, because IPv4 alone stays within it.

- Evidence: a Debian 13 container without an IPv6 route (BIND 9.20.30, 2026-12-11), 20 public names after each cold start, first lookups only:

  | Setting | Failed |
  |---|---|
  | Defaults (limit 50) | 23 of 60 |
  | `max-recursion-queries 100` | 7 of 60 |
  | `max-recursion-queries 1000` and `max-query-count 2000` | 0 of 40 |
  | `query-source-v6 none`, limit 50 | 0 of 120 |

- It needs BIND 9.20.5 or later ([release notes](https://bind9.readthedocs.io/en/v9.20.5/notes.html)); on an older one `named-checkconf` fails and the run stops before named loads the file. ISC names it as the configuration equivalent of `named -4` ([bind-users, 2025-11-20](https://lists.isc.org/pipermail/bind-users/2025-November/110323.html)) and advises against the older `server ::/0 { bogus yes; };` ([AA-00206](https://kb.isc.org/docs/aa-00206)).

## Cache limit

With recursion on, the role writes `max-cache-size` from `bind9_server_max_cache_size`, `512m` by default. Without it, named may fill its cache to 90% of the host's memory ([BIND 9.20 manual](https://bind9.readthedocs.io/en/v9.20.26/reference.html#namedconf-statement-max-cache-size)), about 1.8 GiB of a 2 GiB VM such as the foundation VMs, which are also to run LDAP.

- At the limit, named drops the least recently used records early; lookups still work, but more of them go out to other name servers.
- The limit is per view. The role defines no views, so named has one cache for clients. It covers the cache only, not the rest of named's memory, such as zones and client handling.
- The manual calls limits of 100 MB or lower unreliable, so don't go that low.
- Evidence: BIND 9.20.30 in a Debian 13 container with 1.9 GiB (2026-12-12 UTC). named's log gives its default as 1749 MB. After 250,000 synthetic answers of about 1 KB for each view, named used 371 MiB without a limit, 115 MiB with `110m`, and 215 MiB with `110m` and two views. It accepts this role's options with `512m`; a cache that large was not filled.

The firewall is not this role's job: [`converge-dns-server.yml`](../../playbooks/converge-dns-server.yml) passes TCP/UDP 53 rules for the same query sources to the [family's firewall role](#debian-and-redhat).

All values come from `metadata/config/private/dns-server.yaml` through the playbook; see [`defaults/main.yml`](defaults/main.yml) for the variables. Unsupported record types (anything outside `bind9_server_record_types`) and hosts of another OS family fail the converge.
