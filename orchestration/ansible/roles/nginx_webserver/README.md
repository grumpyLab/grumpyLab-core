# `nginx_webserver` role

> See [`README.md`](../../../../README.md) for the documentation hub, [`../README.md`](../README.md) for the role collection overview, and [`../../README.md`](../../README.md) for Ansible guidance.

## Purpose

Manages nginx installation and site configuration translated from the SaltStack `webserver_setup.sls` state.

## Status

Active migration-oriented role for hosts that need repo-managed nginx configuration.

## What it does

- installs nginx and helper packages
- optionally removes the default site
- renders templated virtual-host configs from `nginx_sites`
- enables and reloads nginx

Set `nginx_manage: true` and define one or more `nginx_sites` to activate the role.
