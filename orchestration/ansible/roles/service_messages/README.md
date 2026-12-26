# `service_messages` role

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-26

Tells root by mail when a service that runs by a timer fails, and once more when it works again. The rule is in the [technical specification](../../../../docs/technical-specification.md#mail).

| Variable | Default | Meaning |
|---|---|---|
| `service_messages_units` | `[]` | The services, without `.service` |

A service's own playbook applies the role with its unit's name:

```yaml
- role: service_messages
  service_messages_units: [playbook-runner-image]
```

- **One message for each outage.** Further failures send nothing; the next good run sends one message and ends it. `/var/lib/service-messages/<unit>` is there as long as the service fails, with the time.
- **The mail goes to `root`,** through the host's own mail program. Where the host has a [mail relay](../mail_relay/README.md), root's mail goes on from there; without one it stays on the host. If the mail program refuses the message, the next failure tries again.
- **It names the host and the service, never what the service said.** The command to read that is in the mail.
- **For a service that ends by itself.** One that runs all the time counts as working only when it is stopped.
- It needs systemd 249 or newer, for `OnSuccess`.
