# `ansible_login_keys` role

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-25

> See [`README.md`](../../../../README.md) for the documentation hub, [`../README.md`](../README.md) for the role collection overview, and [`../../README.md`](../../README.md) for Ansible guidance.

## Purpose

Installs the extra keys for Ansible's login, so that an automation host can run Ansible with a key of its own. The rules are in the [access specification](../../../../docs/access-specification.md#ansibles-login-and-rundeck). Part of the [base](../../../../docs/technical-specification.md#base-configuration), which passes in the list from the configuration's `ansible-login-keys.yaml`.

## What it does

- writes one marked block at the end of the login's own `~/.ssh/authorized_keys`, one line for each key, with `from="<address>"`
- never touches anything outside that block, above all not the first key from cloud-init. The new file takes the old one's place in one step, so a run that breaks off can't leave half a file
- changes no setting of sshd, and reloads nothing
- takes a key away at the next converge after it left the list, and the whole block when the list is empty
- does nothing, and says so, when the configuration has no such file, or when the run logs in as `root` or an agent account

**It stops before it changes anything** when
- sshd on the host doesn't read `~/.ssh/authorized_keys` for this login. It asks sshd itself, with the address of each entry;
- that file has no key of its own: then the first key is somewhere else;
- one of the listed keys also stands outside the block, where it would be accepted from any address.

## Main variables

- `ansible_login_keys`: the list, each with `name`, `public_key` and `address`. `[]` takes away what is there; without a value nothing is said.
- `ansible_login_keys_user`: the inventory's `ansible_user` for the host, so also an older name. Without one, the login that this run uses

Rehearsal in the sandbox: [`test-ansible-login-keys.yml`](../../playbooks/test-ansible-login-keys.yml).
