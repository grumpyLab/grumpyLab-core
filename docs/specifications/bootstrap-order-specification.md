# Bootstrap Order

**Kind:** specification  
**Audience:** Operators, maintainers, agents  
**Last updated:** 2027-01-01  
**Status:** Accepted  
**Scope:** The platform's dependency layers, the order of the build with the level of each step, and the order of a recovery  
**Normative:** Yes: the RFC 2119 and RFC 8174 keywords, in capitals, state what is required

> The layer model is defined in [`architecture-specification.md`](./architecture-specification.md#layered-operating-model); this specification adds the components and what manages them; implementation workflows are in [`technical-specification.md`](./technical-specification.md#deployment-workflows); the agent lifecycle is [`ai-pdlc-specification.md`](./ai-pdlc-specification.md). This specification is the single home for bootstrap ordering; other documents link here.

> Names and addresses here are those of the invented [example lab](../example-lab.yaml). An installation keeps its own in its configuration, and the state of each layer in its private records.

## Dependency layers

Every path below climbs the same layers. A layer depends only on the layers above it in this table; the layers are defined in the [architecture specification](./architecture-specification.md#layered-operating-model). Foundational services (storage, DNS, identity) are VM- or appliance-hosted ([ADR-003](./architecture-specification.md#service-placement-and-runtime-bias)) so they stay on the recovery path without container chains.

| Layer | Components | Managed by |
|---|---|---|
| L0 Toolbox | The core and the configuration, bootstrap pod, root `.env`, Secrets Manager access, pinned host keys and CAs | [Operator toolbox](#operator-toolbox) |
| L1 Storage | Storage appliance (`nas01`) NFS exports, FS segment | The appliance's own configuration, validated with Ansible (`make validate SERVICE=nfs`); the containers' shares from the configuration (`make storage-shares`) |
| L2 Virtualization | Proxmox VE nodes (`node01`-`node03`), bridges `vmbr0-3`, Proxmox access model and pinned CAs | Ansible (`proxmox-access-bootstrap`) |
| L3 Network and policy | OPNsense HA pair (`fw01a`, `fw01b`), shared gateway `192.0.2.1`, segment gateways, egress | OPNsense's own configuration; validated read-only (`validate-opnsense.yml`), and the configuration's aliases compared with it in check mode (`opnsense-aliases.yml`) |
| L4 Images and provisioning | Cloud templates ([`vm-template-workflow.md`](../runbooks/vm-template-workflow.md)); Terraform roots in the configuration, modules in the core | `pve-template`, Terraform |
| L5 Foundational services | Private DNS resolvers and zones (ADR-006, [`services/dns/`](../../services/dns/README.md)), then LDAP identity (OpenLDAP, ADR-009), on `infra01` and `infra02`, and the DMZ resolver `dmz-dns01` | Terraform VMs, Ansible, OctoDNS |
| L6 Configuration convergence | Baseline roles for every Linux host | Ansible roles |
| L7 Observability | Prometheus, Grafana, Alertmanager, Loki, blackbox checks | Ansible, containers |
| L8 Runtime delivery | Podman services, Kubernetes, Argo CD; certificates (Let's Encrypt DNS-01) | Ansible, Argo CD |
| L9 Day-2 | Rundeck jobs: patching, backups, drills | Rundeck |

Outside the chain: public DNS (Cloudflare) and Bitwarden Secrets Manager are SaaS dependencies reached through L3 egress, and the agent sandbox ([ADR-008](./architecture-specification.md#architectural-decision-summary)) is disposable and never on the recovery path.

## Operator toolbox

All bootstrap and day-2 operations run from the containerized operator toolbox at [`services/containers/bootstrap/podman-compose/`](../../services/containers/bootstrap/podman-compose/README.md). It is workstation-agnostic: the only host dependency is Podman with a compose provider; everything else ships in the image.

Every bootstrap command runs in the toolbox ([rule](./technical-specification.md#operator-toolbox-prerequisites)). It mounts the core at `/workspace/grumpyLab` and the configuration at `/workspace/config`. The installation's keys, the certificate store among them, are in the configuration's key folder, never the core's. Where each thing lives, with its host and toolbox paths, is in the [toolbox structure](./toolbox-structure-specification.md#two-checkouts-two-mounts).

Where it runs:

1. **Bootstrap pod** on any operator workstation, from the first step of every path. Production changes run in the toolbox on the operator's workstation, and the workstation pod stays the break-glass entry point for recovery.
2. **The same container on the agent VMs** (`workbench01`, `workbench02`), once they are built, for agent sessions ([step 14](#path-3-ai-pdlc-enablement)).

The toolbox has no VM of its own.

Start from two clones ([step 3](#path-1-build-from-scratch)): the core, and the installation's private configuration at the commit it names in `core.ref` ([the core and a configuration](./technical-specification.md#the-core-and-a-configuration)). Then, from the core's root:

```bash
git -C <core> checkout "$(cat <configuration>/core.ref)"
export GRUMPYLAB_CONFIG_DIR=<absolute path of the configuration>
scripts/toolbox-up                  # needs only Podman with a compose provider
scripts/toolbox make check
scripts/toolbox make config-check
```

`scripts/toolbox-up` makes the settings file `.env` from `.env.example`, beside the configuration, when there is none; it is the only operator environment file. Host preparation (Podman machine on macOS, compose provider, troubleshooting) is in the runbook [Set up the toolbox](../runbooks/set-up-the-toolbox.md); Secrets Manager setup is in [Store and change secrets](../runbooks/manage-secrets.md#1-set-up-bitwarden).

<a id="path-1-build-from-scratch"></a>
## Build from scratch

One order, from an empty workstation to a running lab with agents. Each step **MUST** end with its check before anything that needs it starts. **Needs** names the earlier steps it depends on, so steps without a dependency between them can run in parallel. **Tier** is the [access tier](./access-specification.md#access-tiers) of the work, or **Operator** where only a person can do it: accounts at a provider, hardware, and administration rights.

**Level** says how far the framework's own design of a step has come ([levels](#levels)).

Start: hardware, a network uplink, and a workstation with Podman.

### Accounts, forge and workstation

Before anything is cloned or pushed.

| Step | Do | Needs | Tier | Check | Level |
|---|---|---|---|---|---|
| 1 | **Secrets manager:** the account, the installation's project and its machine account ([setup](../runbooks/manage-secrets.md#1-set-up-bitwarden), [specification](./access-specification.md#secrets-manager-integration)); an [offline copy](#recovery-copies) of what reaches it | – | Operator | Step 3: the toolbox reads a secret with the machine account's token | Tactical |
| 2 | **GitHub organization:** its repositories and who sees them, the Project with its fields and views, the labels, and the protection of `main` ([grumpyLab-core#122](https://github.com/grumpyLab/grumpyLab-core/issues/122)). Optional: someone who uses only the core needs a clone, not an organization | – | Operator | Each repository opens with the right visibility; a direct push to `main` is refused; the Project shows its views | Tactical |
| 3 | **Workstation and toolbox:** the two clones, `.env` from the secrets manager, the bootstrap pod ([operator toolbox](#operator-toolbox)). Then Ansible's login key: `make env-set ENV_SET_ARGS=ansible-key` in the toolbox makes and stores it when none exists, and `make ansible-keys-prepare` writes its files ([rule](./access-specification.md#ansibles-login-and-rundeck)) | 1; 2 when the clones come from the organization | Operator | `scripts/toolbox make check`, `make config-check` and `make ansible-keys-check` pass | Tactical |
| 4 | **The coordinator's GitHub App:** the App with the permissions in `agent-hosts.yaml` and neither workflows nor administration; its key with mode `0600` in the workstation's key folder, under the name `key_file` there ([reissuable secrets](./access-specification.md#reissuable-secrets)); [`scripts/coordinator_github.py`](../../scripts/coordinator_github.py) in the coordinator's sessions | 2, 3 | Operator for the App (organization admin); 3 for the key and helper | `make coordinator-github-check` passes; a test pull request shows the App as its author, not the operator | Tactical |

Steps 1 and 2 can run in parallel. Step 4 can run at any time after step 3, in parallel with the lab foundation.

### Lab foundation

| Step | Layer | Do | Needs | Tier | Check | Level |
|---|---|---|---|---|---|---|
| 5 | L1 | Configure the storage appliance's NFS exports and FS-segment reachability | 3 | Operator | `make validate SERVICE=nfs` passes | Tactical |
| 6 | L2 | Install Proxmox VE on each node, create bridges, mount shared storage; log in to each once with its root password (`make node-first-login`), which creates the agent accounts, applies the access model, and pins the SSH host key and the API CA; commit the pins. If `api_url` names the nodes, their addresses stand in [the hosts file](./access-specification.md#nodes-without-dns) until the DNS servers answer ([runbook](../runbooks/converge-proxmox-node.md), [specification](./access-specification.md#proxmox-api-identities)) | 3, 5 | Operator; 3 for the access model | A second run changes nothing but the end of `agent-rw`'s sudo; the API answers with the pinned CA | Tactical |
| 7 | L2 | Proxmox identities for templates, the sandbox, Terraform and host-key reads, created by step 6's access model; store each token in the secrets manager | 1, 6 | 3 | Each token is refused outside its scope | Mature |
| 8 | L3 | Bring up the OPNsense HA pair and the segment gateways; until then, use temporary direct management access. A segment without a gateway yet gets no new VMs: place them on the primary segment | 6 | Operator | The shared gateway (`192.0.2.1`) answers; segments route; egress works | Tactical |
| 9 | L4 | Build, test, and promote cloud templates (`make template-refresh`, [workflow](../runbooks/vm-template-workflow.md)) | 7, 8 | 2 | Every image `current` and tested | Mature |

<a id="path-3-ai-pdlc-enablement"></a>
### Agents

Gives agents what the [AI-PDLC entry gate](./ai-pdlc-specification.md#entry-gate) needs. Once the sandbox works (step 13), the agent VMs run (step 14) and the agents have their GitHub identities (step 15), agents build and test the remaining steps at Tier 2 in the sandbox, in the Build ⇄ Test loop, and the operator approves each Tier 3 step.

| Step | Do | Needs | Tier | Check | Level |
|---|---|---|---|---|---|
| 10 | **The jump host:** an ordinary VM from the template, with Terraform and `make base-converge`, which creates its agent accounts. First it goes into the inventory and into `agent-access.yaml`, with its address and the networks that the agents come from ([rule](./access-specification.md#agent-jump-hosts)), and its host key is pinned (`make pve-host-key`). The nodes have their accounts from step 6. An older jump host outside the inventory keeps `scripts/bootstrap-agent-jump-host.sh`. Later sudo grants with [`make agent-access-sudo-grant`](../runbooks/grant-agent-sudo.md) ([specification](./access-specification.md#agent-access-requirements)) | 6, 7, 9 | 3 | `scripts/agent-ssh agent-ro@node01 hostname` works with strict host keys | Tactical |
| 11 | **Guardrails** for the new targets: [`.claude/settings.json`](../../.claude/settings.json), the managed settings and the guard ([specification](./ai-pdlc-specification.md#in-the-loop)) | 3 | 3 | Every Tier 2 target runs without a prompt; a Tier 3 target is refused | Tactical |
| 12 | **Agent sandbox host:** plan, apply, pin its key, converge, store its token ([`agent-sandbox.md`](../runbooks/agent-sandbox.md)) | 7, 9, 10, 11 | 3 | The outer firewall checks pass | Tactical |
| 13 | **Sandbox contents:** inner templates, the `clean-baseline` snapshot, the end-to-end check | 12 | 2 | Quota, TTL, and range violations are refused; `gc` reaps | Mature |
| 14 | **Agent VMs** (`workbench01`, `workbench02`), and agent sessions there ([runbook](../runbooks/converge-agent-host.md)) | 9, 10, 11, 13 | 3 | `make check` and a sandbox command run from each VM | Tactical |
| 15 | **The agents' GitHub Apps:** one per agent, installed on all the organization's repositories, with the permissions in `agent-hosts.yaml` and neither workflows nor administration; each key root-only on its VM (`make agent-github-key`); the token helper from the `agent_host` role. A lost key is replaced by a new one | 2, 14 | Operator for the Apps (organization admin); 3 for the keys and helper | `gh auth status` names the App on each agent VM; a test pull request shows the App as its author | Tactical |
| 16 | **Build pipeline** (planned, [grumpyLab-core#120](https://github.com/grumpyLab/grumpyLab-core/issues/120)): its host, service and settings as code; it runs the same `make` targets in the same toolbox image | 1, 2, 9 | 3 | It runs `make check` on a commit | Tactical |

From step 10 on, `make preflight` asks whether what these steps build on is there: each hypervisor, the shared gateway, each NFS export from the storage segment, and each host of the inventory. It reads as `agent-ro` and changes nothing. While hosts of the inventory aren't built yet, `PREFLIGHT_ARGS=--without-hosts` leaves them out.

Step 11 can run at any time after step 3. Step 14 can run in parallel with step 17. No step needs the pipeline: every step before it, and every recovery, works from the toolbox alone.

### Services

| Step | Layer | Do | Needs | Tier | Check | Level |
|---|---|---|---|---|---|---|
| 17 | L5 | Provision the DNS resolver VMs with Terraform and converge them ([DNS runbook](../runbooks/converge-dns-server.md)); then LDAP: `make identity-bring-up` makes a new directory on both servers ([identity runbook](../runbooks/converge-identity-server.md#a-new-directory)) | 7, 8, 9; 10 for its check | 3 | Resolution from each segment; LDAP bind; [agent login](#agent-login-check) | Tactical |
| 18 | L6 | Converge every host with Ansible: `make site-converge` runs the layers in order, for one host at a time | 17 | 3 | A converge re-run reports no changes; [agent login](#agent-login-check) | Tactical |
| 19 | L6 | **Automation hosts**, at least two, placed like the directory servers: provision with Terraform, then `make playbook-runner-converge`. Each makes its own key for Ansible's login, which hosts accept only from its address ([specification](./access-specification.md#ansibles-login-and-rundeck)). `make automation-host-key` for each proposes that key. They read the configuration with [a GitHub App of their own](./access-specification.md#the-app-of-the-automation-hosts), which the operator creates; each host gets its own key of it (`make agent-github-key`). After the merge and the App's keys converge both again, and then every host (`make base-converge`). Until they are up, the toolbox runs Ansible; no earlier step needs them | 7, 8, 9, 17, 18 | 3 | A check-mode play from each one passes with its own key; the key is refused from any other address | Tactical |
| 20 | L7 | Stand up observability | 18 | 3 | Metrics, logs, and alerts visible | Tactical |
| 21 | L8 | Deliver containers and Kubernetes workloads; bootstrap Argo CD; certificates | 18, 19 | 3 | Service health; Argo CD sync healthy | Tactical |
| 22 | L8 | Optional: a package cache, then point every Debian and Rocky host and the template builds at it ([specification](./technical-specification.md#package-cache)). Every step before it works without it | 21 | 3 | A host and a template build install a package through it | Tactical |
| 23 | L9 | Add Rundeck day-2 jobs | 18, 19, 20 | 3 | Jobs run on schedule | Tactical |

<a id="agent-login-check"></a>
**Every build ends with the agent login check.** The converge creates `agent-ro` and `agent-rw` on every host ([`agent_accounts`](../../orchestration/ansible/roles/agent_accounts/README.md)); this shows that they work, through a jump host and with a pinned host key. It needs no admin login and changes nothing. It must print `PASS`, with the system logs readable:

```bash
scripts/agent-login-check infra01.lab.example.net
```

The jump host comes from step 10. While it is missing, the check waits; the build does not.

### Levels

- **Mature:** the step reaches the state that is kept in daily operation.
- **Tactical:** the step works, or is planned, with a shortcut. The shortcut has a known risk and a ticket that takes the step to mature.

These are levels of single steps, not separate bootstraps. The direction beyond mature is strategic, and is not part of the bootstrap.

- Every step **MUST** have one of the two levels. Each tactical step **MUST** have a row below with its risk and at least one open ticket of the core, and a mature step **MUST NOT**.
- A step is mature only when something shows it. Without that it is tactical, "to be assessed". The operator accepts each level in the pull request that sets it.
- When a step's last ticket is closed, its level and its row **MUST** be changed: to mature, or to what is still missing.
- The table is about the framework. An installation records its own shortcuts, with its own tickets, in a table with the same headings in its configuration's `docs/decisions/accepted-risks.md`.

`make check` checks that levels and rows fit together, and `make config-check` that an installation's record is complete, if it has one. `make github-check` checks that the tickets below are open, and that no mature step links an open one.

| Step | Shortcut and risk | Ticket |
|---|---|---|
| 1 | The target model isn't there yet: an identity that only reads beside one that may write, and a way back into the secrets manager that somebody has tried. Until then a workstation's token can change every secret, and a gap in the way back would show only when it is needed. The tools also know only one of the service's regions | [#624](https://github.com/grumpyLab/grumpyLab-core/issues/624), [#542](https://github.com/grumpyLab/grumpyLab-core/issues/542) |
| 2 | The organization is set up by hand from a description. A setting that is forgotten shows only when `make github-check` runs | [#122](https://github.com/grumpyLab/grumpyLab-core/issues/122) |
| 3 | The toolbox starts on a workstation with Podman alone, but nobody has gone through the whole step from nothing yet, with an empty `.env` and no key. A gap in it would show at a rebuild | [#136](https://github.com/grumpyLab/grumpyLab-core/issues/136) |
| 4 | The operator's GitHub steps run in the toolbox, but the coordinator's sessions use the workstation's own Git and `gh`. For them the step depends on what is installed there | [#475](https://github.com/grumpyLab/grumpyLab-core/issues/475) |
| 5 | `make storage-shares` makes only the shares that the configuration describes for it. The others are made by hand and only compared, and the appliance's first set-up isn't described. So a rebuilt appliance depends on its own backup | [#688](https://github.com/grumpyLab/grumpyLab-core/issues/688) |
| 6 | The first login was tried on a nested node only, and nobody has checked yet whether real nodes take `root`'s password over SSH. Installing a node, its bridges and its storage is work by hand. A build from nothing can stop there | [#136](https://github.com/grumpyLab/grumpyLab-core/issues/136) |
| 8 | The firewall is configured on its own pages. Only the aliases are compared, so a wrong or lost rule isn't noticed by a check | [#281](https://github.com/grumpyLab/grumpyLab-core/issues/281), [#33](https://github.com/grumpyLab/grumpyLab-core/issues/33) |
| 10 | A jump host as an ordinary VM was tried alone, not in the order and with no hop through it, and agent keys are rotated by hand. A later step can find the way closed, or a key can run out | [#136](https://github.com/grumpyLab/grumpyLab-core/issues/136), [#24](https://github.com/grumpyLab/grumpyLab-core/issues/24) |
| 11 | The guard works from patterns, which are still being corrected. It can refuse a harmless command, and the work then waits for the operator | [#68](https://github.com/grumpyLab/grumpyLab-core/issues/68), [#258](https://github.com/grumpyLab/grumpyLab-core/issues/258) |
| 12 | A rebuild needs the operator several times and their workstation for about an hour. It can stop halfway | [#156](https://github.com/grumpyLab/grumpyLab-core/issues/156) |
| 14 | The agent tool's version is fixed when a VM is built, so the VMs drift apart. After a reboot, sessions need a login before they run again | [#170](https://github.com/grumpyLab/grumpyLab-core/issues/170), [#66](https://github.com/grumpyLab/grumpyLab-core/issues/66) |
| 15 | Every agent has its App, but on the operator's workstation a session can still use the operator's own login. A text or commit written that way looks like the operator's | [#126](https://github.com/grumpyLab/grumpyLab-core/issues/126) |
| 16 | Not built yet. Checks and builds depend on the workstation, the agent VMs and GitHub's runners | [#120](https://github.com/grumpyLab/grumpyLab-core/issues/120) |
| 17 | The directory has no encrypted daily export off its hosts. Losing every directory server at once would lose what changed since the last VM backup | [#54](https://github.com/grumpyLab/grumpyLab-core/issues/54) |
| 18 | `make site-converge` leaves out several playbooks and only names them: above all the DNS servers', which finds its hosts itself, and those that need a secret or a safety step of their own ([each with its reason](../../orchestration/ansible/layers.yml)). Their order is the operator's to keep. Nobody has run the whole order from nothing yet, so a gap in it would show at a rebuild | [#136](https://github.com/grumpyLab/grumpyLab-core/issues/136) |
| 19 | The hosts' VMs, the runner and its key come from code, but each part was tried alone in the sandbox, and nobody has built these hosts in the order. A gap would show at the first build. Until they run, Ansible depends on one workstation | [#136](https://github.com/grumpyLab/grumpyLab-core/issues/136) |
| 20 | Not built yet. A failure is noticed by a person, not by an alert | [#43](https://github.com/grumpyLab/grumpyLab-core/issues/43) |
| 21 | Containers can be delivered, Kubernetes workloads can't: Argo CD has no real repository and no applications yet | [#58](https://github.com/grumpyLab/grumpyLab-core/issues/58), [#59](https://github.com/grumpyLab/grumpyLab-core/issues/59) |
| 22 | Optional. The role for the cache is there, but it names no published image yet, so no real host can run it. Every host fetches its packages from the internet, and an outage there stops a build | [#620](https://github.com/grumpyLab/grumpyLab-core/issues/620) |
| 23 | Not built yet. Reboots and backup checks are started by hand and can be forgotten | [#51](https://github.com/grumpyLab/grumpyLab-core/issues/51), [#52](https://github.com/grumpyLab/grumpyLab-core/issues/52) |

<a id="path-2-failure-recovery"></a>
## Failure recovery

The lowest failed layer **MUST** be recovered first, and then every layer that depends on it verified again. State that is reproducible **SHOULD** be rebuilt from Git; only data that isn't is restored.

| Failure | Recover by | Then re-verify |
|---|---|---|
| One VM | Rebuild: Terraform replace, then converge; restore data from backup if it holds any | Its dependants |
| One hypervisor | Reinstall ([steps 6 and 7](#path-1-build-from-scratch) for that node); rebuild or restore its VMs elsewhere with VMIDs free on the target node | L3 and up for moved VMs |
| Firewall pair | Fail over to the surviving node; rebuild the failed one from its configuration backup; use direct management access if both are down | L3 and up |
| DNS or LDAP | Rebuild the VM from its template and converge; recovery tooling **MUST** reach hosts while DNS is down, the jump host included: by IP, or by a name that has a line in the hosts file, as [the nodes' API](./access-specification.md#nodes-without-dns) | L5 and up |
| Storage appliance | Restore exports and data; hypervisors and NFS clients remount | L1 and up |
| Whole site | [The build](#path-1-build-from-scratch) from step 3, restoring data at each layer; steps 1 and 2 are services outside the site | Everything |
| Agent sandbox | `make sandbox-reset`, or rebuild ([`agent-sandbox.md`](../runbooks/agent-sandbox.md)); never blocks recovery | Nothing else |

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

**The Git bundles:** `make recovery-bundles` writes the three, with a `MANIFEST` of their commits and `SHA256SUMS`, and `make recovery-bundles-check` checks them. The operator's steps, to make them and to start from them, are in the runbook [Make recovery bundles, and start from them](../runbooks/recover-from-git-bundles.md).

- They hold `origin/main` of the two clones, and the collection at the version that the configuration's or else the core's requirements file pins at those commits.
- Their folder **MUST** be new or empty, and outside every checkout or ignored by Git. In the toolbox it **MUST** be an ignored folder of a checkout, such as the default, `recovery-bundles/` in the core: the host sees nothing else that is written there, and the script refuses it.
- They hold the private configuration, so they **MUST** be kept like it and **MUST NOT** be published. Moving them to offline media is the operator's.
