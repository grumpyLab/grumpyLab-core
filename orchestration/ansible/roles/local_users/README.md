# `local_users` role

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-22

> See [`README.md`](../../../../README.md) for the documentation hub, [`../README.md`](../README.md) for the role collection overview, and [`../../README.md`](../../README.md) for Ansible guidance.

## Purpose

Manage repo-declared local Unix users and groups on target hosts.

## Status

Part of the [base](../../../../docs/technical-specification.md#base-configuration). It makes the [operators](../../../../docs/access-specification.md#operators) of a host, which the base passes in from the configuration's `operators.yaml`. `managed_local_users`, for any other local account, is an empty list today; an account that leaves that list is not removed.

## What it does

- ensures each declared primary group exists
- creates or updates local user accounts from `managed_local_users`
- applies UID, group, supplementary groups, shell and home when provided, and a password hash, which **MUST NOT** come from Git
- for the operators, also:
  - installs their keys, exactly as listed, in root-owned files under `/etc/ssh/authorized_keys.d`, and has sshd read them only there and take no password (`/etc/ssh/sshd_config.d/11-grumpylab-operators.conf`)
  - gives them exactly the listed groups
  - removes one who is `absent` or no longer listed: key, groups and password go and the account expires; the account and its home stay. `/etc/grumpylab/operators` on the host records whom it made
  - never touches a password that is set. The operator sets it with `make operator-password`
- skips supplementary groups the host does not have, and reports them (`local_users_skip_missing_groups`, default `true`; set `false` to fail instead)

Supplementary group names in host data use Debian names. On RHEL-family hosts `local_users_group_names` maps `sudo` to `wheel` and drops `plugdev` and `lpadmin`, which have no equivalent there. The RedHat path is checked by unit tests only and has not yet run against a RHEL-family host.

## Main variables

- `managed_local_users`
- `local_users_operators` (from `playbooks/filter_plugins/operators.py`)
- `local_users_group_names` (per OS family group renames; null drops a group)
- `local_users_skip_missing_groups` (default `true`)

Use this role when host-local accounts are still required; keep identity policy aligned with the broader auth model documented in the architecture spec.