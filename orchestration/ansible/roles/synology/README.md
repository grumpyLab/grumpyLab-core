# `synology` role

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-25

> See [`README.md`](../../../../README.md) for the documentation hub, [`../README.md`](../README.md) for the role collection overview, and [`../../README.md`](../../README.md) for Ansible guidance.

## Purpose

Validates Synology DSM NFS export state against repo-declared metadata without requiring Python on the appliance.

## Status

Active validation-oriented role intended for the storage appliance (`nas01` in the [example lab](../../../../docs/example-lab.yaml)) and similar DSM-backed storage appliances.

## What it does

- reads `/etc/exports` with `raw`
- compares it with `synology_nfs_exports`, both ways: a path or client that is missing fails, and so does one too many, for example a host that is gone but still allowed. It names every difference
- fails on a line that it can't read, instead of passing over it, and names its number and path
- shows paths, clients and line numbers only, never the options of an entry
- confirms required client hosts and trusted CIDRs are still authorized somewhere

It doesn't compare the options of an entry, such as `no_root_squash`.

This role is intended for the storage appliance and similar DSM-backed NFS appliances where SSH is available but normal fact gathering may not be.
