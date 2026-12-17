# Repository Structure

**Kind:** specification  
**Audience:** Contributors, maintainers, operators  
**Last updated:** 2026-12-12  
**Status:** Active contributor guide  
**Scope:** Repository placement guidance, concern boundaries, and decision rules  
**Normative:** Yes: the RFC 2119 and RFC 8174 keywords, in capitals, state what is required

> Use [`README.md`](../README.md) as the navigation hub, [`architecture-specification.md`](./architecture-specification.md) for architectural intent, and [`technical-specification.md`](./technical-specification.md) for the implementation baseline, and [`access-specification.md`](./access-specification.md) for accounts, access and secrets. This specification says where each concern lives.

`grumpyLab` is organized by concern so contributors can quickly tell the difference between **what exists**, **how a node should look**, and **how changes are coordinated**.

## Top-level concerns

Each concern **MUST** live in its top-level directory:

- `iac/` — declarative infrastructure state and provisioning
- `orchestration/` — cross-system workflows, GitOps sync, and day-2 jobs
- `services/` — runtime service definitions, DNS, Kubernetes, container layouts, and bootstrap operator scaffolding
- `hosts/` — private host metadata plus public provider-oriented host references
- `virtual-machines/` — VM templates, roles, and instance definitions
- `metadata/` — inventories, shared config, naming standards, and overrides

## Configuration management vs orchestration

These concepts are related, but they are not the same.

### Configuration management

Configuration management is about making a **single host** or **reusable host role** converge to a desired state.

Typical examples:

- installing packages
- creating users
- rendering config files
- enabling services
- hardening a node
- applying common baselines to Proxmox, Synology-adjacent Linux hosts, Kubernetes nodes, or Podman hosts

In `grumpyLab`, this is primarily represented by:

- `orchestration/ansible/roles/`
- Ansible task logic that configures a node or role idempotently
- host and VM facts from `hosts/`, `virtual-machines/`, and `metadata/`

### Orchestration

Orchestration is about coordinating **when**, **where**, and **in what order** changes happen across systems.

Typical examples:

- bootstrapping infrastructure in stages
- sequencing multi-host playbooks
- coordinating GitOps deployment waves
- running patch and maintenance jobs
- handling operational workflows over time

In `grumpyLab`, this is primarily represented by:

- `orchestration/argocd/`
- `orchestration/rundeck/`
- `orchestration/ansible/playbooks/` when they coordinate multiple systems or ordered workflows

## Repo-specific tool mapping

| Concern | Main question | Typical tools | Primary repo location |
|---|---|---|---|
| Provisioning / IaC | What infrastructure should exist? | Terraform | `iac/terraform/` |
| Configuration management | How should a node be configured? | Ansible roles and idempotent host tasks | `orchestration/ansible/roles/` |
| Orchestration | How should changes be coordinated across systems? | Argo CD, Rundeck, ordered Ansible playbooks | `orchestration/` |
| Runtime services | What workloads should run? | Kubernetes manifests, container definitions, DNS zones | `services/` |
| Facts and inventory | What systems exist and how are they categorized? | YAML metadata and inventory | `hosts/`, `virtual-machines/`, `metadata/` |

## Placement rules

- What configures a node **MUST** be configuration management (roles).
- What coordinates several systems or ordered steps **MUST** be orchestration.
- What describes what exists **MUST** go under `metadata/`, `hosts/` or `virtual-machines/`.
- What declares a workload or service endpoint **MUST** go under `services/`.
- Hypervisor metadata **MUST** be named for what it describes: standalone names for independent nodes, and `*cluster*.yaml` only for clustered hypervisors.
- `metadata/inventory/` **SHOULD** stay minimal: grouping, connection endpoints, and only the Ansible variables that execution needs. Richer architectural facts **SHOULD NOT** be in the inventory unless Ansible needs them.

## Short decision tree

The placement rules, as questions:

```text
Start
│
├─ Are you defining infrastructure that should exist?
│  └─ Yes → `iac/`
│
├─ Are you describing hosts, VMs, networks, inventory, or shared facts?
│  └─ Yes → `metadata/`, `hosts/`, or `virtual-machines/`
│
├─ Are you defining a service, DNS record, manifest, or container workload?
│  └─ Yes → `services/`
│
├─ Are you configuring a node to reach a desired state?
│  └─ Yes → configuration management → usually `orchestration/ansible/roles/`
│
└─ Are you coordinating ordered steps across systems or over time?
   └─ Yes → orchestration → `orchestration/ansible/playbooks/`, `orchestration/argocd/`, or `orchestration/rundeck/`
```

## Practical interpretation in this repo

- **Terraform** provisions Proxmox-facing infrastructure and related building blocks.
- **Ansible roles** handle configuration management.
- **Ansible playbooks** may act as orchestration when they coordinate role application across multiple host groups. Each role and converge playbook belongs to one [converge layer](./technical-specification.md#converge-layers), listed in `orchestration/ansible/layers.yml`.
- **Argo CD** orchestrates continuous GitOps deployment into Kubernetes.
- **Rundeck** orchestrates day-2 operations such as patching, reboots, backups, and maintenance.
- **OctoDNS** manages declarative DNS data; it is configuration/data management rather than orchestration.

This separation is intended to make it obvious where infrastructure ends, where node configuration begins, and where higher-level operational workflows should live.
