# Getting Started

**Kind:** runbook  
**Audience:** People who set up a grumpyLab working folder  
**Last updated:** 2026-12-20

## The repositories

| Repository | What it is | Who clones it |
|---|---|---|
| [`grumpyLab-core`](https://github.com/grumpyLab/grumpyLab-core) | The framework: Makefile, scripts, Ansible roles and playbooks, Terraform modules, the toolbox, the tests and the specifications | Everyone |
| [`grumpyLab-config-public`](https://github.com/grumpyLab/grumpyLab-config-public) | An example configuration with invented names and addresses, to try the core with and to start your own from | Everyone |
| Your own configuration | One installation's facts: inventory, hosts, settings, Terraform roots. It stays private | Its members |

The core reads exactly one configuration: the folder that `GRUMPYLAB_CONFIG_DIR` names ([configuration tree](./data-specification.md#configuration-tree)).

## The folder

```text
grumpyLab/
  grumpyLab-core/            the framework; run every command from here
  grumpyLab-config-public/   the example configuration
  grumpyLab-config-private/  your own configuration, if you have one
```

Keep the repositories side by side in one folder: the configuration's guard hooks find the core at `../grumpyLab-core`.

## One command

```bash
curl -fsSL https://raw.githubusercontent.com/grumpyLab/grumpyLab-core/main/scripts/get-started | sh
```

Options go after `sh -s --`, for example `curl … | sh -s -- --private grumpyLab-config-private`.

To read it first, which is the better habit with any script from the internet:

```bash
curl -fsSL -o get-started https://raw.githubusercontent.com/grumpyLab/grumpyLab-core/main/scripts/get-started
less get-started
sh get-started
```

It needs only git. It:
1. makes `./grumpyLab` (`--dir PATH` picks another folder);
2. clones `grumpyLab-core` and `grumpyLab-config-public`;
3. clones your own configuration: with `--private REPO`, or `grumpyLab-config-private` if your git access reaches it (it never asks for a password).

It can be run again. An existing clone is fetched, never reset; one with uncommitted changes, or a folder that is not a clone, is left alone and named. It needs no sudo, reads and writes no secret, and changes no shell profile unless you pass `--profile`, which asks first. At the end it prints the line that sets `GRUMPYLAB_CONFIG_DIR` and the next commands.

## By hand

```bash
mkdir grumpyLab && cd grumpyLab
git clone https://github.com/grumpyLab/grumpyLab-core.git
git clone https://github.com/grumpyLab/grumpyLab-config-public.git
export GRUMPYLAB_CONFIG_DIR="$PWD/grumpyLab-config-public"
```

Put the `export` line in the startup file that non-interactive shells read too, so that every shell has it: for zsh `~/.zshenv`, not `~/.zshrc`; for bash `~/.profile`, which only login shells read (non-interactive bash reads only the file `BASH_ENV` names).

## Your own configuration

1. Copy the example: a new private repository from `grumpyLab-config-public`, next to the core.
2. In `grumpylab-config.yaml`, set `example: false`. Until then, every target that reaches a live system refuses the tree.
3. Replace every name, address and key with your own. The example's keys open nothing.
4. Point `GRUMPYLAB_CONFIG_DIR` at it, and set `core.ref` to the core commit you test it with.

## First checks

From `grumpyLab/grumpyLab-core`, with `GRUMPYLAB_CONFIG_DIR` set:

```bash
GRUMPYLAB_CONFIG_HOST_DIR="$GRUMPYLAB_CONFIG_DIR" make bootstrap-quickstart
scripts/toolbox make config-check
scripts/toolbox make check
```

1. `bootstrap-quickstart` builds and starts the toolbox ([toolbox README](../services/containers/bootstrap/podman-compose/README.md)). It needs Podman with a compose provider. `GRUMPYLAB_CONFIG_HOST_DIR` mounts the configuration into it.
2. `config-check` checks the configuration against the core, and ends with a warning for each agent SSH key that expires within 14 days. The warning never fails it, and an example configuration gives none.
3. `check` runs the core's own gates.

What comes next is in the [bootstrap order](./bootstrap-order.md).
