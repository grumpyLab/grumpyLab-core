# Repository Structure

**Kind:** specification  
**Audience:** Agents, contributors, maintainers, operators  
**Last updated:** 2026-12-25  
**Status:** Accepted  
**Scope:** Every top-level folder of the core and of a configuration, what belongs in it, and the placement rules  
**Normative:** Yes: the RFC 2119 and RFC 8174 keywords, in capitals, state what is required

> Use [`README.md`](../../README.md) as the navigation hub, [`architecture-specification.md`](./architecture-specification.md) for architectural intent, and [`technical-specification.md`](./technical-specification.md) for the implementation baseline, and [`access-specification.md`](./access-specification.md) for accounts, access and secrets. This specification says where each concern lives.

`grumpyLab` is organized by concern so contributors can quickly tell the difference between **what exists**, **how a node should look**, and **how changes are coordinated**.

## Top-level folders

Every file **MUST** be in the folder for its concern. A top-level folder that isn't in this table **MUST NOT** be added without a change here, which the operator approves. `tests/test_repo_structure.py` compares the table with the core's folders and with the paths a configuration may have.

"Side" says which tree has the folder: the core, a configuration, or both. Which paths inside it are the configuration's is in the [data specification](./data-specification.md#configuration-tree).

| Folder | Side | What belongs in it |
|---|---|---|
| `docs/` | both | Documents, by their [kind](./data-specification.md#document-kinds). The specifications are in the core only, in `docs/specifications/`; runbooks are in `docs/runbooks/`. |
| `hosts/` | configuration | The machines that exist or are planned, physical and virtual, and what they are |
| `iac/` | both | Infrastructure as code: Terraform modules in the core, the environments that use them in the configuration |
| `metadata/` | both | Facts and shared settings that tools read: configuration, inventory, networks, naming, and the sizes and images of VMs |
| `orchestration/` | core | Ansible roles and playbooks, Argo CD and Rundeck. Playbooks that test or validate a host are here too, beside the roles they use. |
| `scripts/` | core | Commands and the modules they import. No tests. |
| `secrets/` | both | The README is the core's, and all that is in Git. The key folder is the configuration's, never the core's: `<configuration checkout>/secrets/runtime`, where tools write and read key files. It is ignored by Git and **MUST NOT** be committed. |
| `services/` | both | What runs: DNS, container definitions, Kubernetes manifests |
| `tests/` | both | All automated tests that need no host, whatever they test, and the core's invented configuration (`tests/config`) |
| `.claude/`, `.github/` | both | What those tools read, at the place where they look for it: settings, hooks and workflows |
| `.devcontainer/` | core | The settings that open the core in the bootstrap toolbox |

The root holds only what a tool or a reader looks for there, such as `README.md`, `AGENTS.md`, `Makefile` and the ignore and lint settings.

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
- host and VM facts from `hosts/` and `metadata/`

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
| Facts and inventory | What systems exist and how are they categorized? | YAML metadata and inventory | `hosts/`, `metadata/` |
| Tooling | How is all this run and checked? | Commands, unit tests | `scripts/`, `tests/` |

## Placement rules

- What configures a node **MUST** be configuration management (roles).
- What coordinates several systems or ordered steps **MUST** be orchestration.
- A machine, physical or virtual, **MUST** be described under `hosts/`, in one place only. The [layout list](../../metadata/configuration-layout.tsv) has a folder for each kind of machine that the framework builds or runs on; `hosts/other/` is for the rest, such as a Windows VM or an older server that stays. When the framework takes one of them over, its entry moves to the folder of its kind. Other facts and shared settings **MUST** go under `metadata/`.
- What declares a workload or service endpoint **MUST** go under `services/`.
- A command, and a module that only commands import, **MUST** go under `scripts/`; a unit test **MUST** go under `tests/`, never beside what it tests.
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
├─ Are you describing a machine, physical or virtual?
│  └─ Yes → `hosts/`
│
├─ Are you describing networks, inventory, naming, or shared facts and settings?
│  └─ Yes → `metadata/`
│
├─ Are you defining a service, DNS record, manifest, or container workload?
│  └─ Yes → `services/`
│
├─ Are you writing a command that people, agents or make run?
│  └─ Yes → `scripts/`, and its unit tests in `tests/`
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
