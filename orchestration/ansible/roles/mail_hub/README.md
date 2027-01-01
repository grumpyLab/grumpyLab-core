# `mail_hub` role

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2026-12-29

The lab's one way out for mail: exim in a container takes mail from the lab's hosts and hands it to an outside provider. The rules are in the [technical specification](../../../../docs/specifications/technical-specification.md#mail); the playbooks are `converge-mail-hub.yml` and `validate-mail-hub.yml`. The hosts' side is the role [`mail_relay`](../mail_relay/README.md).

**Status:** tried in the sandbox with an invented provider. It has not run on a real host or with a real provider.

| Variable | Default | Meaning |
|---|---|---|
| `mail_hub_uid`, `mail_hub_folder` | `0`, `""` | The account's number and the folder in the pod layout. The playbook reads both from the host's own layout |
| `mail_hub_name`, `mail_hub_listen`, `mail_hub_port` | `""`, `[]`, `8025` | The hub's full name, and the host's addresses and port where it takes mail |
| `mail_hub_senders` | `[]` | The addresses of the hosts that may send |
| `mail_hub_recipients` | `[]` | The only addresses it sends to. Empty: it sends nothing out |
| `mail_hub_return_address` | `""` | Where a failed mail goes |
| `mail_hub_provider`, `mail_hub_provider_port` | `""`, `587` | The provider's server, by the name on its certificate |
| `mail_hub_provider_user`, `mail_hub_provider_password` | `""` | The login, written only into `secrets/login`, root's, which the hub can read and not change |

## The image

exim comes from a small project, [`exim-relay`](https://github.com/devture/exim-relay), pinned by digest: only Alpine, exim, and a small init, and it runs without root. All settings are ours.

**If that project ends,** an image of our own with a distribution's exim takes its place. Besides `mail_hub_image`, only `mail_hub_settings_path` and `mail_hub_command` depend on it.

**The account:** the hub doesn't run as the image's account, whose number belongs to another service on many hosts. It runs as the account `mail-hub`, without a login, with the number of its entry in `podman_pod_services`. The role refuses an account of that name that isn't the hub's.

## Its files

They are in the [pod layout](../pod_layout/README.md), all on the host's own disk: exim's settings in `config/`, the provider's login in `secrets/`, the waiting mail in `data/`. That role makes the folders, so `make podman-converge` comes first. The entry:

```yaml
  - name: mail-hub
    host: app01               # the one host of the inventory group mail_hub
    uid: 70501
    dns_name: mail01.lab.example.net
    parts: [config, secrets, data]
    local: {config: {reason: runs-without-nas}, data: {reason: runs-without-nas}}
    host_files: {/etc/ssl/certs: it checks the provider's certificate against the host's CAs}
```

**From an installation before the layout** (`/etc/mail-hub` and `/var/lib/mail-hub`), each step Tier 3, the moves first with `ANSIBLE_CHECK=1`:

1. `make podman-converge` makes the folders. The hub goes on in the old place.
2. `make pod-move-in SERVICE=mail-hub` stops it and copies its files, the waiting mail among them. Meanwhile the hosts keep their own mail and try again.
3. `make mail-hub-converge` starts it in the new place. Before step 2 it stops and names that command.
4. `make validate SERVICE=mail-hub` says how much mail waits. Then `make pod-remove-old SERVICE=mail-hub` deletes the old folders.

**The way back,** until step 4: `make pod-move-back SERVICE=mail-hub`. It takes today's waiting mail along in place of the old copy, and today's login, but exim's settings as they were. **Never start the hub on an old copy of the waiting mail:** what has gone out since would go out once more.

## When mail doesn't arrive

1. `make validate SERVICE=mail-hub` says how much mail waits, and fails if a failed mail could not be reported.
2. The journal has the reason: `journalctl -u mail-hub`, on the hub's host.
3. Once the cause is gone, waiting mail goes out by itself within the next hours. To send all of it now, also what was set aside, run as root on the hub's host: `podman exec mail-hub exim -qff`
