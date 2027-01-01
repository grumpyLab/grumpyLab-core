# `lab_watcher` role

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2026-12-29

The page that shows which hosts and services of the lab fail: [Gatus](https://github.com/TwiN/gatus) in a container, with nginx and TLS in front. The rules are in the [technical specification](../../../../docs/specifications/technical-specification.md#lab-watcher); the playbooks are `converge-watcher.yml` and `validate-watcher.yml`, and the filters that make the checks are in `playbooks/filter_plugins/lab_watcher.py`.

| Variable | Default | Meaning |
|---|---|---|
| `lab_watcher_image` | Gatus, pinned by digest | Read the release notes before a new version |
| `lab_watcher_uid`, `lab_watcher_folder` | `0`, `""` | The account's number and the folder in the pod layout. The playbook reads both from the host's own layout |
| `lab_watcher_copy` | `""` | Where the database is copied every hour, `export/` on the share; empty where there is none |
| `lab_watcher_settings` | `{}` | Gatus' settings, from the filter `watcher_gatus`; no secret is in them |
| `lab_watcher_hosts` | `{}` | Name to address, so that certificates are checked by name without DNS |
| `lab_watcher_name`, `lab_watcher_port` | `""`, `443` | The page's full name and port |
| `lab_watcher_certificate` | `{}` | `chain` and `key`, two files that are already on the host; without them the role stops |
| `lab_watcher_page_from` | `[]` | The networks that may open the page, which has no login |
| `lab_watcher_metrics_from` | `[]` | The addresses that may read `/metrics`; empty for nobody |
| `lab_watcher_local_port` | `8087` | The port on `127.0.0.1` where Gatus listens; `watcher_gatus` writes the same port |

The page has two layers in front of it: nginx, and the host's firewall where that is on. The playbook adds only its own rules to the firewall and never turns it on. The container uses the host's network and listens on `127.0.0.1` only, because a network of its own needs packets forwarded, which our firewall role refuses by default.

The container runs as the account `lab-watcher`, without a login, with the number of its entry in `podman_pod_services`. The role refuses an account of that name that isn't the watcher's.

## Its files

They are in the [pod layout](../pod_layout/README.md): the settings in `config/`, the database in `data/`, both on the host's own disk. That role makes the folders with their owners, so `make podman-converge` comes first. The entry:

```yaml
  - name: lab-watcher
    host: app01               # the one host of the inventory group lab_watcher
    uid: 70500
    dns_name: watcher.lab.example.net
    parts: [config, data, export]
    local: {config: {reason: runs-without-nas}, data: {reason: runs-without-nas}}
    database: {part: data, copied_with: Python's sqlite3 backup}
```

**From an installation before the layout** (`/etc/lab-watcher` and `/var/lib/lab-watcher`), each step Tier 3, the moves first with `ANSIBLE_CHECK=1`:

1. `make podman-converge` makes the folders. The watcher goes on in the old place.
2. `make pod-move-in SERVICE=lab-watcher` stops it and copies its files. The account gets the entry's number.
3. `make watcher-converge` starts it in the new place. Before step 2 it stops and names that command.
4. The page shows the results from before. Then `make pod-remove-old SERVICE=lab-watcher` deletes the old folders.

**The way back,** until step 4: `make pod-move-back SERVICE=lab-watcher` brings the results since then to the old place, gives the account its old number and home, turns the hourly copy off, and starts the old unit. If another account has got the old number meanwhile, it refuses and names that one ([what then](../pod_layout/README.md#moving-an-installation-in)).

**The copy.** With a share, `lab-watcher-copy.timer` copies the running database every hour to `export/gatus.db`, and the converge makes the first one: with SQLite's own backup, checked, and in place only when it is whole. Without the share, or while the note names another host, there is no copy, the service fails, and root gets a mail. When the shares leave the configuration, `make podman-converge` and then `make watcher-converge`: that one ends the copy and leaves the last one on the share. **A host without a database,** such as a rebuilt one, takes the copy before the first start, and the converge says from when it is. It stops before the start when the share doesn't answer, when the note names another host, or when the copy isn't whole or holds nothing. The unit starts only when `data/gatus.db` is there, and only the converge makes that file: the copy, or an empty one when it knows that there is no copy. So after such a stop neither a start of the host nor a timer starts the watcher. An existing database is never replaced. To begin anew on purpose: stop the watcher, delete both, and run the converge.

The role is for the Debian family. The playbook fills the variables from `metadata/config/private/watcher.yaml`; a sandbox guest gets a throwaway certificate and watches itself.

## When a check fails

- **The page** says which check failed and shows its conditions, but no error text. A DNS check with a fixed answer hides its conditions too, because the address is one of them.
- **Gatus' log** on the host (`journalctl -u lab-watcher`) says for each check whether it succeeded and how many errors there were. Only for a DNS server that doesn't answer it has the error's text, with the address.

The reason shows when you ask by hand from the watcher's host, for example for a TLS check:

```bash
openssl s_client -connect <address>:636 -servername <name> -verify_hostname <name> -verify_return_error </dev/null
```
