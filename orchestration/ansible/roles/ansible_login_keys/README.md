# `ansible_login_keys` role

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2027-01-01

> See [`README.md`](../../../../README.md) for the documentation hub, [`../README.md`](../README.md) for the role collection overview, and [`../../README.md`](../../README.md) for Ansible guidance.

## Purpose

Installs the extra keys for Ansible's login, so that an automation host can run Ansible with a key of its own. The rules are in the [access specification](../../../../docs/specifications/access-specification.md#ansibles-login-and-rundeck). Part of the [base](../../../../docs/specifications/technical-specification.md#base-configuration), which passes in the list from the configuration's `ansible-login-keys.yaml`.

## What it does

- writes one marked block at the end of the login's own `~/.ssh/authorized_keys`, one line for each key, with `from="<address>"`
- never touches anything outside that block, above all not the first key from cloud-init, which only the [exchange](#the-exchange-of-the-first-key) replaces. The new file takes the old one's place in one step, so a run that breaks off can't leave half a file
- changes no setting of sshd, and reloads nothing
- takes a key away at the next converge after it left the list, and the whole block when the list is empty
- does nothing, and says so, when the configuration has no such file, or when the run logs in as `root` or an agent account

**It stops before it changes anything** when
- an entry of the list isn't a plain name, one public key, and exactly one IPv4 address. A converge doesn't run `make config-check` first, so the role looks itself;
- the markers of its block are damaged: one is missing, changed, or doubled, or END stands before BEGIN. This also holds with an empty list. The message says what to repair by hand;
- its block has a line that the role can't have written, such as the first key moved into it by hand. This also holds with an empty list. The message gives the line's number, and says to move it out;
- it would change the file, and no key stands outside the block: then the first key is somewhere else, or somebody moved it into the block;
- sshd on the host doesn't read `~/.ssh/authorized_keys` for this login. It asks sshd itself, with the address of each entry;
- one of the listed keys also stands outside the block, or in another file that sshd reads for the login, such as `authorized_keys2`.

## The exchange of the first key

`tasks/exchange.yml` is for [`exchange-ansible-key.yml`](../../playbooks/exchange-ansible-key.yml) alone (`make ansible-key-converge`), never for the base. The rules are in the [access specification](../../../../docs/specifications/access-specification.md#exchange-ansible-key).

- It reads the key in use from `ansible_login_keys_private`, and the one before it from the file beside it: `*.old`, or `*.new` after `env-set ansible-key back`.
- It tries each key in a connection of its own, and goes on with one that the host accepts.
- `files/exchange-keep` keeps the files that hold the old key in `ansible_login_keys_kept`, and starts the timer that puts them back after `ansible_login_keys_way_back_seconds`. It refuses when a copy is there.
- **After a run that broke off,** the next one stops that timer first, tries the keys anew, and only then goes on. A preview stops with an error while the kept files are there.
- The timer doesn't survive a restart of the host within these ten minutes, as in the role [`sshd`](../sshd/README.md).
- `files/exchange-look` looks for the old key in `~/.ssh/authorized_keys*` of every local account and in `/etc/ssh/authorized_keys.d/`, and finds the logins that are still open.

Rehearsal in the sandbox: [`test-exchange-ansible-key.yml`](../../playbooks/test-exchange-ansible-key.yml).

## Main variables

- `ansible_login_keys`: the list, each with `name`, `public_key`, and `address`. `[]` takes away what is there; without a value nothing is said. The base passes `[]` for a host in a group of the configuration's `ansible_login_keys_not_on`.
- `ansible_login_keys_user`: the inventory's `ansible_user` for the host, so also an older name. Without one, the login that this run uses

Rehearsal in the sandbox: [`test-ansible-login-keys.yml`](../../playbooks/test-ansible-login-keys.yml).
