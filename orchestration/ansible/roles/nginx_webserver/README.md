# `nginx_webserver` role

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2026-12-15

> See [`README.md`](../../../../README.md) for the documentation hub, [`../README.md`](../README.md) for the role collection overview, and [`../../README.md`](../../README.md) for Ansible guidance.

## Purpose

Manages nginx installation and site configuration first translated from an earlier SaltStack setup.

## Status

Active migration-oriented role for hosts that need repo-managed nginx configuration.

## What it does

- installs nginx and helper packages
- optionally removes the default site
- renders templated virtual-host configs from `nginx_webserver_sites`
- enables and reloads nginx

Set `nginx_webserver_manage: true` and define one or more `nginx_webserver_sites` to activate the role.
