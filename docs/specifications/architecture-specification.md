# grumpyLab Architecture Specification

**Kind:** specification  
**Audience:** Operators, maintainers, contributors  
**Last updated:** 2026-12-28  
**Status:** Accepted baseline  
**Scope:** Architectural goals, intended outcomes, principles, and design biases  
**Normative:** Yes: the RFC 2119 and RFC 8174 keywords, in capitals, state what is required

> This document is the canonical architecture specification for `grumpyLab`.
> Use [`README.md`](../../README.md) as the documentation hub, [`technical-specification.md`](./technical-specification.md) for implementation guidance, and [`data-specification.md`](./data-specification.md) for metadata and modeling details.

> This document is normative. The keywords **MUST**, **SHOULD**, **MAY**, and **MUST NOT** are to be interpreted in RFC 2119-style usage.

> Names and addresses here are those of the invented [example lab](../example-lab.yaml), such as `node01` for a hypervisor node. An installation keeps its own values in its configuration.

---

## Purpose and Scope

`grumpyLab` is a **Git-driven, automation-first home lab platform** built to support SRE education, operational discipline, and repeatable infrastructure management. This specification sets the platform's goals, principles, layers, designations, placement rules and repositories. Tool workflows are in the [technical specification](./technical-specification.md), data models in the [data specification](./data-specification.md), and the operator's steps in runbooks. Why the platform exists and what it trades off, for people, is in the explanation [`why.md`](../why.md).

---

## Documentation Standards and Consistency Expectations

The documentation set is part of the platform architecture and **MUST** remain internally consistent.

### Metadata expectations

Every document **MUST** start with the header block that the data specification defines, and **MUST** say its kind ([document kinds](./data-specification.md#document-kinds)).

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

A `grumpyLab` installation **SHOULD** produce these outcomes:

- infrastructure can be rebuilt or reasoned about from Git history
- foundational dependencies remain understandable and recoverable under partial failure
- service placement choices are driven by risk, dependency, and operational clarity
- operators can distinguish clearly between provisioning, configuration management, orchestration, and runtime delivery
- documentation reflects the actual operating model instead of mixing aspiration with implementation detail

### Non-goals

The platform **MUST NOT**:

- force all workloads into Kubernetes
- treat containers as the correct runtime for every service
- normalize one-off manual host configuration
- make public services depend on private identity systems
- optimize first for novelty over operational clarity

---

## Architectural Principles

### Core principles

- **Infrastructure MUST be defined as code first.**
- **Everything MUST be automated and version-controlled.**
- **Concerns MUST be kept separate** (the four below).
- **Metadata SHOULD drive consistency and reuse.**
- **Foundational dependencies SHOULD remain simple and independently recoverable**
- **Runtime placement SHOULD reflect failure-domain impact**
- **Every service MUST have an operational model, not just a deployment artifact**
- **Every VM and container MUST be disposable** ([below](#disposable-hosts))

### Disposable hosts

Every VM and every container is disposable: losing one costs a rebuild, never knowledge that lived only on it.

- Every VM and container **MUST** be rebuildable by automation from the repositories and the configuration, with no hand step between the start of the build and a host that serves, except as in the table below. This covers the platform's own VMs, the agent hosts, and the sandbox host and its guests.
- A secret **MUST NOT** be placed on a host by hand, and a host **MUST NOT** be the only place of a secret that the next build needs. What a host needs is written by its converge or deployment, from the secrets manager or `.env` by the [secrets convention](./access-specification.md#secrets-manager-integration), or handed over from the host that made it.
- **What a host makes itself** and nobody has to keep (an SSH host key, a TLS private key, the [DNS update key](./access-specification.md#the-dns-update-key)) is made again by the rebuild. A key that others trust for longer, as the DNSSEC signing keys, has a copy on another host, and the rebuild brings it back ([the signing keys](./technical-specification.md#dnssec-signing-keys)).
- An approved rebuild **MUST NOT** need a hand step to trust again what the host made again: its SSH host keys in the pinned `known_hosts`, and any TLS pin. Either the rebuild's own automation updates that trust, or the trust rests on something that outlives the rebuild, such as a CA that signs host keys. Which of the two is open ([grumpyLab-core#253](https://github.com/grumpyLab/grumpyLab-core/issues/253)).
  - **Not yet:** pinning an SSH host key again still has a hand step. After the rebuild, `make host-key-repin REPIN_HOST=<fqdn>` reads the new key through the guest agent and opens a held pull request with it; the operator compares the fingerprint and merges. Sandbox guests and template build VMs are pinned by their tooling.
  - **Nor for an automation host's own keys:** hosts accept the new key for Ansible's login only after a pull request with its public half is merged, and an administrator of the configuration's repository adds its new deploy key on GitHub ([its rules](./access-specification.md#ansibles-login-and-rundeck)).

Outside the rule, each with its handling:

| Outside the rule | How it is handled |
|---|---|
| Data: the directory's entries, people's password hashes, zone contents, application data | Not part of the build. After a rebuild it is copied from the other server of a pair (the directory, DNS secondaries), or restored from a backup ([backup jobs](./technical-specification.md#backup-jobs)) by the documented steps |
| Physical devices: the Proxmox nodes and the firewalls | Not disposable. Their `root` passwords are kept by the operator outside the repository ([classes of secret](./access-specification.md#classes-of-secret)) |
| The secrets manager's own machine token (`BWS_ACCESS_TOKEN`) | In the operator's `.env`; it is how every other secret is read |
| One-time steps at an outside service (creating a GitHub App, a provider token, a Proxmox token) | The operator makes it. Where the [access specification](./access-specification.md#reissuable-secrets) lets it be stored, it is in the secrets manager or `.env`, and the build uses it from there with no further hand step |
| An agent host's own credentials (its GitHub App key, its secrets-manager token), which are [recreated, not stored](./access-specification.md#reissuable-secrets) | After a rebuild, the operator issues new ones and installs them with their targets (`make agent-github-key`, `make agent-secrets-token`) |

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

The platform is built and recovered in dependency layers. A layer **MUST** depend only on lower-numbered layers. The ordered paths through them (build from scratch, failure recovery, and AI-PDLC enablement), their components, and their status are in [`bootstrap-order-specification.md`](./bootstrap-order-specification.md).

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

Foundational services such as **DNS**, **LDAP**, and similar control-plane dependencies **SHOULD** run on virtual machines rather than in avoidable container chains.

This bias exists because such services benefit from:

- simpler recovery sequencing
- clearer lifecycle ownership
- reduced dependency recursion during outages

### Non-foundational bias

Non-foundational private services **SHOULD** run on Podman or Kubernetes when containerization improves lifecycle management, packaging, or portability.

The files of a container on a Podman host **MUST** lie only in the [pod layout](./technical-specification.md#the-pod-layout), so that the host holds nothing that belongs to one service alone.

Examples include observability tools, routine utilities, and application-adjacent services that are useful but not required to bring the base platform back online.

### Tradeoff note

These runtime choices are biases, not absolutes. A different placement **MAY** be appropriate when justified by reliability, security, performance, or operational simplicity.

### Redundancy

Unlike the runtime biases above, the number of instances is a rule:

- A redundant service that is built or rebuilt **MUST** run two instances, not three. A third instance or service name that exists from before **MUST** be retired when the service is rebuilt, not when its DNS moves.
- Private DNS is the one exception and **MUST** run three servers: two primary-segment VMs (`infra01` as `ns1`, primary; `infra02` as `ns2`, secondary) and one in the DMZ (`dmz-dns01` as `ns3`, secondary).

The foundation VMs that carry DNS and LDAP are defined in the configuration's `hosts/infra/infra-vms.yaml`.

### Migrating existing systems

While a framework-managed system replaces an existing one:

- Until the replacement is promoted and live, the existing system's live state **MUST** be treated as the source of truth. Repository data describing it is a copy that **MAY** drift.
- Whether a name, address, or other resource is in use **MUST** be checked read-only against the live system, never against the repository copy.
- A drift check of the repository copy against the live system **MUST** precede seeding the replacement from that copy.
- The rule ends for a system when its replacement is promoted and live; from then on the repository is the source of truth.

Each migration **MUST** record its instance of this rule in its work backlog: which live system is the reference, and until when.

---

## Repositories

The platform is divided between repositories by what they hold, not by who may reach a service:

| Repository | Visibility | Holds |
|---|---|---|
| The core | Public | Rules, roles, playbooks, Terraform modules, tools, and the example lab's names. No fact of any one installation. |
| The example configuration | Public | An invented installation in the configuration's layout, marked as an example, to start from. Targets that reach a live system refuse it. |
| An installation's configuration | Private | Everything that describes that installation: hosts, addresses, inventory, decision records, and its tickets. It names the core commit it uses. |

- **Designations don't decide the repository.** A `public` service's facts are as private as any other's; what may be published is a rule of the [data specification](./data-specification.md#publication).
- **Shareable components** **SHOULD** get a repository of their own, named `grumpyLab-<kind>-<name>`, once they are useful without the platform, testable alone, and need releases of their own. Until then they stay in the core.
- A change that needs both sides **MUST** go to the core first, then to the configurations.

---

## Design Biases and Tradeoffs

When choices conflict, a design **SHOULD** favor:

- **clarity over novelty**
- **recoverability over maximal abstraction**
- **documented boundaries over informal convention**
- **tool specialization over one-tool-does-everything designs**

The tradeoffs that follow from them, such as the multi-segment network that NFSv3 shaped, are explained in [`why.md`](../why.md#the-choices-that-shape-it).

---

## Security and Trust Boundaries

The platform **MUST** preserve explicit trust boundaries between management, storage, workload, DMZ, and untrusted paths.

The platform **MUST** have:

- least-privilege access control
- deny-by-default boundaries where trust changes
- separation of human and machine identities
- secure handling of secrets and credentials

Hosts **SHOULD** get automated baseline hardening: SHOULD, because the [base](./technical-specification.md#base-configuration) lists hosts without it, each with its reason.

Public-service authentication **MUST NOT** depend on private identity availability.

The rules that implement this for accounts, access and secrets are in the [access specification](./access-specification.md).

### Source-Control Secret Exposure Controls

Because this platform is Git-driven, secret leakage prevention in source control is part of the trust-boundary model:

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

The rules above, in short:

- an installation **MUST** have one **public** domain and one **private** domain, kept apart (in the example lab `example.net` and `lab.example.net`)
- the core **MUST NOT** hold a fact of one installation; each installation keeps its own in its configuration
- services **MUST** be classified as `public`, `private`, or `hybrid`
- the platform **MUST** stay automation-first and Git-driven
- every VM and container **MUST** be rebuildable by automation, and no secret is placed on one by hand ([disposable hosts](#disposable-hosts))
- foundational services **SHOULD** run on VMs, for recovery and lifecycle clarity
- redundant services **MUST** run **two** instances; private DNS runs **three**
- while a system is migrated, its live state **MUST** be treated as the source of truth until the replacement is promoted and live
- non-foundational private services **SHOULD** run on Podman or Kubernetes where that helps
- provisioning, configuration management, orchestration, runtime delivery, and metadata modeling **MUST NOT** be collapsed into one concern
- observability, validation, and recovery **MUST** be part of the architecture, not afterthoughts
