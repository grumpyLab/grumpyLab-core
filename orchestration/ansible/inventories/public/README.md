# Public Ansible inventory helpers

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2026-12-15

> See [`README.md`](../../../../README.md) for the documentation hub, [`../../README.md`](../../README.md) for Ansible guidance, and the configuration's `metadata/inventory/public/README.md` for the inventory source-of-truth model.

## Purpose

Use this directory for public-provider-specific **Ansible execution helpers** when public systems are introduced.

## Status

Currently **scaffold-only**. No active public-provider inventory helpers are defined here yet.

## Guidance

- keep the canonical inventory data under `metadata/inventory/public/`
- use this location only for Ansible-specific helper fragments or execution-time layout
- do not duplicate broader system metadata here
