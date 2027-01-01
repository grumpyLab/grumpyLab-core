# `service_messages` role

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2026-12-26

Tells root by mail when a service that runs by a timer fails, and once more when it works again. The rule is in the [technical specification](../../../../docs/specifications/technical-specification.md#mail).

| Variable | Default | Meaning |
|---|---|---|
| `service_messages_units` | `[]` | The services, without `.service` |
| `service_messages_pause_hours` | `12` | How long another outage of the same service is only counted |

A service's own playbook applies the role with its unit's name:

```yaml
- role: service_messages
  service_messages_units: [playbook-runner-image]
```

- **One message for each outage.** Further failures send nothing; the next good run sends one message and ends it. `/var/lib/service-messages/<unit>` is there as long as the service fails, with the time.
- **A pause after each outage.** A service that fails and works in turn would send two messages each time. In the first twelve hours after an outage has ended, further failures are only counted, in the journal and in `/var/lib/service-messages/<unit>:quiet`. The first failure after that sends a message, which says how often it failed meanwhile. So a service that broke for good within those hours is reported at its first failure after them.
- **When the note can't be written,** because the folder is damaged or the disk is full, one message says so and there are no others until it can, or until a restart of the host. The journal says it each time. A missing folder is made again.
- **The mail goes to `root`,** through the host's own mail program. Where the host has a [mail relay](../mail_relay/README.md), root's mail goes on from there; without one it stays on the host. If the mail program refuses the message, the next failure tries again.
- **It names the host and the service, never what the service said.** The command to read that is in the mail.
- **For a service that ends by itself.** One that runs all the time counts as working only when it is stopped.
- It needs systemd 249 or newer, for `OnSuccess`.
