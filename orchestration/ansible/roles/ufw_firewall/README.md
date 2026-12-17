# `ufw_firewall` role

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-15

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

In check mode on a host without UFW, the role ends after the package step and says what was not previewed.

## Main variables

- `ufw_firewall_enabled`
- `ufw_ipv6`
- `ufw_logging`
- `ufw_default_policies`
- `ufw_application_rules`
- `ufw_rules`
- `ufw_prune_comment`: opt-in. When set, IPv4 port rules that carry exactly this comment but are no longer in `ufw_rules` are deleted after the wanted rules are applied. Rules without that comment (application rules, rules added by hand or by other playbooks) are never touched. Empty by default: the role only adds rules.

> This role uses `community.general.ufw` for rule management.
