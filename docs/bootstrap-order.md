# Bootstrap Order

**Status:** Active runbook  
**Intended path:** `docs/bootstrap-order.md`  
**Last updated:** 2026-12-14<br>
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
| L3 Network and policy | OPNsense HA pair (`fw01a`, `fw01b`), shared gateway `192.0.2.1`, segment gateways, egress | Manual, until brought under framework management |
| L4 Images and provisioning | Cloud templates ([`vm-template-workflow.md`](./vm-template-workflow.md)); Terraform roots in the configuration, modules in the core | `pve-template`, Terraform |
| L5 Foundational services | Private DNS resolvers and zones (ADR-006, [`services/dns/`](../services/dns/README.md)), then LDAP identity (OpenLDAP, ADR-009), on `infra01` and `infra02`, and the DMZ resolver `dmz-dns01` | Terraform VMs, Ansible, OctoDNS |
| L6 Configuration convergence | Baseline roles for every Linux host | Ansible roles |
| L7 Observability | Prometheus, Grafana, Alertmanager, Loki, blackbox checks | Ansible, containers |
| L8 Runtime delivery | Podman services, Kubernetes, Argo CD; certificates (Let's Encrypt DNS-01) | Ansible, Argo CD |
| L9 Day-2 | Rundeck jobs: patching, backups, drills | Rundeck |

Outside the chain: public DNS (Cloudflare) and Bitwarden Secrets Manager are SaaS dependencies reached through L3 egress, and the agent sandbox ([ADR-008](./architecture-specification.md#architectural-decision-summary)) is disposable and never on the recovery path.

## Operator toolbox

All bootstrap and day-2 operations run from the containerized operator toolbox at [`services/containers/bootstrap/podman-compose/`](../services/containers/bootstrap/podman-compose/README.md). It is workstation-agnostic: the only host dependency is Podman with a compose provider; everything else ships in the image.

Where it runs:

1. **Bootstrap pod** on any operator workstation, from the first step of every path. Production changes run from the operator's workstation, and the workstation pod stays the break-glass entry point for recovery.
2. **The same container on the agent VMs** (`workbench01`, `workbench02`), once they are built, for agent sessions ([Path 3](#path-3-ai-pdlc-enablement) step 6).

The toolbox has no VM of its own.

Start from two clones: the core, and the installation's private configuration at the commit it names in `core.ref` ([the core and a configuration](./technical-specification.md#the-core-and-a-configuration)). Then, from the core's root:

```bash
git -C <configuration> show HEAD:core.ref    # check out the core at this commit
export GRUMPYLAB_CONFIG_DIR=<absolute path of the configuration>
(umask 077; cp .env.example .env)   # first time only; fill from an approved secret source
make bootstrap-quickstart
scripts/toolbox make check
scripts/toolbox make config-check
```

The root `.env` is the only operator environment file. Host preparation (Podman machine on macOS, compose provider, troubleshooting) is in the [toolbox README](../services/containers/bootstrap/podman-compose/README.md); Secrets Manager setup is in [`secrets/README.md`](../secrets/README.md#bitwarden-secrets-manager).

## Path 1: Build from scratch

Start: hardware, network uplink, a workstation with Podman, and the two clones. Each step ends with its check before the next starts.

| Step | Layer | Do | Check |
|---|---|---|---|
| 1 | L0 | Start the bootstrap pod; populate `.env` from Secrets Manager or the [offline copy](#recovery-copies) | `scripts/toolbox make check` and `make config-check` pass |
| 2 | L1 | Configure the storage appliance's NFS exports and FS-segment reachability | `configure-synology.yml` validation passes |
| 3 | L2 | Install Proxmox VE on each node, create bridges, mount shared storage; apply the access model (`make proxmox-access-bootstrap`, check mode first) and pin each node CA | Second check-mode run reports no changes; API reachable with pinned CA |
| 4 | L3 | Bring up the OPNsense HA pair and the segment gateways; until then, use temporary direct management access. A segment without a gateway yet gets no new VMs: place them on the primary segment | The shared gateway (`192.0.2.1`) answers; segments route; egress works |
| 5 | L4 | Build, test, and promote cloud templates (`make template-refresh`) | Every image `current` and tested |
| 6 | L5 | Provision DNS resolver VMs with Terraform and converge them; then LDAP | Resolution checks from each segment; LDAP bind; [agent login](#agent-login-check) |
| 7 | L6 | Converge every host with Ansible | Converge re-run reports no changes; [agent login](#agent-login-check) |
| 8 | L7 | Stand up observability | Metrics, logs, and alerts visible |
| 9 | L8 | Deliver containers and Kubernetes workloads; bootstrap Argo CD | Service health; Argo CD sync healthy |
| 10 | L9 | Add Rundeck day-2 jobs | Jobs run on schedule |

<a id="agent-login-check"></a>
**Every build ends with the agent login check.** The converge creates `agent-ro` and `agent-rw` on every host ([`agent_accounts`](../orchestration/ansible/roles/agent_accounts/README.md)); this shows that they work, through a jump host and with a pinned host key. It needs no admin login and changes nothing. It must print `PASS`, with the system logs readable:

```bash
scripts/agent-login-check infra01.lab.example.net
```

The jump host itself comes first ([Path 3](#path-3-ai-pdlc-enablement) step 1). While it is missing, the check waits; the build does not.

Run [Path 3](#path-3-ai-pdlc-enablement) as soon as step 5 passes: from then on agents can build and test the remaining layers at Tier 2.

## Path 2: Failure recovery

Recover the lowest failed layer first, then re-verify every layer that depends on it. Rebuild from Git wherever state is reproducible; restore only data that is not.

| Failure | Recover by | Then re-verify |
|---|---|---|
| One VM | Rebuild: Terraform replace, then converge; restore data from backup if it holds any | Its dependants |
| One hypervisor | Reinstall (Path 1 step 3 for that node); rebuild or restore its VMs elsewhere with VMIDs free on the target node | L3 and up for moved VMs |
| Firewall pair | Fail over to the surviving node; rebuild the failed one from its configuration backup; use direct management access if both are down | L3 and up |
| DNS or LDAP | Rebuild the VM from its template and converge; recovery tooling **MUST** reach hosts by IP while DNS is down, the jump host included | L5 and up |
| Storage appliance | Restore exports and data; hypervisors and NFS clients remount | L1 and up |
| Whole site | Path 1 from step 1, restoring data at each layer | Everything |
| Agent sandbox | `make sandbox-reset`, or rebuild ([`agent-sandbox.md`](./agent-sandbox.md)); never blocks recovery | Nothing else |

Recovery needs, before it is needed: break-glass direct management access to every node, the workstation bootstrap pod, and the recovery copies below. An installation proves these paths with a bare-metal reinstall of its nodes.

<a id="recovery-copies"></a>**Recovery copies.** A rebuild works without GitHub or the internet only if these exist outside them, on offline media and on storage that is not one of the nodes:

| Needed | Normally | Copy for recovery |
|---|---|---|
| The private configuration, with `core.ref` | GitHub | The workstation's clone, then a Git bundle |
| The core, at that commit | GitHub | The workstation's clone, then a Git bundle |
| Shareable components at their pinned versions | GitHub | Git bundles |
| Toolbox image | Built from the core | The image already on the workstation; building it needs the internet |
| Terraform providers | Terraform's registry | The copy in the configuration's checkout |
| Secrets needed to reach Secrets Manager | Bitwarden | An offline copy |
| Terraform state | The configuration's checkout | Where the state backend keeps it |
| Data that a rebuild can't recreate: VM archives, the directory, firewall configuration, certificate store | Their backup jobs | The backup share, and an off-site copy |
| Proxmox VE installer | USB stick | USB stick |
| Cloud images and packages | Vendors | A local mirror, if a rebuild must work without the internet |

The example configuration needs no copy: a rebuild doesn't use it.

## Path 3: AI-PDLC enablement

Gives agents what the [AI-PDLC entry gate](./ai-pdlc-specification.md#entry-gate) needs, so the remaining layers can be built in the Build ⇄ Test loop. Requires Path 1 through step 5.

| Step | Do | Tier | Check |
|---|---|---|---|
| 1 | Agent accounts `agent-ro` / `agent-rw` and the jump host (`make agent-access-seed`, `make agent-access-bootstrap`); pin host keys; later sudo grants with [`make agent-access-sudo-grant`](../orchestration/ansible/roles/agent_access/README.md#granting-sudo) | 3 | `scripts/agent-ssh agent-ro@node01 hostname` works with strict host keys |
| 2 | Proxmox identities for templates, sandbox, Terraform, and host-key reads (Path 1 step 3); store each token in Secrets Manager | 3 | Each token refused outside its scope |
| 3 | Guardrails in [`.claude/settings.json`](../.claude/settings.json) for the new targets | 3 | Every Tier 2 target runs without a prompt |
| 4 | Agent sandbox host: plan, apply, pin key, converge, store its token ([`agent-sandbox.md`](./agent-sandbox.md)) | 3 | Outer firewall checks pass |
| 5 | Inner templates, `clean-baseline` snapshot, end-to-end check | 2 | Quota, TTL, and range violations refused; `gc` reaps |
| 6 | Build the agent VMs (`workbench01`, `workbench02`), and run agent sessions there | 3 | `make check` and a sandbox command run from each VM |
| 7 | GitHub identities, after the organization and its Project ([grumpyLab-core#122](https://github.com/grumpyLab/grumpyLab-core/issues/122)): one GitHub App per agent and one for the coordinator, installed on all the organization's repositories, with the permissions in `agent-hosts.yaml` and neither workflows nor administration. Generate each App's key and place it only where it is used ([reissuable secrets](./access-specification.md#reissuable-secrets)): an agent's root-only on its VM (`make agent-github-key`), the coordinator's with mode `0600` in the workstation's key folder, under the name `key_file` in `agent-hosts.yaml`; the move leaves no download. A lost key is replaced by a new one. Then the token helpers: the `agent_host` role on each VM; on the workstation, [`scripts/coordinator_github.py`](../scripts/coordinator_github.py) in the coordinator's sessions | 3 | `make coordinator-github-check` passes; `gh auth status` names the App, on each agent VM and in a coordinator session; a test pull request shows the App as its author, not the operator |

Step 6 can run in parallel with the DNS work in Path 1 step 6; the coordinator's part of step 7 can run as soon as the organization exists. After step 5, Path 1 steps 6–10 and new work enter the AI-PDLC loop: agents build and test at Tier 2 in the sandbox, and the operator approves Tier 3 steps queued in the work backlog.
