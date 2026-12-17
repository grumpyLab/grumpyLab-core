# `local_users` role

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-15

> See [`README.md`](../../../../README.md) for the documentation hub, [`../README.md`](../README.md) for the role collection overview, and [`../../README.md`](../../README.md) for Ansible guidance.

## Purpose

Manage repo-declared local Unix users and groups on target hosts.

## Status

Part of the [base](../../../../docs/technical-specification.md#base-configuration), with an empty list today: no host gets an extra local account, and the role then changes nothing. It stays for hosts that need one. It does not remove an account that leaves the list.

## What it does

- ensures each declared primary group exists
- creates or updates local user accounts from `managed_local_users`
- applies UID, group, supplementary groups, shell and home when provided, and a password hash, which **MUST NOT** come from Git
- skips supplementary groups the host does not have, and reports them (`local_users_skip_missing_groups`, default `true`; set `false` to fail instead)

Supplementary group names in host data use Debian names. On RHEL-family hosts `local_users_group_names` maps `sudo` to `wheel` and drops `plugdev` and `lpadmin`, which have no equivalent there. The RedHat path is checked by unit tests only and has not yet run against a RHEL-family host.

## Main variables

- `managed_local_users`
- `local_users_group_names` (per OS family group renames; null drops a group)
- `local_users_skip_missing_groups` (default `true`)

Use this role when host-local accounts are still required; keep identity policy aligned with the broader auth model documented in the architecture spec.