# grumpyLab Architecture Specification

**Kind:** specification  
**Audience:** Operators, maintainers, contributors  
**Last updated:** 2026-12-14  
**Status:** Accepted baseline  
**Scope:** Architectural goals, intended outcomes, principles, and design biases  
**Normative:** Yes: the RFC 2119 and RFC 8174 keywords, in capitals, state what is required

> This document is the canonical architecture specification for `grumpyLab`.
> Use [`README.md`](../README.md) as the documentation hub, [`technical-specification.md`](./technical-specification.md) for implementation guidance, and [`data-specification.md`](./data-specification.md) for metadata and modeling details.

> This document is normative. The keywords **MUST**, **SHOULD**, **MAY**, and **MUST NOT** are to be interpreted in RFC 2119-style usage.

> Names and addresses here are those of the invented [example lab](./example-lab.yaml), such as `node01` for a hypervisor node. An installation keeps its own values in its configuration.

---

## Purpose and Scope

`grumpyLab` is a **Git-driven, automation-first home lab platform** built to support SRE education, operational discipline, and repeatable infrastructure management. This specification defines **why** the platform exists, **what outcomes it is intended to produce**, and **which architectural biases guide decisions**.

This document deliberately excludes tool-by-tool workflows, detailed runbooks, and schema-heavy metadata definitions. Those now live in the companion technical and data specifications.

---

## Documentation Standards and Consistency Expectations

The documentation set is part of the platform architecture and **MUST** remain internally consistent.

### Metadata expectations

Canonical documents under `docs/` and the repository `README.md` **SHOULD** include a short metadata block near the top containing:

- **Status**
- **Intended path**
- **Last updated**
- **Audience**
- **Scope**

For the canonical specifications, this metadata is effectively required because it clarifies document role and ownership. For lightweight scaffold READMEs, the full metadata block **MAY** be omitted if the file stays short and clearly points to the canonical source of truth.

### Consistency rules

Documentation authors **SHOULD** follow these rules:

1. keep one canonical home for each topic rather than duplicating normative guidance
2. place architectural intent in `architecture-specification.md`, implementation detail in `technical-specification.md`, schema/model detail in `data-specification.md`, account, access and secret rules in `access-specification.md`, and the AI-assisted delivery lifecycle in `ai-pdlc-specification.md`
3. update `Last updated` whenever a document’s meaning or operational guidance materially changes
4. use relative links and maintain cross-references to the canonical document for a topic
5. retire or redirect stale documents instead of leaving competing guidance in place
6. keep terminology consistent for `public`, `private`, `hybrid`, bootstrap order, and runtime placement

### Practical expectation

If a future documentation change introduces drift between architecture, technical procedures, and data-modeling guidance, the canonical specifications **MUST** be reconciled first and supporting READMEs updated immediately afterward.

---

## Goals and Intended Outcomes

The platform **MUST**:

1. serve as an implementation-ready environment for SRE learning and upskilling
2. remain automation-oriented and version-controlled
3. separate infrastructure provisioning, host convergence, orchestration, and runtime delivery
4. maintain explicit public, private, and hybrid trust boundaries
5. standardize service placement decisions through clear architectural rules
6. treat validation, observability, and recovery as first-class platform concerns

### Intended outcomes

A successful `grumpyLab` implementation produces these outcomes:

- infrastructure can be rebuilt or reasoned about from Git history
- foundational dependencies remain understandable and recoverable under partial failure
- service placement choices are driven by risk, dependency, and operational clarity
- operators can distinguish clearly between provisioning, configuration management, orchestration, and runtime delivery
- documentation reflects the actual operating model instead of mixing aspiration with implementation detail

### Non-goals

The platform is **not** intended to:

- force all workloads into Kubernetes
- treat containers as the correct runtime for every service
- normalize one-off manual host configuration
- make public services depend on private identity systems
- optimize first for novelty over operational clarity

---

## Architectural Principles

### Core principles

- **Infrastructure as Code first**
- **Everything automated and version-controlled**
- **Separation of concerns is mandatory**
- **Metadata drives consistency and reuse**
- **Foundational dependencies SHOULD remain simple and independently recoverable**
- **Runtime placement SHOULD reflect failure-domain impact**
- **Every service MUST have an operational model, not just a deployment artifact**

### Architecture boundaries

`grumpyLab` distinguishes between four questions:

| Concern | Primary question |
|---|---|
| Provisioning | What infrastructure should exist? |
| Configuration management | How should a node converge? |
| Orchestration | How should changes be coordinated across systems or time? |
| Runtime delivery | Where and how should workloads run? |

This distinction is foundational to the repo layout and operating model.

---

## Layered Operating Model

The platform is built and recovered in dependency layers. A layer depends only on lower-numbered layers. The ordered paths through them (build from scratch, failure recovery, and AI-PDLC enablement), their components, and their status are in [`bootstrap-order.md`](./bootstrap-order.md).

| Layer | Purpose |
|---|---|
| L0 Operator toolbox | Containerized tooling and secret access from which every other layer is built and recovered |
| L1 Shared storage foundation | NFS from a storage appliance (`nas01`) on the isolated file-services segment |
| L2 Virtualization | Standalone Proxmox VE nodes (`node01` / `node02` / `node03`) |
| L3 Network and policy | An OPNsense HA pair (`fw01a` / `fw01b`) and segment gateways |
| L4 Images and provisioning | Cloud templates and Terraform (ADR-005) |
| L5 Foundational services | Private DNS, then identity (ADR-003, ADR-006) |
| L6 Configuration convergence | Ansible baselines for every host |
| L7 Observability | Metrics, logs, alerts, and blackbox checks |
| L8 Runtime delivery | Podman, Kubernetes, and Argo CD; certificates |
| L9 Day-2 operations | Rundeck and supporting automation: patching, backups, and drills |

The [base of every Linux host](./technical-specification.md#base-configuration) is applied as part of building that host, at whatever layer it belongs to: a DNS server in L5 gets it when it is built, and does not wait for L6. The converge layers of Ansible (base, platform, service, site) order the work on one host and are separate from L0-L9 ([technical specification](./technical-specification.md#converge-layers)).

In steady state, L3 enforces network policy for every other layer. During bootstrap or disaster recovery, however, L0 through L2 **MUST** come first so the firewall VMs have somewhere to run. Public DNS and Secrets Manager are SaaS dependencies outside the chain, and the agent sandbox (ADR-008) **MUST NOT** be on the recovery path.

---

## Designations and Trust Model

Every service **MUST** declare one of the following designations:

| Designation | Meaning |
|---|---|
| `public` | Internet-facing resources and services |
| `private` | Internal-only systems and services |
| `hybrid` | Services that span both public and private concerns |

Canonical examples of **hybrid** concerns include **DNS**, **email**, and some ingress or observability paths that bridge trust zones.

The private environment is intentionally segmented into multiple trust zones. At the architectural level, this segmentation exists to:

- limit blast radius
- separate management paths from exposed or experimental workloads
- preserve recoverability of foundational services
- isolate storage traffic where protocols or operational risk justify it

---

## Service Placement and Runtime Bias

### Foundational bias

Foundational services such as **DNS**, **LDAP**, and similar control-plane dependencies are **biased to virtual machines** rather than avoidable container chains.

This bias exists because such services benefit from:

- simpler recovery sequencing
- clearer lifecycle ownership
- reduced dependency recursion during outages

### Non-foundational bias

Non-foundational private services are generally **biased to Podman or Kubernetes** when containerization improves lifecycle management, packaging, or portability.

Examples include observability tools, routine utilities, and application-adjacent services that are useful but not required to bring the base platform back online.

### Tradeoff note

These runtime choices are biases, not absolutes. A different placement **MAY** be appropriate when justified by reliability, security, performance, or operational simplicity.

### Redundancy

Unlike the runtime biases above, the number of instances is a rule:

- A redundant service that is built or rebuilt **MUST** run two instances, not three. A third instance or service name that exists from before is retired when the service is rebuilt, not when its DNS moves.
- Private DNS is the one exception and **MUST** run three servers: two primary-segment VMs (`infra01` as `ns1`, primary; `infra02` as `ns2`, secondary) and one in the DMZ (`dmz-dns01` as `ns3`, secondary).

The foundation VMs that carry DNS and LDAP are defined in the configuration's `hosts/infra/infra-vms.yaml`.

### Migrating existing systems

While a framework-managed system replaces an existing one:

- Until the replacement is promoted and live, the existing system's live state **MUST** be treated as the source of truth. Repository data describing it is a copy that **MAY** drift.
- Whether a name, address, or other resource is in use **MUST** be checked read-only against the live system, never against the repository copy.
- A drift check of the repository copy against the live system **MUST** precede seeding the replacement from that copy.
- The rule ends for a system when its replacement is promoted and live; from then on the repository is the source of truth.

Each migration records its instance of this rule in its work backlog: which live system is the reference, and until when.

---

## Repositories

The platform is divided between repositories by what they hold, not by who may reach a service:

| Repository | Visibility | Holds |
|---|---|---|
| The core | Public | Rules, roles, playbooks, Terraform modules, tools, and the example lab's names. No fact of any one installation. |
| The example configuration | Public | An invented installation in the configuration's layout, marked as an example, to start from. Targets that reach a live system refuse it. |
| An installation's configuration | Private | Everything that describes that installation: hosts, addresses, inventory, decision records, and its tickets. It names the core commit it uses. |

- **Designations don't decide the repository.** A `public` service's facts are as private as any other's; what may be published is a rule of the [data specification](./data-specification.md#publication).
- **Shareable components** get a repository of their own, named `grumpyLab-<kind>-<name>`, once they are useful without the platform, testable alone, and need releases of their own. Until then they stay in the core.
- A change that needs both sides goes to the core first, then to the configurations.

---

## Design Biases and Tradeoffs

`grumpyLab` explicitly favors:

- **clarity over novelty**
- **recoverability over maximal abstraction**
- **documented boundaries over informal convention**
- **tool specialization over one-tool-does-everything designs**

Specific tradeoffs include:

1. **Segmentation influenced by protocol reality**  
   Continued use of **NFSv3** has influenced the current multi-segment network design. Dual-homed storage and multi-homed hypervisors increase complexity, but they preserve isolation and operational clarity.

2. **VM bias for foundational services**  
   Foundational services are intentionally kept close to the recovery path rather than placed deep inside secondary orchestration dependencies.

3. **Automation-first governance**  
   The repo prioritizes Git-reviewed, repeatable workflows rather than ad hoc operator state, even when manual action might feel faster in the moment.

4. **Separation of design, implementation, and data modeling**  
   Architecture guidance, technical procedures, and metadata schemas are now maintained separately to reduce drift and ambiguity.

---

## Security and Trust Boundaries

The platform **MUST** preserve explicit trust boundaries between management, storage, workload, DMZ, and untrusted paths.

Security expectations include:

- least-privilege access control
- deny-by-default boundaries where trust changes
- separation of human and machine identities
- automated baseline hardening for hosts
- secure handling of secrets and credentials

Public-service authentication **MUST NOT** depend on private identity availability.

The rules that implement this for accounts, access and secrets are in the [access specification](./access-specification.md).

### Source-Control Secret Exposure Controls

Because this platform is Git-driven, secret leakage prevention in source control is part of the trust-boundary model.

Architecture expectations:

- repository changes **MUST** be guarded by automated secret leak prevention in both local commit flow and CI review flow
- controls **MUST** fail closed on findings before merge for protected branches
- secret scanning controls **MUST** prioritize pre-public history safety as part of release readiness
- architecture guidance here **MUST** defer implementation details to [`technical-specification.md`](./technical-specification.md)

---

## Architectural Decision Summary

| ADR | Decision | Status |
|---|---|---|
| `ADR-001` | Public and private naming stay explicitly separated | Accepted |
| `ADR-002` | Every service declares `public`, `private`, or `hybrid` | Accepted |
| `ADR-003` | Foundational services are biased to VMs | Accepted |
| `ADR-004` | Non-foundational private services are biased to Podman or Kubernetes | Accepted |
| `ADR-005` | VMs are provisioned through IaC and hosts are maintained through automated configuration management | Accepted |
| `ADR-006` | DNS remains Git-reviewed and repo-owned | Accepted |
| `ADR-007` | Private RFC1918 segments act as explicit trust zones | Accepted |
| `ADR-008` | Agents mutate infrastructure only inside a disposable nested Proxmox VE sandbox behind an operator-owned firewall; VM templates are catalog-driven and selected by tags | Accepted |
| `ADR-009` | Private identity runs on OpenLDAP, on the two foundation VMs that also serve DNS | Accepted |
| `ADR-010` | The platform is three repositories: a public core, a public example configuration, and an installation's private configuration; shareable components get repositories of their own | Accepted |

---

## Final Normative Summary

The architecture defined here preserves these core truths:

- an installation has one **public** domain and one **private** domain, kept apart (in the example lab `example.net` and `lab.example.net`)
- the core holds no fact of one installation; each installation keeps its own in its configuration
- services **MUST** be classified as `public`, `private`, or `hybrid`
- the platform **MUST** stay automation-first and Git-driven
- foundational services are **biased to VMs** for recovery and lifecycle clarity
- redundant services run **two** instances; private DNS runs **three**
- while a system is migrated, its live state is the source of truth until the replacement is promoted and live
- non-foundational private services are **biased to Podman or Kubernetes** where appropriate
- provisioning, configuration management, orchestration, runtime delivery, and metadata modeling **MUST NOT** be collapsed into one concern
- observability, validation, and recovery are part of the architecture, not afterthoughts
- local pre-commit and CI secret scanning are mandatory controls before public release
