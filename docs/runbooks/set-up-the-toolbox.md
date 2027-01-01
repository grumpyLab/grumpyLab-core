# Set Up the Toolbox

**Kind:** runbook  
**Audience:** Operator, and people who set up a grumpyLab working folder  
**Last updated:** 2026-12-28  
**Status:** Active runbook  
**Scope:** Preparing a macOS, Linux, or Windows machine, creating the bootstrap toolbox, recreating it after a change, and what to do when a step fails

What the toolbox is for: [technical specification](../specifications/technical-specification.md#operator-toolbox-prerequisites). Where everything in it lives, how `scripts/toolbox` works, and its repair: [toolbox structure](../specifications/toolbox-structure-specification.md). Run every command from the core's checkout. `<configuration>` is the absolute path of the configuration's main checkout.

## Prepare a Mac

1. Install Podman and a compose provider, and create the Podman machine:

   ```bash
   brew install podman podman-compose
   podman machine init --cpus 4 --memory 4096
   podman machine start
   ```

2. Check it. All three commands succeed, with no provider error from the last one:

   ```bash
   podman info
   podman machine list
   podman compose version
   ```

   On macOS `podman compose version` also fails while the machine is stopped.

### The machine's size

The minimum is what an agent VM guarantees (`hosts/agents/agent-vms.yaml`), so that work that passes on the Mac also fits there. `make bootstrap-preflight` warns when the machine has less memory. On Linux there is no machine, and preflight does not look for one.

To resize an existing machine, which stops every container on it:

```bash
podman machine stop
podman machine set --cpus 4 --memory 4096
podman machine start
podman start grumpylab-bootstrap-toolbox
```

The last command is needed after every restart of the machine: the toolbox does not start by itself.

The toolbox may use 2 GiB of that (`mem_limit` in [`compose.yaml`](../../services/containers/bootstrap/podman-compose/compose.yaml)), shared by everything that runs in it. On a 4-core, 4096 MiB Debian 13 guest, one `make check` peaked at about 290 MiB and two at once at about 500 MiB. A command that needs more is killed (exit code 137) and the toolbox keeps running. On a VM with swap, such a command can fill up to 2 GiB of swap first.

## Prepare a Linux machine

On Linux the toolbox runs in rootless Podman as your own user, with no Podman machine: the container shares the host's kernel and clock, so what the macOS section says about size and clock doesn't apply. Tested on Debian 13 with Podman 5.4 and podman-compose 1.3, the setup the agent hosts get from the `agent_host` role.

1. Install Podman and a compose provider. On Debian or Ubuntu: `sudo apt install podman podman-compose`; on Fedora: `sudo dnf install podman podman-compose`.
2. Give your user subordinate IDs, which rootless Podman needs. `grep "^$USER:" /etc/subuid /etc/subgid` shows one line in each. If not: `sudo usermod --add-subuids 100000-165535 --add-subgids 100000-165535 "$USER"`, then `podman system migrate`.
3. Work from a login session (a desktop session, or `ssh`), not from `su` or `sudo -u`: rootless Podman needs `XDG_RUNTIME_DIR` and your user's systemd.
4. For a toolbox that keeps running after you log out, as on the agent hosts: `sudo loginctl enable-linger "$USER"`.

Then, from the repository root:

```bash
podman info --format '{{.Host.Security.Rootless}} {{.Host.CgroupsVersion}}'   # true v2
make bootstrap-preflight
```

`make bootstrap-preflight` checks Podman, the compose provider, and the env template; on Linux it looks for no machine. On an agent host the role has done steps 1 to 4, and the toolbox reads the host's fetched secrets set ([`no-agent-secrets/`](../../services/containers/bootstrap/podman-compose/no-agent-secrets/README.md) when there is none).

## Prepare a Windows machine

**Nobody has tried this yet;** it is what is expected to work ([what was tried](../specifications/technical-specification.md#operator-toolbox-prerequisites)). The scripts need a Linux shell, so everything runs in WSL 2:

1. In PowerShell as administrator: `wsl --install -d Debian`, then start Debian from the Start menu. Podman Desktop and a Podman machine on the Windows side aren't used.
2. In that Linux shell, follow [Prepare a Linux machine](#prepare-a-linux-machine). If `podman info` complains about systemd, set `systemd=true` under `[boot]` in `/etc/wsl.conf`, then run `wsl --shutdown` in PowerShell and start Debian again.
3. Clone both repositories into WSL's own file system, such as `~/src`, never under `/mnt/c`: a file there doesn't show by default who may read it, and the tools refuse such a key.

Whoever tries it first writes down what differed.

## Create the toolbox

1. Build and start it. This checks the machine, creates `.env` from the example if there is none, starts the container, and checks that the right configuration is mounted:

   ```bash
   export GRUMPYLAB_CONFIG_DIR=<configuration>
   scripts/toolbox-up
   ```

   It needs no `make`; `make bootstrap-quickstart` does the same. The output names the folder that is mounted. Without a configuration that is the core. A toolbox that runs already stays as it is, also when its settings have changed since: [recreate it](#recreate-it) for that.

2. Fill in the two project IDs in the root `.env`, and nothing else by hand: no token and no secret ([Store and change secrets, step 1](./manage-secrets.md#1-set-up-bitwarden), which also says how the read token gets there). It is the only `.env` that is read.
3. Before the first Ansible run: `scripts/toolbox make ansible-keys-prepare`, then `scripts/toolbox make ansible-keys-check`.
4. Check that it works: `scripts/toolbox make check`.

To work in it with VS Code, use **Dev Containers: Reopen in Container**, or **Dev Containers: Attach to Running Container...** and pick `grumpylab-bootstrap-toolbox`.

## Bring both checkouts up to date

The first clone is made with the workstation's own Git. After that, in the toolbox:

```bash
scripts/toolbox make github-update
```

It fetches `main` of both from GitHub and brings the checkouts forward. A checkout with local changes, with commits that aren't on GitHub, or on another branch is left alone and named. It needs the [coordinator's App](../specifications/bootstrap-order-specification.md#path-1-build-from-scratch) (step 4); until then, `git pull --ff-only` on the workstation. `scripts/toolbox make command-token-check REPOSITORY=<configuration repository>` shows once that the App's key works for this.

## Recreate it

After the `Containerfile`, `requirements.txt`, or `compose.yaml` changed, or for another configuration. The running container keeps its old image and settings until then, and `scripts/toolbox` warns. Recreate it when nothing uses it: whatever runs in it is cut off. The first line keeps the old image for the way back:

```bash
podman tag grumpylab-bootstrap-toolbox:latest grumpylab-bootstrap-toolbox:before
export GRUMPYLAB_CONFIG_DIR=<configuration>
scripts/toolbox-up recreate
scripts/toolbox make check
```

`make bootstrap-recreate` does the same as the third line.

If the build fails, the old toolbox keeps running.

**The way back,** when the new image builds but doesn't work. The home volume stays. `scripts/toolbox` doesn't warn about the older image then. This one calls compose itself, because `scripts/toolbox-up` would build the new image again, so it takes compose's own variable:

```bash
podman tag grumpylab-bootstrap-toolbox:before grumpylab-bootstrap-toolbox:latest
cd services/containers/bootstrap/podman-compose
GRUMPYLAB_CONFIG_HOST_DIR=<configuration> podman compose up -d --force-recreate
```

Once the new one works, `podman rmi grumpylab-bootstrap-toolbox:before` frees the space.

## When a step fails

| What you see | Likely cause | What to do |
|---|---|---|
| `looking up compose provider failed` | No compose provider on `PATH` | On macOS `brew install podman-compose`, on Linux step 1 above. Then open a new shell |
| Podman reports a machine or connection error (macOS) | The Podman machine is not running | `podman machine start`, then `podman start grumpylab-bootstrap-toolbox` |
| `the toolbox has … at /workspace/config, not …` | It was made for another configuration, or for none | [Recreate it](#recreate-it), when nothing uses it |
| `the toolbox runs with …, and no configuration is set` | `GRUMPYLAB_CONFIG_DIR` isn't set in this shell | Set it as in [step 1](#create-the-toolbox), and run the command again |
| `the toolbox is paused` | Somebody ran `podman pause` | The command that it names |
| `Podman doesn't say how the toolbox container … is` | Podman gave no answer about the container | `podman ps -a`; on macOS, look at the Podman machine first |
| `scripts/toolbox` stops because of the clock (macOS) | The machine's clock fell behind while the Mac slept, and could not be set | Run the command it prints. To look: `podman machine ssh chronyc tracking` |
| `cannot find UID/GID for user` or `there might not be enough IDs available in the namespace` | No subordinate IDs for your user | Step 2 for Linux, then `podman system migrate` |
| `XDG_RUNTIME_DIR` not set, or `Failed to connect to bus` | A `su` or `sudo -u` shell | Log in as the user (step 3 for Linux) |
| The toolbox stops when you log out | No lingering | Step 4 for Linux |
| `Permission denied` on files under `/workspace` | SELinux labels on a Fedora or RHEL host; the compose file sets none | Untested here: check `ausearch -m avc -ts recent`, and label the checkout for containers (`chcon -Rt container_file_t <checkout>`) |
| A warning about cgroups v1 | An old distribution | Use a distribution with cgroups v2; the toolbox is tested only there |
