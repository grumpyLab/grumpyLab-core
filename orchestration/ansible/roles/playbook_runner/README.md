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
| `64` | `run-playbook` refused before Ansible started, and says why: no such playbook, no key, no pinned host keys, another core than `core.ref`, an edited checkout, no image, a collection without a full commit, another run or a converge going on |
| `125` to `127` | Podman couldn't start the container |

| On the host | What |
|---|---|
| `/etc/playbook-runner/key` | The private key for Ansible's login, for root alone. The role makes it when there is none, and never replaces one |
| `/etc/playbook-runner/deploy-key` | The key that reads the configuration's repository, made and kept the same way |
| `/usr/local/share/playbook-runner/` | The public halves of both, for everyone on the host: `ansible-login.pub`, `deploy-key.pub` |
| `/var/lib/playbook-runner/core`, `config` | The two checkouts. A run refuses them once someone has edited them |
| `/var/log/playbook-runner/` | The output of each run, for root only, removed after 90 days |

| Variable | Default | Meaning |
|---|---|---|
| `playbook_runner_core_repository` | The core on GitHub | Checked out at the commit in the configuration's `core.ref` |
| `playbook_runner_config_repository`, `playbook_runner_config_branch` | `""`, `main` | The configuration's repository. Empty: the folder must be there already, as in the sandbox |
| `playbook_runner_known_hosts` | `""` | The pinned SSH host keys; the Git server's must be among them |

- **A new or rebuilt host** needs three steps, because nobody knows its two keys yet:
  1. `make playbook-runner-converge` makes them. It then stops, because the host may not read the configuration's repository.
  2. `make automation-host-key AUTOMATION_HOST=runner01` opens a pull request on hold with the key for Ansible's login, in the place of the host's older one. It also prints the deploy key, and where an administrator of the repository adds it.
  3. After both, `make playbook-runner-converge` again, and `make base-converge`, from which on the hosts accept the key.
- **A preview** (`ANSIBLE_CHECK=1`) of a host that was never converged passes. It says `NOT PREVIEWED` for the two keys, the checkouts and the image, because it can't show them. Between step 1 and the deploy key a preview stops where the converge does: the host can't read the repository.
- **To get a new key,** move the old one away on the host and take the same steps. A key that can't be used is refused, never replaced.
- **Output.** At a terminal the command shows everything. Without one, as from a timer, a scheduler or a pipe, it prints only its first and its last line, because a preview can show what a file on a host holds and such output goes to a log that others may read. The whole output is in root's log either way; `--show` prints it all the same.
- **Which playbooks a schedule may start** is settled by whoever makes the schedule, and named there one by one. The command itself runs every playbook of the core by its name, with `--apply` too.
- **The checkouts move only with a converge.** After a change of the configuration, or of its `core.ref`, converge the automation hosts again.
- **The image** is built on the host from the core's [`Containerfile`](../../../../services/containers/playbook-runner/Containerfile), so the host needs Docker Hub, Debian's and PyPI's servers at that moment. Its tag comes from the recipe, the list of versions and the configuration's list of collections: if one of them changes, the next converge builds a new image, and the old one is removed.
- **Each week it is built again** (`playbook-runner-image.timer`, Sundays between 05:00 and 07:00) with the newest base image and Debian packages. Ansible, its Python packages and the collection keep their exact versions. By hand: `sudo systemctl start playbook-runner-image.service`.
  - The new image takes the old one's place only when it is complete and nothing runs; for that it waits up to two hours. It also waits to start while something runs.
  - A build that fails leaves the old image in use. The service then shows as failed (`systemctl --failed`), root gets one mail about it and one when it works again ([`service_messages`](../service_messages/README.md)), and after 14 days every run says so at its start.
- **The certificates' collection** comes from the configuration's `certificates-collection.yaml`, at the full commit there. The file has one form only: `collections:`, and for each entry the three lines `name` (an https address), `type: git` and `version` (the full commit). Every other line is refused, and so is a branch or a tag. Without that file the image has Ansible's own collections only.
- **After a power cut** the next run works without a repair. Podman 5 removes the container that was cut off when the host starts; if one is left over all the same, the next run removes it. A container that still runs, because only its command was killed, is never removed: runs and converges are refused until it has ended.
- **During a converge** no run starts (`run-playbook --hold`, and `--release` at its end). If a converge breaks off, runs stay refused until one has ended well, because the checkouts may be half changed.
- **What it can't run:** a playbook that needs a secret, asks at the terminal, or writes into a checkout.
- The role is for the Debian family.
