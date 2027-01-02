# `autofs_client` role

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2027-01-01

> See [`README.md`](../../../../README.md) for the documentation hub, [`../README.md`](../README.md) for the role collection overview, and [`../../README.md`](../../README.md) for Ansible guidance.

## Purpose

Manages NFS-based autofs client configuration first translated from an earlier SaltStack setup.

## Status

In use by the role [`ldap_client`](../ldap_client/README.md), which mounts people's home folders with it where the directory puts them on a share. No playbook mounts drives on a whole group of hosts: a host gets the ones that its own service needs.

## What it does

- installs `autofs` and `nfs-common`
- manages an autofs master include file
- renders a direct-map file from `autofs_client_mounts`
- enables and starts the `autofs` service

Each mount can optionally include `hosts` or `groups` selectors to control where it appears.
