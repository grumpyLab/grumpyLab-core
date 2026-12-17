# `qemu_guest_agent` role

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-15

> See [`README.md`](../../../../README.md) for the documentation hub, [`../README.md`](../README.md) for the role collection overview, and [`../../README.md`](../../README.md) for Ansible guidance.

## Purpose

Ensure the QEMU guest agent is installed and running on supported virtual machines.

## Status

Active supporting role for guests running under KVM/QEMU virtualization.

## What it does

- installs the `qemu-guest-agent` package when the host is detected as `kvm` or `qemu`
- enables and starts the `qemu-guest-agent` service on those guests

## Notes

This role applies only when `ansible_facts.virtualization_type` indicates a KVM/QEMU guest. It should remain a reusable baseline role rather than a workflow or orchestration layer.