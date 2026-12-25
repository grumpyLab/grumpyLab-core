# `ufw_firewall` role

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-25

> See [`README.md`](../../../../README.md) for the documentation hub, [`../README.md`](../README.md) for the role collection overview, and [`../../README.md`](../../README.md) for Ansible guidance.

## Purpose

Manages UFW-based host firewall configuration first translated from an earlier SaltStack setup.

## Status

Active migration-oriented role for Linux hosts that still use UFW.

## What it does

- installs `ufw`
- manages `/etc/default/ufw`
- optionally manages `/etc/ufw/sysctl.conf`
- applies default policies
- applies application rules and explicit port rules
- enables or disables the firewall
- lets containers with a network of their own through, if they are named, and refuses a host where one runs that isn't

In check mode on a host without UFW, the role ends after the package step and says what was not previewed.

## Main variables

- `ufw_firewall_enabled`
- `ufw_ipv6`
- `ufw_logging`
- `ufw_default_policies`
- `ufw_application_rules`
- `ufw_rules`
- `ufw_prune_comment`: opt-in. When set, IPv4 port rules that carry exactly this comment but are no longer in `ufw_rules` are deleted after the wanted rules are applied. Rules without that comment (application rules, rules added by hand or by other playbooks) are never touched. Empty by default: the role only adds rules.

- `ufw_container_networks`, `ufw_container_ports`: see below. Empty by default.

## Hosts with containers

A container with a network of its own needs its host to forward packets, and this firewall refuses that by default. The container then looks healthy, but reaches nothing, and nobody else reaches its published port.

- **Name each container network** in `ufw_container_networks`, with `name`, `interface` and `subnet` as `podman network inspect` shows them. Its containers may then ask others.
- **Name each published port** in `ufw_container_ports`: `name`, `network`, `port`, `container_port`, `from` (the networks that may use it) and `proto` if it isn't `tcp`.
- **What isn't named stays closed.** The role stops before it changes anything if a container runs whose network or published port isn't named. A port that is published for `127.0.0.1` only needs no entry.
- **The host never becomes a router** between its own networks: the policy for forwarded packets stays `deny`.
- **Two containers with the same port inside** need the same `from`, because the firewall sees only that port. Otherwise the role refuses.
- Containers on the host's own network aren't forwarded; they need an ordinary rule in `ufw_rules`.

For a validation, `tasks_from: validate-containers` compares the rules and asks from inside each container's network.

> This role uses `community.general.ufw` for rule management.
