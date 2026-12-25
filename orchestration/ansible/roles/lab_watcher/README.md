# `lab_watcher` role

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-24

The page that shows which hosts and services of the lab fail: [Gatus](https://github.com/TwiN/gatus) in a container, with nginx and TLS in front. The rules are in the [technical specification](../../../../docs/technical-specification.md#lab-watcher); the playbooks are `converge-watcher.yml` and `validate-watcher.yml`, and the filters that make the checks are in `playbooks/filter_plugins/lab_watcher.py`.

| Variable | Default | Meaning |
|---|---|---|
| `lab_watcher_image` | Gatus, pinned by digest | Read the release notes before a new version: the rule for e-mail depends on how Gatus sends it |
| `lab_watcher_settings` | `{}` | Gatus' settings, from the filter `watcher_gatus`; no secret is in them |
| `lab_watcher_hosts` | `{}` | Name to address, so that certificates are checked by name without DNS |
| `lab_watcher_name`, `lab_watcher_port` | `""`, `443` | The page's full name and port |
| `lab_watcher_certificate` | `{}` | `chain` and `key`, two files that are already on the host; without them the role stops |
| `lab_watcher_page_from` | `[]` | The networks that may open the page, which has no login |
| `lab_watcher_metrics_from` | `[]` | The addresses that may read `/metrics`; empty for nobody |
| `lab_watcher_mail_password` | `""` | Written only into `/etc/lab-watcher/mail.env` (`0600`) |
| `lab_watcher_local_port` | `8087` | The port on `127.0.0.1` where Gatus listens; `watcher_gatus` writes the same port |

The page has two layers in front of it: nginx, and the host's firewall where that is on. The playbook adds only its own rules to the firewall and never turns it on. The container uses the host's network and listens on `127.0.0.1` only, because a network of its own needs packets forwarded, which our firewall role refuses by default.

The container runs as the system account `lab-watcher`, which the role creates on the host, without a login; the distribution chooses its number. The role refuses an account of that name that isn't the watcher's. If `/var/lib/lab-watcher` holds files of another number, after a restored backup or a new account, the role stops the watcher, hands the whole folder to the account and starts the watcher again.

The role is for the Debian family. The playbook fills the variables from `metadata/config/private/watcher.yaml`; a sandbox guest gets a throwaway certificate and watches itself.

## When a check fails

- **The page** says which check failed and shows its conditions, but no error text. A DNS check with a fixed answer hides its conditions too, because the address is one of them.
- **Gatus' log** on the host (`journalctl -u lab-watcher`) says for each check whether it succeeded and how many errors there were. Only for a DNS server that doesn't answer it has the error's text, with the address.

The reason shows when you ask by hand from the watcher's host, for example for a TLS check:

```bash
openssl s_client -connect <address>:636 -servername <name> -verify_hostname <name> -verify_return_error </dev/null
```
