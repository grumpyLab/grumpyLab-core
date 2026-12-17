# `udhcpd_server` role

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-15

> See [`README.md`](../../../../README.md) for the documentation hub, [`../README.md`](../README.md) for the role collection overview, and [`../../README.md`](../../README.md) for Ansible guidance.

## Purpose

Manages BusyBox `udhcpd` service configuration first translated from an earlier SaltStack setup.

## Status

Active migration-oriented role for the small number of hosts that should provide DHCP services.

## What it does

- installs the `udhcpd` package
- merges a host profile from `udhcpd_profiles` with `udhcpd_settings`
- renders `/etc/default/udhcpd`
- renders `/etc/udhcpd.conf`
- ensures the service state matches `udhcpd_manage` and the effective profile

Use `udhcpd_manage: true` only on intended DHCP servers.
