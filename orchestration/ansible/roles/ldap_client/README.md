# `ldap_client` role

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2027-01-01

Personal directory logins on an ordinary host: sssd over LDAPS, local accounts first, and sudo for one directory group. The rules are in the [technical specification](../../../../docs/specifications/technical-specification.md#ldap-clients); the playbooks are `converge-ldap-client.yml` and `validate-ldap-client.yml`.

It refuses a directory server or an agent host, by inventory group (`ldap_client_refused_groups`) and by what is on the host (slapd, or the agent host's status settings).

At the end it asks the directory alone for the number of each local account and group from `ldap_client_min_id` up, and stops when another name has it. sssd already runs then, so the host has its logins; the run says which number to change.

| Variable | Default | Meaning |
|---|---|---|
| `ldap_client_uris` | `[]` | The directory's `ldaps://` URIs, in order |
| `ldap_client_base_dn` | `""` | The directory's base; people under `ou=People`, groups under `ou=Groups` |
| `ldap_client_bind_dn` | `""` | The shared bind account, inside the base |
| `ldap_client_bind_password` | `""` | Its password; written only into `/etc/sssd/sssd.conf` (`0640`, root:root) |
| `ldap_client_ca_file` | the system's CAs | What the server's certificate must chain to |
| `ldap_client_login_groups` | `[]` | Directory groups whose members may log in here (`simple_allow_groups`); empty denies every directory login. Local accounts are never affected |
| `ldap_client_admin_group` | `""` | The directory group whose members get sudo; empty for nobody |
| `ldap_client_min_id`, `ldap_client_max_id` | `65536`, `99999` | The only IDs taken from the directory; the first comes from `identity_client.min_id` |
| `ldap_client_cache_credentials` | `true` | A person who logged in before can log in while the directory is down |
| `ldap_client_nss_databases` | `passwd`, `group`, `shadow` | The databases that read `files` first and `sss` last |
| `ldap_client_refused_groups` | `identity_servers`, `agent_hosts` | Inventory groups the role refuses |

The playbooks fill the first six from the configuration's `directory.yaml` (`ldap`, `identity_server.bind_dn`, and `identity_client`) and the environment, or, on a sandbox guest, from the sandbox server's throwaway CA and passwords.
