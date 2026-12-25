# `playbook_runner` role

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-25

What runs Ansible on an automation host: the command `run-playbook`, the image it uses, and the checkouts of the core and of the configuration. The rules are in the [technical specification](../../../../docs/technical-specification.md#ansible-on-the-automation-hosts); the playbook is `converge-playbook-runner.yml` (`make playbook-runner-converge`).

```bash
sudo run-playbook converge-base                          # a preview, changes nothing
sudo run-playbook converge-base --limit app01 --apply    # changes app01
```

| Exit code | Meaning |
|---|---|
| Ansible's own (`0`, `2`, `4`, …) | The playbook ran; `4` is also a host with another key than the pinned one, and ssh's text says so |
| `64` | `run-playbook` refused before Ansible started, and says why: no such playbook, no key, no pinned host keys, another core than `core.ref`, an edited checkout, no image, or another run going on |
| `125` to `127` | Podman couldn't start the container |

| On the host | What |
|---|---|
| `/etc/playbook-runner/key` | The private key for Ansible's login. The role doesn't make it, only keeps it for root alone |
| `/etc/playbook-runner/deploy-key` | The key that reads the configuration's repository. The role doesn't make it either |
| `/var/lib/playbook-runner/core`, `config` | The two checkouts. A run refuses them once someone has edited them |
| `/var/log/playbook-runner/` | The output of each run, for root only, removed after 90 days |

| Variable | Default | Meaning |
|---|---|---|
| `playbook_runner_core_repository` | The core on GitHub | Checked out at the commit in the configuration's `core.ref` |
| `playbook_runner_config_repository`, `playbook_runner_config_branch` | `""`, `main` | The configuration's repository. Empty: the folder must be there already, as in the sandbox |
| `playbook_runner_known_hosts` | `""` | The pinned SSH host keys; the Git server's must be among them |

- **The checkouts move only with a converge.** After a change of the configuration, or of its `core.ref`, converge the automation hosts again.
- **The image** is built on the host from the core's [`Containerfile`](../../../../services/containers/playbook-runner/Containerfile), so the host needs Docker Hub, Debian's and PyPI's servers at that moment. Its tag comes from the recipe and the list of versions: a core with other versions gets a new image, and the old one is removed.
- **What it can't run:** a playbook that needs a secret, asks at the terminal, writes into a checkout, or uses the certificates collection, which isn't in the core.
- The role is for the Debian family.
