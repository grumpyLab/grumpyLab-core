# Bootstrap Order

**Kind:** specification (in review)  
**Status:** Active runbook  
**Intended path:** `docs/bootstrap-order.md`  
**Last updated:** 2026-12-21
**Audience:** Operators, maintainers, agents  
**Scope:** Platform dependency layers and the ordered paths through them: build from scratch, failure recovery, and AI-PDLC enablement

> The layer model is defined in [`architecture-specification.md`](./architecture-specification.md#layered-operating-model); this runbook adds components, ownership, and status; implementation workflows are in [`technical-specification.md`](./technical-specification.md#deployment-workflows); the agent lifecycle is [`ai-pdlc-specification.md`](./ai-pdlc-specification.md). This runbook is the single home for bootstrap ordering; other documents link here.

> Names and addresses here are those of the invented [example lab](./example-lab.yaml). An installation keeps its own in its configuration, and the state of each layer in its private records.

## Dependency layers

Every path below climbs the same layers. A layer depends only on the layers above it in this table; the layers are defined in the [architecture specification](./architecture-specification.md#layered-operating-model). Foundational services (storage, DNS, identity) are VM- or appliance-hosted ([ADR-003](./architecture-specification.md#service-placement-and-runtime-bias)) so they stay on the recovery path without container chains.

| Layer | Components | Managed by |
|---|---|---|
| L0 Toolbox | The core and the configuration, bootstrap pod, root `.env`, Secrets Manager access, pinned host keys and CAs | [Operator toolbox](#operator-toolbox) |
| L1 Storage | Storage appliance (`nas01`) NFS exports, FS segment | Ansible validation (`configure-synology.yml`) |
| L2 Virtualization | Proxmox VE nodes (`node01`-`node03`), bridges `vmbr0-3`, Proxmox access model and pinned CAs | Ansible (`proxmox-access-bootstrap`) |
| L3 Network and policy | OPNsense HA pair (`fw01a`, `fw01b`), shared gateway `192.0.2.1`, segment gateways, egress | OPNsense's own configuration; validated read-only (`validate-opnsense.yml`), and the configuration's aliases compared with it in check mode (`opnsense-aliases.yml`) |
| L4 Images and provisioning | Cloud templates ([`vm-template-workflow.md`](./vm-template-workflow.md)); Terraform roots in the configuration, modules in the core | `pve-template`, Terraform |
| L5 Foundational services | Private DNS resolvers and zones (ADR-006, [`services/dns/`](../services/dns/README.md)), then LDAP identity (OpenLDAP, ADR-009), on `infra01` and `infra02`, and the DMZ resolver `dmz-dns01` | Terraform VMs, Ansible, OctoDNS |
| L6 Configuration convergence | Baseline roles for every Linux host | Ansible roles |
| L7 Observability | Prometheus, Grafana, Alertmanager, Loki, blackbox checks | Ansible, containers |
| L8 Runtime delivery | Podman services, Kubernetes, Argo CD; certificates (Let's Encrypt DNS-01) | Ansible, Argo CD |
| L9 Day-2 | Rundeck jobs: patching, backups, drills | Rundeck |

Outside the chain: public DNS (Cloudflare) and Bitwarden Secrets Manager are SaaS dependencies reached through L3 egress, and the agent sandbox ([ADR-008](./architecture-specification.md#architectural-decision-summary)) is disposable and never on the recovery path.

## Operator toolbox

All bootstrap and day-2 operations run from the containerized operator toolbox at [`services/containers/bootstrap/podman-compose/`](../services/containers/bootstrap/podman-compose/README.md). It is workstation-agnostic: the only host dependency is Podman with a compose provider; everything else ships in the image.

Every bootstrap command runs in the toolbox ([rule](./technical-specification.md#operator-toolbox-prerequisites)). It mounts the core at `/workspace/grumpyLab` and the configuration at `/workspace/config`. The installation's keys, the certificate store among them, are in the configuration's key folder, never the core's. Where each thing lives, with its host and toolbox paths, is in the [toolbox structure](./toolbox-structure.md#two-checkouts-two-mounts).

Where it runs:

1. **Bootstrap pod** on any operator workstation, from the first step of every path. Production changes run from the operator's workstation, and the workstation pod stays the break-glass entry point for recovery.
2. **The same container on the agent VMs** (`workbench01`, `workbench02`), once they are built, for agent sessions ([step 14](#path-3-ai-pdlc-enablement)).

The toolbox has no VM of its own.

Start from two clones ([step 3](#path-1-build-from-scratch)): the core, and the installation's private configuration at the commit it names in `core.ref` ([the core and a configuration](./technical-specification.md#the-core-and-a-configuration)). Then, from the core's root:

```bash
git -C <configuration> show HEAD:core.ref    # check out the core at this commit
export GRUMPYLAB_CONFIG_DIR=<absolute path of the configuration>
(umask 077; cp .env.example .env)   # first time only; fill from an approved secret source
make bootstrap-quickstart
scripts/toolbox make check
scripts/toolbox make config-check
```

The root `.env` is the only operator environment file. Host preparation (Podman machine on macOS, compose provider, troubleshooting) is in the [toolbox README](../services/containers/bootstrap/podman-compose/README.md); Secrets Manager setup is in [`secrets/README.md`](../secrets/README.md#bitwarden-secrets-manager).

<a id="path-1-build-from-scratch"></a>
## Build from scratch

One order, from an empty workstation to a running lab with agents. Each step ends with its check before anything that needs it starts. **Needs** names the earlier steps it depends on, so steps without a dependency between them can run in parallel. **Tier** is the [access tier](./access-specification.md#access-tiers) of the work, or **Operator** where only a person can do it: accounts at a provider, hardware, and administration rights.

Start: hardware, a network uplink, and a workstation with Podman.

### Accounts, forge and workstation

Before anything is cloned or pushed.

| Step | Do | Needs | Tier | Check |
|---|---|---|---|---|
| 1 | **Secrets manager:** the account, the installation's project and its machine account ([setup](../secrets/README.md#bitwarden-secrets-manager), [specification](./access-specification.md#secrets-manager-integration)); an [offline copy](#recovery-copies) of what reaches it | – | Operator | Step 3: the toolbox reads a secret with the machine account's token |
| 2 | **GitHub organization:** its repositories and who sees them, the Project with its fields and views, the labels, and the protection of `main` ([grumpyLab-core#122](https://github.com/grumpyLab/grumpyLab-core/issues/122)). Optional: someone who uses only the core needs a clone, not an organization | – | Operator | Each repository opens with the right visibility; a direct push to `main` is refused; the Project shows its views |
| 3 | **Workstation and toolbox:** the two clones, `.env` from the secrets manager, the bootstrap pod ([operator toolbox](#operator-toolbox)). Then Ansible's login key: `make env-set ENV_SET_ARGS=ansible-key` in the toolbox makes and stores it when none exists, and `make ansible-keys-prepare` writes its files ([rule](./access-specification.md#ansibles-login-and-rundeck)) | 1; 2 when the clones come from the organization | Operator | `scripts/toolbox make check`, `make config-check` and `make ansible-keys-check` pass |
| 4 | **The coordinator's GitHub App:** the App with the permissions in `agent-hosts.yaml` and neither workflows nor administration; its key with mode `0600` in the workstation's key folder, under the name `key_file` there ([reissuable secrets](./access-specification.md#reissuable-secrets)); [`scripts/coordinator_github.py`](../scripts/coordinator_github.py) in the coordinator's sessions | 2, 3 | Operator for the App (organization admin); 3 for the key and helper | `make coordinator-github-check` passes; a test pull request shows the App as its author, not the operator |

Steps 1 and 2 can run in parallel. Step 4 can run at any time after step 3, in parallel with the lab foundation.

### Lab foundation

| Step | Layer | Do | Needs | Tier | Check |
|---|---|---|---|---|---|
| 5 | L1 | Configure the storage appliance's NFS exports and FS-segment reachability | 3 | Operator | `configure-synology.yml` validation passes (Tier 1) |
| 6 | L2 | Install Proxmox VE on each node, create bridges, mount shared storage; apply the access model (`make proxmox-access-bootstrap`, check mode first), which also pins each node's CA; commit the pins ([runbook](./runbooks/converge-proxmox-node.md), [specification](./access-specification.md#proxmox-api-identities)) | 3, 5 | Operator; 3 for the access model | A second check-mode run reports no changes; the API answers with the pinned CA |
| 7 | L2 | Proxmox identities for templates, the sandbox, Terraform and host-key reads, created by step 6's access model; store each token in the secrets manager | 1, 6 | 3 | Each token is refused outside its scope |
| 8 | L3 | Bring up the OPNsense HA pair and the segment gateways; until then, use temporary direct management access. A segment without a gateway yet gets no new VMs: place them on the primary segment | 6 | Operator | The shared gateway (`192.0.2.1`) answers; segments route; egress works |
| 9 | L4 | Build, test, and promote cloud templates (`make template-refresh`, [workflow](./vm-template-workflow.md)) | 7, 8 | 2 | Every image `current` and tested |

<a id="path-3-ai-pdlc-enablement"></a>
### Agents

Gives agents what the [AI-PDLC entry gate](./ai-pdlc-specification.md#entry-gate) needs. Once the sandbox works (step 13), the agent VMs run (step 14) and the agents have their GitHub identities (step 15), agents build and test the remaining steps at Tier 2 in the sandbox, in the Build ⇄ Test loop, and the operator approves each Tier 3 step.

| Step | Do | Needs | Tier | Check |
|---|---|---|---|---|
| 10 | **Agent accounts and the jump host:** `agent-ro` and `agent-rw` (`make agent-access-seed`, `make agent-access-bootstrap`); pin host keys; later sudo grants with [`make agent-access-sudo-grant`](../orchestration/ansible/roles/agent_access/README.md#granting-sudo) ([specification](./access-specification.md#agent-access-requirements)) | 6, 9 | 3 | `scripts/agent-ssh agent-ro@node01 hostname` works with strict host keys |
| 11 | **Guardrails** for the new targets: [`.claude/settings.json`](../.claude/settings.json), the managed settings and the guard ([specification](./ai-pdlc-specification.md#in-the-loop)) | 3 | 3 | Every Tier 2 target runs without a prompt; a Tier 3 target is refused |
| 12 | **Agent sandbox host:** plan, apply, pin its key, converge, store its token ([`agent-sandbox.md`](./agent-sandbox.md)) | 7, 9, 10, 11 | 3 | The outer firewall checks pass |
| 13 | **Sandbox contents:** inner templates, the `clean-baseline` snapshot, the end-to-end check | 12 | 2 | Quota, TTL, and range violations are refused; `gc` reaps |
| 14 | **Agent VMs** (`workbench01`, `workbench02`), and agent sessions there ([runbook](./runbooks/converge-agent-host.md)) | 9, 10, 11, 13 | 3 | `make check` and a sandbox command run from each VM |
| 15 | **The agents' GitHub Apps:** one per agent, installed on all the organization's repositories, with the permissions in `agent-hosts.yaml` and neither workflows nor administration; each key root-only on its VM (`make agent-github-key`); the token helper from the `agent_host` role. A lost key is replaced by a new one | 2, 14 | Operator for the Apps (organization admin); 3 for the keys and helper | `gh auth status` names the App on each agent VM; a test pull request shows the App as its author |
| 16 | **Build pipeline** (planned, [grumpyLab-core#120](https://github.com/grumpyLab/grumpyLab-core/issues/120)): its host, service and settings as code; it runs the same `make` targets in the same toolbox image | 1, 2, 9 | 3 | It runs `make check` on a commit |

Step 11 can run at any time after step 3. Step 14 can run in parallel with step 17. No step needs the pipeline: every step before it, and every recovery, works from the toolbox alone.

### Services

| Step | Layer | Do | Needs | Tier | Check |
|---|---|---|---|---|---|
| 17 | L5 | Provision the DNS resolver VMs with Terraform and converge them; then LDAP ([DNS runbook](./runbooks/converge-dns-server.md), [identity runbook](./runbooks/converge-identity-server.md)) | 7, 8, 9; 10 for its check | 3 | Resolution from each segment; LDAP bind; [agent login](#agent-login-check) |
| 18 | L6 | Converge every host with Ansible | 17 | 3 | A converge re-run reports no changes; [agent login](#agent-login-check) |
| 19 | L6 | **Automation hosts** (`automation01`, `automation02`), placed like the directory servers: provision with Terraform and converge them. Each makes its own key for Ansible's login, which hosts accept only from its address ([specification](./access-specification.md#ansibles-login-and-rundeck)). Until they are up, the toolbox runs Ansible; no earlier step needs them | 7, 8, 9, 17, 18 | 3 | A check-mode play from each one passes with its own key; the key is refused from any other address |
| 20 | L7 | Stand up observability | 18 | 3 | Metrics, logs, and alerts visible |
| 21 | L8 | Deliver containers and Kubernetes workloads; bootstrap Argo CD; certificates | 18, 19 | 3 | Service health; Argo CD sync healthy |
| 22 | L8 | Optional: a package cache, then point every Debian and Rocky host and the template builds at it ([grumpyLab-core#57](https://github.com/grumpyLab/grumpyLab-core/issues/57)). Every step before it works without it | 21 | 3 | A host and a template build install a package through it |
| 23 | L9 | Add Rundeck day-2 jobs | 18, 19, 20 | 3 | Jobs run on schedule |

<a id="agent-login-check"></a>
**Every build ends with the agent login check.** The converge creates `agent-ro` and `agent-rw` on every host ([`agent_accounts`](../orchestration/ansible/roles/agent_accounts/README.md)); this shows that they work, through a jump host and with a pinned host key. It needs no admin login and changes nothing. It must print `PASS`, with the system logs readable:

```bash
scripts/agent-login-check infra01.lab.example.net
```

The jump host comes from step 10. While it is missing, the check waits; the build does not.

<a id="path-2-failure-recovery"></a>
## Failure recovery

Recover the lowest failed layer first, then re-verify every layer that depends on it. Rebuild from Git wherever state is reproducible; restore only data that is not.

| Failure | Recover by | Then re-verify |
|---|---|---|
| One VM | Rebuild: Terraform replace, then converge; restore data from backup if it holds any | Its dependants |
| One hypervisor | Reinstall ([steps 6 and 7](#path-1-build-from-scratch) for that node); rebuild or restore its VMs elsewhere with VMIDs free on the target node | L3 and up for moved VMs |
| Firewall pair | Fail over to the surviving node; rebuild the failed one from its configuration backup; use direct management access if both are down | L3 and up |
| DNS or LDAP | Rebuild the VM from its template and converge; recovery tooling **MUST** reach hosts by IP while DNS is down, the jump host included | L5 and up |
| Storage appliance | Restore exports and data; hypervisors and NFS clients remount | L1 and up |
| Whole site | [The build](#path-1-build-from-scratch) from step 3, restoring data at each layer; steps 1 and 2 are services outside the site | Everything |
| Agent sandbox | `make sandbox-reset`, or rebuild ([`agent-sandbox.md`](./agent-sandbox.md)); never blocks recovery | Nothing else |

Recovery needs, before it is needed: break-glass direct management access to every node, the workstation bootstrap pod, and the recovery copies below. An installation proves these paths with a bare-metal reinstall of its nodes.

<a id="recovery-copies"></a>**Recovery copies.** A rebuild works without GitHub or the internet only if these exist outside them, on offline media and on storage that is not one of the nodes:

| Needed | Normally | Copy for recovery |
|---|---|---|
| The private configuration, with `core.ref` | GitHub | The workstation's clone, then a Git bundle |
| The core, at that commit | GitHub | The workstation's clone, then a Git bundle |
| Shareable components at their pinned versions | GitHub | Git bundles; today the certificates collection |
| Toolbox image | Built from the core | The image already on the workstation; building it needs the internet |
| Terraform providers | Terraform's registry | The copy in the configuration's checkout |
| Secrets needed to reach Secrets Manager | Bitwarden | An offline copy |
| Terraform state | The configuration's checkout | Where the state backend keeps it |
| Data that a rebuild can't recreate: VM archives, the directory, firewall configuration, certificate store | Their backup jobs | The backup share, and an off-site copy |
| Proxmox VE installer | USB stick | USB stick |
| Cloud images and packages | Vendors | A local mirror, if a rebuild must work without the internet |

The example configuration needs no copy: a rebuild doesn't use it.

`make recovery-bundles BUNDLE_DIR=<folder>` writes the three bundles, with a `MANIFEST` of their commits and `SHA256SUMS`, and `make recovery-bundles-check` checks them. Both run from the toolbox, which has no GitHub login: first fetch `main` of both clones on the host (`git -C <clone> fetch origin main`). The bundles hold `origin/main` of the two clones, and the collection at the version that the configuration's or else the core's requirements file pins at those commits. The folder **MUST** be new or empty, and outside every checkout or ignored by Git (the default, `recovery-bundles/` in the core, is). It holds the configuration, so it is kept like the configuration and never published. Moving it to offline media is the operator's. To start from the bundles instead of GitHub:

```bash
git clone <folder>/config.bundle <configuration>
git clone <folder>/core.bundle <core>
git -C <core> checkout "$(cat <configuration>/core.ref)"
git clone --bare <folder>/grumpyLab-ansible-cert_get_put.bundle <collection>.git
make -C <core> CERTIFICATES_REQUIREMENTS=<file> certificates-collection
```

`<collection>.git` and `<file>` go in a folder that Git ignores inside the core's checkout (such as `recovery-bundles/`), so that the toolbox sees them. `<file>` is a requirements file that names `git+file://<collection>.git`, with its path as the toolbox sees it, at version `main`. Git can't clone a bundle through a `file://` URL, hence the bare clone.
