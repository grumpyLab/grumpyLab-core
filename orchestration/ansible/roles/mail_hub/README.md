# `mail_hub` role

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-25

The lab's one way out for mail: exim in a container takes mail from the lab's hosts and hands it to an outside provider. The rules are in the [technical specification](../../../../docs/technical-specification.md#mail); the playbooks are `converge-mail-hub.yml` and `validate-mail-hub.yml`. The hosts' side is the role [`mail_relay`](../mail_relay/README.md).

**Status:** tried in the sandbox with an invented provider. It has not run on a real host or with a real provider.

| Variable | Default | Meaning |
|---|---|---|
| `mail_hub_name`, `mail_hub_listen`, `mail_hub_port` | `""`, `[]`, `8025` | The hub's full name, and the host's addresses and port where it takes mail |
| `mail_hub_senders` | `[]` | The addresses of the hosts that may send |
| `mail_hub_recipients` | `[]` | The only addresses it sends to. Empty: it sends nothing out |
| `mail_hub_return_address` | `""` | Where a failed mail goes |
| `mail_hub_provider`, `mail_hub_provider_port` | `""`, `587` | The provider's server, by the name on its certificate |
| `mail_hub_provider_user`, `mail_hub_provider_password` | `""` | The login, written only into `/etc/mail-hub/login`, readable for the hub alone |

## The image

exim comes from a small project, [`exim-relay`](https://github.com/devture/exim-relay), pinned by digest: only Alpine, exim and a small init, and it runs without root. All settings are ours.

**If that project ends,** an image of our own with a distribution's exim takes its place. Besides `mail_hub_image`, only `mail_hub_settings_path` and `mail_hub_command` depend on it.

**The account:** the hub doesn't run as the image's account, whose number belongs to another service on many hosts. The role creates the system account `mail-hub` on the host, without a login; the distribution chooses its number. The role refuses an account of that name that isn't the hub's. If `/var/lib/mail-hub` holds files of another number, after a restored backup or a new account, the role stops the hub, hands the whole folder to the account and starts the hub again.

## When mail doesn't arrive

1. `make ansible-validate-mail-hub` says how much mail waits, and fails if a failed mail could not be reported.
2. The journal has the reason: `journalctl -u mail-hub`, on the hub's host.
3. Once the cause is gone, waiting mail goes out by itself within the next hours. To send all of it now, also what was set aside, run as root on the hub's host: `podman exec mail-hub exim -qff`
