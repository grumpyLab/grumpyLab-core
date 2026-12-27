# `common_baseline` role

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-15

> See [`README.md`](../../../../README.md) for the documentation hub, [`../README.md`](../README.md) for the role collection overview, and [`../../README.md`](../../README.md) for Ansible guidance.

## Purpose

Provide a shared baseline for Linux hosts by installing common packages, removing legacy packages, and applying a small set of foundational settings.

## Status

Active migration-oriented baseline role derived from the SaltStack transition work.

## What it does

- installs baseline packages from `common_baseline_packages`
- removes legacy packages listed in `common_baseline_remove_packages`
- on Ubuntu, when that list names `snapd`: removes snap completely, with its folders and mounts, and keeps it away with an apt preference, so that a package that needs it fails to install and says so. It stops before any change, and names them, when somebody installed snaps of their own, when a removed snap's saved copy is still in `/var/lib/snapd/snapshots`, or when its data is still in `/var/snap`: the package's own purge would delete all of that. Of what the purge leaves behind it deletes only empty folders
- installs and enables `sshguard` when requested (from EPEL on RHEL-family hosts)
- deploys the `sshguard` whitelist and points `WHITELIST_FILE` at it
- exempts the jump hosts (`common_baseline_ssh_penalty_exempt`) from sshd's per-source penalties, where sshd has them (OpenSSH 9.8 and later, such as Debian 13), so that failed logins can't lock every agent out
- sets the system timezone when `timezone_name` is defined
- sets up automatic updates when enabled: `unattended-upgrades` on Debian-family hosts, and `dnf-automatic` applying security updates on RHEL-family hosts

Supported OS families are Debian and RedHat. Package names in host data use Debian names; `common_baseline_family.<family>.package_names` renames or drops (null) them per family, and `common_baseline_release_package_names.<Distribution>-<major>` per release on top of that (Debian 13 has no `software-properties-common`). The RedHat path is checked by unit tests only and has not yet run against a RHEL-family host.

## Main variables

- `common_baseline_packages`
- `common_baseline_remove_packages`
- `common_baseline_manage_sshguard`
- `common_baseline_manage_unattended_upgrades`
- `common_baseline_family` (per OS family packages, sshguard config path, update tooling)
- `common_baseline_release_package_names` (per release package renames or drops)
- `timezone_name`

Use this role for reusable host hardening and baseline preparation, not for multi-host orchestration.