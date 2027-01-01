# `package_updates` role

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2027-01-01

> See [`README.md`](../../../../README.md) for the documentation hub, [`../README.md`](../README.md) for the role collection overview, and [`../../README.md`](../../README.md) for Ansible guidance.

## Purpose

Apply routine package maintenance on Debian-family and Red Hat-family hosts.

## Status

Active maintenance-oriented role used by higher-level update and reboot workflows.

## What it does

- refreshes APT metadata
- performs a dist-upgrade on Debian-family hosts
- removes unused packages with purge
- runs `fstrim -av` after package maintenance
- on Red Hat-family hosts, upgrades every package with `dnf`

## Notes

This role is intentionally small and host-focused. Use playbooks such as the package-maintenance or reboot workflows when updates need sequencing across multiple hosts.