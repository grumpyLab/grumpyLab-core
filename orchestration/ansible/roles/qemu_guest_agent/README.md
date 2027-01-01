# `qemu_guest_agent` role

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2026-12-24

> See [`README.md`](../../../../README.md) for the documentation hub, [`../README.md`](../README.md) for the role collection overview, and [`../../README.md`](../../README.md) for Ansible guidance.

## Purpose

Ensure the QEMU guest agent is installed and running on supported virtual machines, and that the hypervisor can't read files through it any more.

## Status

Active supporting role for guests running under KVM/QEMU virtualization.

## What it does

- installs the `qemu-guest-agent` package when the host is detected as `kvm` or `qemu`
- enables and starts the `qemu-guest-agent` service on those guests
- blocks the agent's file reads (`qemu_guest_agent_block_file_reads`, on by default; [rule](../../../../docs/specifications/access-specification.md#guest-file-reads)), in the family's own way:

  | Family | Where | What stays |
  |---|---|---|
  | Debian | `/etc/qemu/qemu-ga.conf` | `guest-exec`, the [way into a VM without SSH](../../../../docs/runbooks/vm-without-ssh.md) |
  | RedHat | `/etc/qemu-ga/grumpylab-rpcs.env`, which replaces the distribution's list | Ping, addresses, freeze, and shutdown. `guest-exec` was blocked there before |

## Notes

This role applies only to a KVM/QEMU guest by `ansible_facts.virtualization_type` and `virtualization_role`, so not to a hypervisor. The converge of a sandbox guest leaves the reads on, because the sandbox's tools read every guest's key again each time. It should remain a reusable baseline role rather than a workflow or orchestration layer.