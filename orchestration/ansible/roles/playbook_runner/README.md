# `playbook_runner` role

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2027-01-01

What runs Ansible on an automation host: the command `run-playbook`, the image it uses, and the checkouts of the core and of the configuration. The rules are in the [technical specification](../../../../docs/specifications/technical-specification.md#ansible-on-the-automation-hosts); the playbook is `converge-playbook-runner.yml` (`make playbook-runner-converge`).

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
| `/local/pods/playbook-runner/secrets/key` | The private key for Ansible's login, for root alone. The role makes it when there is none, and never replaces one |
| `/etc/grumpylab/github-app-key/key.pem` | This host's key of the GitHub App that reads the configuration's repository, for root alone. The operator installs it ([`github_app`](../github_app/README.md)) |
| `/usr/local/share/playbook-runner/` | The public half of the key for Ansible's login, for everyone on the host: `ansible-login.pub` |
| `/local/pods/playbook-runner/config/core`, `config/config` | The two checkouts. A run refuses them once someone has edited them |
| `/var/lib/playbook-runner/` | The command's own locks |
| `/var/log/playbook-runner/` | The output of each run, for root only, removed after 90 days |

`/local/pods` is the [pod layout](../pod_layout/README.md)'s base folder on the host's own disk. An installation that has set another one in `podman_pod_folders` has it here too. **It is chosen before the first converge:** while the runner's files are in one, a converge and its preview refuse another one and name both, because it would make a new key there.

| Variable | Default | Meaning |
|---|---|---|
| `playbook_runner_local` | `""` | That base folder; the playbook passes it |
| `playbook_runner_core_repository` | The core on GitHub | Checked out at the commit in the configuration's `core.ref` |
| `playbook_runner_config_repository`, `playbook_runner_config_branch` | `""`, `main` | The configuration's repository, as `https://github.com/ORGANIZATION/NAME.git`. Empty: the folder must be there already, as in the sandbox |
| `playbook_runner_app` | `{}` | The GitHub App that reads it: `name`, `app_id`, `installation_id` |

- **A new or rebuilt host** needs four steps:
  1. `make playbook-runner-converge` makes its key for Ansible's login and sets up everything but the checkouts and the image. At its end it says that the App's key is missing.
  2. `make automation-host-key AUTOMATION_HOST=runner01` opens a pull request on hold with the key for Ansible's login, in the place of the host's older one.
  3. The operator makes a private key for this host on the page of the GitHub App, and installs it: `make agent-github-key AGENT_VM=runner01 KEY_FILE=secrets/runtime/FILE.pem`. After a rebuild, the host's older key is deleted on that page.
  4. After both, `make playbook-runner-converge` again, and `make base-converge`, from which on the hosts accept the key.
- **From before the pod layout** the key was in `/etc/playbook-runner` and the checkouts in `/var/lib/playbook-runner`. While they are there, a converge makes no key, changes nothing of the runner, and stops, and runs go on as before. Then, each Tier 3 and the moves first with `ANSIBLE_CHECK=1`:
  1. `make pod-move-in SERVICE=playbook-runner` moves them, one automation host after the other. It refuses while a playbook, the weekly rebuild, or a converge runs. From then on no run starts.
  2. `make playbook-runner-converge` brings the command that knows the new place, and lets runs start again. The key is the same, so no host has to learn a new one. Try a preview with `run-playbook`.
  3. `make pod-remove-old SERVICE=playbook-runner` deletes the old files, once the image has been rebuilt well since the move: each week, or by hand (below).

  **The way back,** until step 3: `make pod-move-back SERVICE=playbook-runner` brings the key, today's checkouts, and the old command back, and runs start at once.
- **A preview** (`ANSIBLE_CHECK=1`) of a host that was never converged passes. It says `NOT PREVIEWED` for the key, the checkouts, and the image, because it can't show them. With the App's key there, a preview makes a token too, and revokes it, because it has to read the repository.
- **To cut a host off** from the configuration, `make agent-github-key-remove AGENT_VM=runner01`, and delete its key on the App's page. Runs go on with the checkouts it has.
- **To get a new key for Ansible's login,** move the old one away on the host, and take steps 1, 2, and 4. A key that can't be used is refused, never replaced.
- **Output.** At a terminal the command shows everything. Without one, as from a timer, a scheduler, or a pipe, it prints only its first and its last line, because a preview can show what a file on a host holds and such output goes to a log that others may read. The whole output is in root's log either way; `--show` prints it all the same.
- **Which playbooks a schedule may start** is settled by whoever makes the schedule, and named there one by one. The command itself runs every playbook of the core by its name, with `--apply` too.
- **The checkouts move only with a converge.** After a change of the configuration, or of its `core.ref`, converge the automation hosts again.
- **The image** is built on the host from the core's [`Containerfile`](../../../../services/containers/playbook-runner/Containerfile), so the host needs Docker Hub, Debian's and PyPI's servers at that moment. Its tag comes from the recipe, the list of versions, and the configuration's list of collections: if one of them changes, the next converge builds a new image, and the old one is removed.
- **Each week it is built again** (`playbook-runner-image.timer`, Sundays between 05:00 and 07:00) with the newest base image and Debian packages. Ansible, its Python packages, and the collection keep their exact versions. By hand: `sudo systemctl start playbook-runner-image.service`.
  - The new image takes the old one's place only when it is complete and nothing runs; for that it waits up to two hours. It also waits to start while something runs.
  - A build that fails leaves the old image in use. The service then shows as failed (`systemctl --failed`), root gets one mail about it and one when it works again ([`service_messages`](../service_messages/README.md)), and after 14 days every run says so at its start.
- **The certificates' collection** comes from the configuration's `certificates-collection.yaml`, at the full commit there. The file has one form only: `collections:`, and for each entry the three lines `name` (an https address), `type: git`, and `version` (the full commit). Every other line is refused, and so is a branch or a tag. Without that file the image has Ansible's own collections only.
- **After a power cut** the next run works without a repair. Podman 5 removes the container that was cut off when the host starts; if one is left over all the same, the next run removes it. A container that still runs, because only its command was killed, is never removed: runs and converges are refused until it has ended.
- **During a converge** no run starts (`run-playbook --hold`, and `--release` at its end). If a converge breaks off, runs stay refused until one has ended well, because the checkouts may be half changed.
- **What it can't run:** a playbook that needs a secret, asks at the terminal, or writes into a checkout.
- The role is for the Debian family.
