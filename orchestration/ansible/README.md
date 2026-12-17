# Ansible in `grumpyLab`

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-15

> See [`README.md`](../../README.md) for the documentation hub, [`docs/technical-specification.md`](../../docs/technical-specification.md#configuration-management-vs-orchestration) for the implementation guidance, and the configuration's `metadata/inventory/README.md` for the inventory source-of-truth model.

Ansible serves **two related but distinct purposes** in this repository.

## 1. Configuration management

Use Ansible for configuration management when the goal is to make a host or host role converge to a desired state.

Typical examples:

- package installation
- baseline OS configuration
- service enablement
- hardening
- kubelet / Podman / utility host setup

Prefer placing reusable logic in:

- `roles/`

## 2. Orchestration

Use Ansible for orchestration when the playbook is coordinating **ordered actions across host groups**.

Typical examples:

- bootstrap sequences
- storage-before-cluster workflows
- staged cluster preparation
- multi-host maintenance runs

Prefer placing workflow-oriented logic in:

- `playbooks/`

## Converge layers

Each role and converge playbook belongs to one layer: base, platform or service. [`layers.yml`](layers.yml) lists them, and the [technical specification](../../docs/technical-specification.md#converge-layers) has the rules. To add one:

- **A role:** put it in `layers.yml`. A role for the base needs the operator's approval.
- **A platform or service playbook:** check the settings first, then import the next lower layer that its hosts have, with the same host pattern as its own play, then apply its own roles.

## Rule of thumb

- If the logic is reusable and host-focused, it is **configuration management**.
- If the logic coordinates sequence, dependency, or timing across systems, it is **orchestration**.

## Mini decision tree

```text
Is the task making one node or one reusable role converge?
└─ Yes → put the reusable logic in `roles/`

Is the task sequencing steps across multiple hosts or groups?
└─ Yes → put the workflow in `playbooks/`
```

The inventory in `metadata/inventory/` should remain minimal and contain only grouping, connection endpoints, and small Ansible-specific execution details.

Playbooks never assume that the configuration is in this checkout. They name every repository path through `lookup('grumpylab_path', 'metadata/...')`, and `inventory.yml` reads the configuration's inventory; both follow `GRUMPYLAB_CONFIG_DIR` ([configuration tree](../../docs/data-specification.md#configuration-tree)). Roles get paths and values passed in and look nothing up.

## SaltStack migration note

A starter migration pack derived from the legacy SaltStack configuration has been added:

- configuration-management roles under `roles/`
- orchestration playbooks such as `playbooks/orchestrate-package-maintenance.yml` and `playbooks/orchestrate-reboots.yml`
