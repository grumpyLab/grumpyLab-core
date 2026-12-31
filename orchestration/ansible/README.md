# Ansible in `grumpyLab`

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-23

| Here | What |
|---|---|
| [`roles/`](roles/README.md) | What makes one host, or one kind of host, converge: configuration management |
| `playbooks/` | Which roles a host gets, and ordered work across hosts: orchestration. Tests and validations of hosts are here too |
| [`layers.yml`](layers.yml) | Each role and playbook with its layer: base, platform or service |
| `inventory.yml` | Reads the configuration's inventory (`metadata/inventory/`) |
| `requirements.yml` | The collections, pinned |

- **Configuration management or orchestration:** [repository structure](../../docs/specifications/repository-structure-specification.md#configuration-management-vs-orchestration).
- **The rules for layers, paths and the base:** [technical specification](../../docs/specifications/technical-specification.md#converge-layers).

To add one:

- **A role:** put it in `layers.yml`. A role for the base needs the operator's approval.
- **A platform or service playbook:** check the settings first, then import the next lower layer that its hosts have, with the same host pattern as its own play, then apply its own roles.
