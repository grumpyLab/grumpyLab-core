# The Core's Decisions

**Kind:** record  
**Status:** Accepted  
**Intended path:** `docs/decisions/core.md`  
**Last updated:** 2026-12-14  
**Audience:** Operators, maintainers, contributors  
**Scope:** Why the core's architectural decisions were made. The decisions themselves are summarized in the [architecture specification](../architecture-specification.md#architectural-decision-summary); an installation keeps its own records, with its facts, in its private configuration.

Each entry gives the decision, the reasons, and what it costs. Names are those of the invented [example lab](../example-lab.yaml).

## ADR-001: Public and private names stay apart

**Decision.** An installation has one public domain (`example.net`) and one private domain (`lab.example.net`). No private name is published in the public zone.

**Why.** Internal names say what runs where; kept out of public DNS, they tell an outsider nothing. Each zone can change on its own schedule, with its own provider.

**Cost.** A service reached from both sides needs a name in each zone, and the two have to be kept in step: the `hybrid` designation (ADR-002) marks those.

## ADR-002: Every service declares a designation

**Decision.** Every service is `public`, `private` or `hybrid`.

**Why.** Placement, firewall rules, identity and DNS all depend on who can reach a service. Declared once, they follow from it instead of being guessed in each place.

**Cost.** One field per service, and a review when a service's reach changes. The designation says nothing about publication: whether a file is published is a separate rule.

## ADR-003: Foundational services are biased to VMs

**Decision.** DNS, the directory and similar services that the rest depends on run on VMs, not in container platforms.

**Why.** During recovery they come back first, so they must not depend on a container runtime, an orchestrator or the network storage that those need. A VM has a simple lifecycle, and its failure is easy to reason about.

**Cost.** Heavier per service than a container, and patched as a host. A bias, not a rule: a different placement may be justified.

## ADR-004: Other private services are biased to Podman or Kubernetes

**Decision.** Non-foundational private services run in containers where that helps their lifecycle.

**Why.** Packaging, upgrades and rollbacks become uniform, and many services share few hosts.

**Cost.** A container platform to run and recover, which is why it stays off the recovery path of ADR-003.

## ADR-005: VMs come from infrastructure as code, hosts from configuration management

**Decision.** Terraform provisions VMs from cloud templates; Ansible converges hosts in layers (base, platform, service).

**Why.** A host can then be rebuilt from Git, and its state reasoned about from the repository. Separating provisioning from convergence keeps each tool to the job it does well.

**Cost.** Every manual change is drift until it is brought into the code. Hosts built before the framework stay outside it until they are rebuilt.

## ADR-006: DNS is reviewed in Git

**Decision.** Zones live in the configuration and change through octoDNS, after a plan is reviewed.

**Why.** DNS mistakes take everything with them, and a reviewed diff is the cheapest guard. The same source serves the public provider and the private servers.

**Cost.** No quick edits on a server; a server's live records are a seeded copy that only octoDNS updates.

## ADR-007: Private segments are trust zones

**Decision.** The private network is divided into segments with different trust (management, file services, private workloads, DMZ, IoT), with deny-by-default between them where trust changes.

**Why.** A compromised or experimental workload then reaches only what its segment may, and storage traffic stays isolated.

**Cost.** Multi-homed hypervisors and storage, more firewall rules, and gateways to keep highly available.

## ADR-008: Agents change infrastructure only in a disposable sandbox

**Decision.** Agents create, change and destroy VMs only inside a nested Proxmox VE host behind a firewall that the operator owns. Templates come from a catalog and are selected by tags.

**Why.** Agents can then build and test at full speed without being able to touch what runs, and a broken sandbox is rebuilt rather than repaired. Selecting templates by tags keeps promotion from renumbering anything.

**Cost.** A nested host to maintain and rebuild; tests in it don't prove performance or the real hardware.

## ADR-009: Private identity runs on OpenLDAP

**Decision.** The directory is OpenLDAP, built by the framework, on the two foundation VMs that also serve DNS, each replicating the other.

**Why.** It is small, runs on the same Debian base as the rest, and comes back from a template, a converge and its latest export. Hosts keep local files first, so losing the directory never locks out the accounts that recovery needs.

**Cost.** No built-in Kerberos or certificate authority: certificates come from outside, and NFS with Kerberos would need a separate service later.

## ADR-010: Three repositories

**Decision.** The platform is a public core, a public example configuration, and each installation's private configuration. A configuration names the core commit it uses; the core names no configuration. Shareable components get repositories of their own once they stand alone.

**Why.** Rules and code can be shared and reviewed in public while an installation's facts, state and weaknesses stay private. The example shows a newcomer the layout to start from. Pinning the core in the configuration lets each side change without waiting for the other.

**Cost.** A change that needs both sides takes two pull requests, core first. Rejected: a Git submodule (incomplete in worktrees), the private repository inside the public one (one `git add` from publication), and copied files (nobody could tell which copy counts).
