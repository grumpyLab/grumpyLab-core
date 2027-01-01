# `proxmox_access` role

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2027-01-01

> See [`docs/specifications/access-specification.md`](../../../../docs/specifications/access-specification.md#proxmox-api-identities) for the identity model.

Apply one target's section of `metadata/config/private/proxmox-access.yaml` on a Proxmox node with `pveum`, `pvesh`, and `pvesm`: custom roles, pools, users, privilege-separated tokens, ACLs (granted to both user and token), storage content types, snippets, and datacenter firewall options. It is additive: nothing outside the configuration is removed. Every run first reads the node's state and prints the exact plan (roles, pools, users, tokens, ACLs, storage content, firewall options); the change tasks act only on that plan, so `--check` shows what an apply would do. Only custom roles that the node's ACLs use are created. Users are normally `name@pve`; a `name@pam` user (the Tier 1 `agent-ro@pam`) is a PVE entry for an existing Linux account, so the role first checks that the account exists and stops if it does not. Before enabling the datacenter firewall it lists guests whose own firewall option is on and stops unless `proxmox_access_allow_guest_firewalls=true`.

A snippet's `src` names a file of the core by its path there; `make config-validate` and `make config-check` refuse one that doesn't exist.

New token secrets are written only to the controller (`proxmox_access_token_dir`, mode `0600`, `no_log`). The operator stores them in Secrets Manager under each identity's `secret_env` name and deletes the files.

With `proxmox_access_stored_secrets: true`, each of the target's tokens whose `secret_env` is set in the controller's environment gets that secret, whether this run created it or not: a run that failed half-way is repaired by the next. No file is written for it, and an older file for it is removed. Proxmox has no command to set a token's secret, so [`files/set-token-secret.py`](files/set-token-secret.py) changes the token's line in `/etc/pve/priv/token.cfg`, reading the secret from standard input, and then checks that the local API accepts it. The sandbox host's converge uses it, so a rebuilt host keeps the stored `SANDBOX_TOKEN_SECRET`.

The firewall step turns the node (host) firewall off and sets permissive datacenter policies before enabling the datacenter firewall, so only VM-level rules take effect and hypervisor access does not change.

Used by [`bootstrap-proxmox-access.yml`](../../playbooks/bootstrap-proxmox-access.yml) (outer nodes) and [`converge-sandbox-host.yml`](../../playbooks/converge-sandbox-host.yml) (nested sandbox).

## Directory logins

[`tasks/ldap-realm.yml`](tasks/ldap-realm.yml) gives the members of one directory group a login on the node ([rules](../../../../docs/specifications/technical-specification.md#directory-logins-on-proxmox)). It is not part of the role's main tasks: [`set-proxmox-ldap-realm.yml`](../../playbooks/set-proxmox-ldap-realm.yml) runs it alone, with `proxmox_access_realm` and `proxmox_access_realm_password`.

- [`files/ldap-group.pl`](files/ldap-group.pl) reads the group's members over LDAPS, on the node, with the Perl library that Proxmox itself uses for LDAP.
- [`files/ldap-realm.py`](files/ldap-realm.py) compares them and the realm with the node, and makes the changes. Both get the password on standard input.
- **Unlike the rest of the role it also takes something away:** the group and the login of whoever left the directory group, and any other role of the group on `/`. What else was set by hand it leaves alone and names: a login switched off, a right of the group on another path, a login that nobody in the group has.
- The bind password is in `/etc/pve/priv/realm/<realm>.pw`, where Proxmox keeps it itself.
