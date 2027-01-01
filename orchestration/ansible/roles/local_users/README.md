# `local_users` role

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-28

> See [`README.md`](../../../../README.md) for the documentation hub, [`../README.md`](../README.md) for the role collection overview, and [`../../README.md`](../../README.md) for Ansible guidance.

## Purpose

Manage repo-declared local Unix users and groups on target hosts.

## Status

Part of the [base](../../../../docs/specifications/technical-specification.md#base-configuration). It makes the [operators](../../../../docs/specifications/access-specification.md#operators) of a host, which the base passes in from the configuration's `operators.yaml`. `local_users_managed_users`, for any other local account, is an empty list today; an account that leaves that list is not removed.

## What it does

- moves an operator's home once when the [base folder](../../../../docs/specifications/access-specification.md#homes) has changed, with its files. It stops before the first change when the new folder is there already, when a program of that account runs or nobody can say so, and when an earlier move broke off: `/var/lib/grumpylab/operators-homes.moving` names the homes of a move that hasn't ended. The message names both folders and what to do
- checks first that every account can be made, and stops before the first change when one can't: a name, UID or GID that is somebody else's, on the host or in its directory; a group of that name with another GID; an sshd that doesn't read its drop-in folder
- on a host that takes accounts from a directory, also stops when an account is new and the directory gives no answer: `getent` says the same for "no such person" and "no answer". It asks sssd; another kind of directory can't be asked, so a new account stops there too. Accounts that are there already are converged without the directory
- ensures each declared primary group exists
- creates or updates local user accounts from `local_users_managed_users`
- applies UID, group, supplementary groups, shell and home when provided, and a password hash, which **MUST NOT** come from Git
- for the operators, also:
  - installs their keys, exactly as listed, in root-owned files under `/etc/ssh/authorized_keys.d`, and has sshd read them only there and take no password (`/etc/ssh/sshd_config.d/11-grumpylab-operators.conf`, root's in every run)
  - when sshd refuses its settings, wherever the fault is: puts that file back as it was, reloads nothing and stops. Accounts and keys may be changed by then; the message says so
  - after a reload that failed, or a run that was broken off: the next run tests and reloads sshd also when it has nothing to change. Until a reload has worked, `/var/lib/grumpylab/operators-sshd.earlier` keeps what the file held before, and that is what comes back, not a file nobody has tested
  - gives them exactly the listed groups
  - removes one who is `absent` or no longer listed: key, groups and password go and the account expires; the account and its home stay. `/var/lib/grumpylab/operators` on the host records whom it made
  - takes over these two files from `/etc/grumpylab`, where they were before: a name in either record counts, and the old file goes only after the new one is written. A record that is there and can't be read stops the run before any change
  - never touches a password that is set. The operator sets it with `make operator-password`
- skips supplementary groups the host does not have, and reports them (`local_users_skip_missing_groups`, default `true`; set `false` to fail instead)

Supplementary group names in host data use Debian names. On RHEL-family hosts `local_users_group_names` maps `sudo` to `wheel` and drops `plugdev` and `lpadmin`, which have no equivalent there. Rehearsed on Rocky 9, with SELinux enforcing.

## Main variables

- `local_users_managed_users`
- `local_users_operators` (from `playbooks/filter_plugins/operators.py`)
- `local_users_group_names` (per OS family group renames; null drops a group)
- `local_users_skip_missing_groups` (default `true`)

Use this role when host-local accounts are still required; keep identity policy aligned with the broader auth model documented in the architecture spec.