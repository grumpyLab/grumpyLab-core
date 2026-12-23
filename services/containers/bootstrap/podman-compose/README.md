# Bootstrap operator toolbox

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-21

This directory contains a **CLI/operator-only** bootstrap environment for `grumpyLab`.

It is intended to provide the minimum tooling needed to bootstrap and operate the repo from a containerized workspace on **macOS or Linux with Podman**, including support for both:

- **Dev Containers / Open in Container**
- **Attach to Running Container**

Canonical references:

- [`README.md`](../../../../README.md) (documentation hub)
- [`docs/bootstrap-order.md`](../../../../docs/bootstrap-order.md) (ordered bootstrap runbook)
- [`docs/technical-specification.md`](../../../../docs/technical-specification.md#operator-toolbox-prerequisites) (implementation baseline)

## Included tooling

Versions are pinned in the [`Containerfile`](Containerfile) and [`requirements.txt`](requirements.txt):

- Python 3.13 base image
- `terraform` 1.17.2 (checksum verified)
- `ansible` 15.0.0 community package (`ansible-core` 2.22 plus bundled collections such as `community.general`), installed only from pip
- `ansible-lint`, `yamllint`
- `argocd` CLI v3.6.2
- `gitleaks` 8.30.1 (checksum verified)
- `dig`, `host` and `nslookup` (Debian's `bind9-dnsutils`), for reading DNS: `scripts/toolbox dig +short <name> @<server>`
- `bws` (Bitwarden Secrets Manager CLI, pinned to 1.0.0, checksum verified) and the Bitwarden Python SDK
- Python-based repo/script dependencies, including OctoDNS
- `certbot` 5.12.1 with its Cloudflare DNS plugin, for issuing certificates from the toolbox at bootstrap and as the failsafe ([certificates](../../../../docs/technical-specification.md#certificates)). The build fails if the plugin is missing

The Rundeck CLI (`rd`) is not included; the PyPI package named `rd` is an unrelated tool. Add the Rundeck CLI when Rundeck workflows become active.

The Podman secrets role uses `bws` on the controller. Setting up Secrets Manager is in [Store and change secrets](../../../../docs/runbooks/manage-secrets.md), and how a key is found in the [technical specification](../../../../docs/technical-specification.md#secrets-manager-integration).

## Quick start (Make targets)

Use the repo root `.env` file as the single operator environment source. Toolbox-local `.env` files are not supported. The container itself gets no value from it: each Make recipe reads `.env` and takes only the settings and the secrets its target declares ([`scripts/operator_env.py`](../../../../scripts/operator_env.py)).

From the repo root:

```bash
make bootstrap-quickstart
```

This executes:

1. `make bootstrap-preflight`
2. `make bootstrap-machine-up`
3. `make bootstrap-env-init`
4. `make bootstrap-compose-up`

Prepare and check Ansible keys separately when needed, after supplying the required key material.

Verify and attach:

```bash
cd services/containers/bootstrap/podman-compose
podman compose ps
podman exec -it grumpylab-bootstrap-toolbox sh -lc 'terraform version && ansible --version | head -n 1'
```

After pulling changes to the `Containerfile`, `requirements.txt` or `compose.yaml`, rebuild the image and recreate the container; the running container keeps its old image and settings until recreated:

```bash
make bootstrap-recreate
```

### Running commands from the host (agents and operators)

`scripts/toolbox` runs a command in the running toolbox, in the checkout the script belongs to, and warns when the container is on an older image than `grumpylab-bootstrap-toolbox:latest`:

```bash
scripts/toolbox make check        # all local validation gates
scripts/toolbox                   # interactive shell
make tb CMD='make tf-check'       # same, through Make
```

From a git worktree under `.claude/worktrees/<name>` (already inside the repo mount), `scripts/toolbox` runs in that worktree, so `make check` validates its branch. A worktree's `.git` file names its gitdir by host path, so the wrapper links that host path's `.git` to the mounted `.git` inside the container; git and the gitleaks history scan then work there. The link lives in the container and is recreated on the next run after `make bootstrap-recreate`.

**A configuration beside the core.** The toolbox has a second mount, `/workspace/config`, for the configuration tree ([the core and a configuration](../../../../docs/technical-specification.md#the-core-and-a-configuration)). It is set when the toolbox is created: `GRUMPYLAB_CONFIG_HOST_DIR=<the configuration's main checkout> make bootstrap-recreate`. Without it, the second mount is the core checkout again, and nothing changes. `scripts/toolbox` translates `GRUMPYLAB_CONFIG_DIR`, a host path, into the container: a path under either mount (the main checkout or one of its worktrees) is passed on as its container path, and any other folder is refused with what to do. Unset, the configuration is the checkout, as before.

Make recipes inside the toolbox load the root `.env`. The wrapper forwards only `BWS_ACCESS_TOKEN`, `BWS_PROJECT_ID`, `BWS_PROJECT_ID_AGENTS`, and `ANSIBLE_LIMIT` from the caller's environment, by name, so values never appear in process arguments.

Then in VS Code, use:

- **Dev Containers: Reopen in Container**, or
- **Dev Containers: Attach to Running Container...** and select `grumpylab-bootstrap-toolbox`

See [Troubleshooting macOS Podman Compose](#troubleshooting-macos-podman-compose) if any step fails.

## macOS prerequisites and preflight

`podman compose` requires an external compose provider. On macOS, install and verify host prerequisites before bootstrap.

### Secrets Manager tooling

The toolbox includes the Secrets Manager CLI and Python SDK. For host-side
execution, install the repository Python requirements and the
[Secrets Manager CLI](https://bitwarden.com/help/secrets-manager-cli/) as needed.
Only the controller requires the CLI and machine-account token.

### Required host prerequisites

1. Podman installed and callable from `PATH`
2. Podman machine initialized and running, with at least 4 CPUs and 4096 MiB of memory ([size](#size))
3. Compose provider installed and discoverable on `PATH` for `podman compose`

Recommended install path (Homebrew):

```bash
brew install podman podman-compose
podman machine init --cpus 4 --memory 4096
podman machine start
```

### Size

The minimum is what an agent VM guarantees (`hosts/agents/agent-vms.yaml`), so that work that passes on the Mac also fits there. `make bootstrap-preflight` warns when the machine has less memory. On Linux there is no machine, and preflight does not look for one.

To resize an existing machine, which stops every container on it:

```bash
podman machine stop
podman machine set --cpus 4 --memory 4096
podman machine start
podman start grumpylab-bootstrap-toolbox
```

The last command is needed after every restart of the machine: the toolbox does not start by itself.

The toolbox may use 2 GiB of that (`mem_limit` in [`compose.yaml`](compose.yaml)), shared by everything that runs in it. On a 4-core, 4096 MiB Debian 13 guest, one `make check` peaked at about 290 MiB and two at once at about 500 MiB (2026-12-12). A command that needs more is killed (exit code 137) and the toolbox keeps running. On a VM with swap, such a command can fill up to 2 GiB of swap first.

### The Podman VM's clock

On macOS the toolbox runs in Podman's VM, and that VM's clock falls behind the Mac's, mostly after the Mac sleeps. A clock 10 minutes slow makes GitHub refuse App tokens, make warn about clock skew, and tests that compare file times fail. So `scripts/toolbox` compares the two clocks before every run. Past 5 seconds it first asks chrony to step the clock (`podman machine ssh sudo chronyc -a makestep`). If the clock is still off, it sets it from the Mac's (`podman machine ssh "sudo date -u -s @$(date -u +%s)"`). Either way it says so in one line. If both fail, it stops with the offset and the command. `podman machine ssh` acts on the default Podman machine. `GRUMPYLAB_TOOLBOX_SKIP_CLOCK=1` skips the check. On Linux the container has the host's clock, and nothing is checked.

**Why the VM falls behind:**
- The VM's clock stops while the Mac sleeps.
- chrony in the VM may then have no reachable source (`chronyc sources` shows `^?`). `chronyc -a makestep` then answers "200 OK" and changes nothing, which is why the toolbox falls back to `date`.
- With a reachable source, chrony's usual `makestep 1.0 3` steps the clock only in its first three updates after it starts, and only slews after that. `makestep 1 -1` in the VM's `/etc/chrony.conf` and a restart of `chronyd` would step it whenever it is more than a second off. The check in `scripts/toolbox` stays as a guard.
- To look, after the Mac has slept: `podman machine ssh chronyc tracking` (look at "System time"), `podman machine ssh chronyc sources`, and `podman machine ssh grep -n makestep /etc/chrony.conf`.

### Preflight verification (run from repo root)

```bash
podman --version
podman machine list
podman info
podman compose version
command -v podman-compose || true
```

Expected outcome:

- `podman` commands return version/machine/engine data successfully
- `podman compose version` succeeds without provider lookup errors. On macOS it also fails while the machine is stopped (podman 6.2.1); `make bootstrap-preflight` then leaves this check to `make bootstrap-machine-up`
- `command -v podman-compose` resolves to a valid binary path (when using `podman-compose` as provider)

## Linux prerequisites and preflight

On Linux the toolbox runs in rootless Podman as your own user, with no Podman machine: the container shares the host's kernel and clock, so the machine size and clock sections above don't apply. Tested on Debian 13 with Podman 5.4 and podman-compose 1.3, the setup the agent hosts get from the `agent_host` role.

1. Install Podman and a compose provider. On Debian or Ubuntu: `sudo apt install podman podman-compose`; on Fedora: `sudo dnf install podman podman-compose`.
2. Give your user subordinate IDs, which rootless Podman needs. `grep "^$USER:" /etc/subuid /etc/subgid` shows one line in each. If not: `sudo usermod --add-subuids 100000-165535 --add-subgids 100000-165535 "$USER"`, then `podman system migrate`.
3. Work from a login session (a desktop session, or `ssh`), not from `su` or `sudo -u`: rootless Podman needs `XDG_RUNTIME_DIR` and your user's systemd.
4. For a toolbox that keeps running after you log out, as on the agent hosts: `sudo loginctl enable-linger "$USER"`.

Then, from the repository root:

```bash
podman info --format '{{.Host.Security.Rootless}} {{.Host.CgroupsVersion}}'   # true v2
make bootstrap-preflight
make bootstrap-quickstart
scripts/toolbox make check
```

`make bootstrap-preflight` checks Podman, the compose provider and the env template; on Linux it looks for no machine. On an agent host the role has done steps 1 to 4, and the toolbox reads the host's fetched secrets set ([`no-agent-secrets/`](./no-agent-secrets/README.md) when there is none).

## Manual step-by-step

1. Start Podman on macOS:
   - `podman machine start`
2. From the repo root, initialize the canonical env file:
   - `(umask 077; cp .env.example .env)`
3. Populate the root `.env` file with required operator secrets:
   - enter direct values or use the Secrets Manager helper documented in [Store and change secrets](../../../../docs/runbooks/manage-secrets.md)
4. Prepare runtime key files in repo-local non-home path: `make ansible-keys-prepare`
5. Build and start the toolbox:
   - `cd services/containers/bootstrap/podman-compose`
   - `podman compose up --build -d`
6. Open the repo in VS Code and either:
   - use **Dev Containers: Reopen in Container**, or
   - use **Dev Containers: Attach to Running Container...** and select `grumpylab-bootstrap-toolbox`

7. Validate container status and key policy:
   - `podman compose ps`
   - `podman exec -it grumpylab-bootstrap-toolbox sh -lc 'terraform version && ansible --version | head -n 1'`
   - `make ansible-keys-check`

## Example operator flow

From the repo root, initialize the protected local environment and start the toolbox:

```bash
(umask 077; cp .env.example .env)
cd services/containers/bootstrap/podman-compose
podman compose up --build -d
```

Before running any Ansible workflow, run `make ansible-keys-prepare` and `make ansible-keys-check`.

Supply Secrets Manager tokens separately at runtime as described in the secrets runbook.

## Notes

- This environment is for operator workflows and bootstrapping, not for hosting the full platform stack.
- Existing hostnames and DNS names are intentionally preserved and are not changed by this scaffolding.
- Repo tools continue to consume standard environment variables; the Bitwarden helper only fills in missing values and does not change the repo’s config format.
- Private key material is not stored in home directories; runtime key files are generated under the repo runtime key directory.
- Template public keys remain explicitly referenced via `TEMPLATE_SSHKEY`.

## Troubleshooting macOS Podman Compose

### Symptom

```text
Error: looking up compose provider failed
```

### Troubleshooting matrix

| Symptom | Likely cause | Fix | Verify |
|---|---|---|---|
| `looking up compose provider failed` with `docker-compose` and `podman-compose` not found | No compose provider installed on host `PATH` | `brew install podman-compose` | `podman compose version` |
| `podman compose` fails after install | Shell/session `PATH` is stale | Open a new shell or re-source shell profile | `command -v podman-compose` |
| Podman commands fail with machine/connection errors | Podman machine not running | `podman machine start` | `podman machine list` and `podman info` |
| Compose up fails from repo root | Command run from wrong directory | `cd services/containers/bootstrap/podman-compose` and re-run | `podman compose ps` shows `grumpylab-bootstrap-toolbox` |

### Minimal remediation sequence

```bash
brew install podman-compose
podman machine start
(umask 077; cp .env.example .env)
cd services/containers/bootstrap/podman-compose
podman compose up --build -d
podman compose ps
```

If issues persist, use [`docs/bootstrap-order.md`](../../../../docs/bootstrap-order.md) for the full ordered flow and rerun the preflight checks above.

## Troubleshooting Linux

| Symptom | Likely cause | Fix |
|---|---|---|
| `cannot find UID/GID for user` or `there might not be enough IDs available in the namespace` | No subordinate IDs for your user | Step 2 above, then `podman system migrate` |
| `XDG_RUNTIME_DIR` not set, or `Failed to connect to bus` | A `su` or `sudo -u` shell | Log in as the user (step 3) |
| `podman compose` reports no provider | podman-compose not installed | Step 1 |
| The toolbox stops when you log out | No lingering | Step 4 |
| `Permission denied` on files under `/workspace` | SELinux labels on a Fedora or RHEL host; the compose file sets none | Untested here: check `ausearch -m avc -ts recent`, and label the checkout for containers (`chcon -Rt container_file_t <checkout>`) |
| A warning about cgroups v1 | An old distribution | Use a distribution with cgroups v2; the toolbox is tested only there |
