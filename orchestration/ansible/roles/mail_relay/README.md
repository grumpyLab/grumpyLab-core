# `mail_relay` role

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2026-12-25

A host's own mail program, which hands everything to the lab's mail hub: the mail of cron, at, the package updates, and the host's containers. The rules are in the [technical specification](../../../../docs/specifications/technical-specification.md#mail); the playbook is `converge-mail-relay.yml`, and the settings are in the configuration's `mail.yaml`. The other end is the role [`mail_hub`](../mail_hub/README.md).

**Status:** tried in the sandbox on Debian, Rocky, and Proxmox VE. It has not run on a real host.

**The program** depends on the host: exim4 on Debian, which is Debian's own; postfix on Proxmox VE, which comes with it; and postfix on Rocky, by the operator's choice.

| Variable | Default | Meaning |
|---|---|---|
| `mail_relay_hub`, `mail_relay_hub_port` | `""`, `8025` | The hub's full name and port. Without a name the role stops |
| `mail_relay_hostname` | the host's full name | The senders' domain, `root@<this name>` |
| `mail_relay_root_to` | `""` | Where root's mail goes; empty keeps it on the host |
| `mail_relay_container_addresses`, `mail_relay_container_networks` | `[]` | The host's addresses in its containers' networks, and those networks |
| `mail_relay_program` | by host | `exim4` or `postfix` |

- **Who may use it:** only the host itself and its containers. It listens on `127.0.0.1` and on the container addresses, on no other.
- **It offers no encryption** to the host's own programs and containers. The certificate would be one that nobody trusts, and a program that checks it, as Gatus does, would send nothing.
- **When the hub is down,** the mail waits on the host and is tried again.
- **A firewall that is on** gets a rule for the named container network. The playbook adds only that rule and never turns a firewall on; if one comes later, run the playbook again.
- **Between the host and the hub the mail isn't encrypted,** and there is no login on this way: the hub knows a host by its address only. So every program and every container on the host can send through it, to the hub's recipients.
