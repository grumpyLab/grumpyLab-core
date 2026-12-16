# grumpyLab Technical Specification

**Kind:** specification  
**Status:** Accepted implementation baseline  
**Intended path:** `docs/technical-specification.md`  
**Last updated:** 2026-12-14<br>
**Audience:** Operators, maintainers, contributors  
**Scope:** Concrete implementation choices, workflows, and operational guidance

> This document is the canonical technical reference for the current `grumpyLab` implementation.
> Use [`architecture-specification.md`](./architecture-specification.md) for architectural intent, [`data-specification.md`](./data-specification.md) for schema and metadata definitions, and [`access-specification.md`](./access-specification.md) for accounts, access and secrets.
> Names and addresses here are those of the invented [example lab](./example-lab.yaml). An installation keeps its own values in its configuration.

---

## Repository Structure and Ownership

The repository keeps implementation concerns separated so contributors can place changes predictably.

| Path | Primary role |
|---|---|
| `iac/terraform/` | Infrastructure definitions and provider-backed resources |
| `orchestration/ansible/roles/` | Host-focused configuration management |
| `orchestration/ansible/playbooks/` | Ordered workflow orchestration across systems |
| `orchestration/argocd/` | GitOps orchestration for Kubernetes |
| `orchestration/rundeck/` | Day-2 operational workflows and job coordination |
| `services/containers/` | Podman-based services and bootstrap operator tooling |
| `services/kubernetes/` | Kubernetes workloads and overlays |
| `services/dns/` | OctoDNS configuration, rendered outputs, and zone definitions |
| `hosts/`, `virtual-machines/`, `metadata/` | Descriptive system intent and execution inputs |

For the contributor-facing placement guide, see [`repo-structure.md`](./repo-structure.md).

### The core and a configuration

The core holds the code and the rules; a configuration holds one installation's facts, in the same paths (`metadata/…`, `hosts/…`) as listed in [`configuration-layout.tsv`](../metadata/configuration-layout.tsv) ([configuration tree](./data-specification.md#configuration-tree)).

- **Finding the configuration.** `GRUMPYLAB_CONFIG_DIR` holds the absolute path of the configuration tree. `scripts/checkout_paths.py` alone decides whether a path belongs to the core or to the configuration; `make`, scripts and tests ask it, and Ansible reads the inventory from the configuration. A wrong or relative path **MUST** stop `make`; it never falls back to other data.
- **Toolbox mounts.** The toolbox mounts the core and the configuration (`/workspace/config`). `scripts/toolbox` translates a host path into the container and **MUST** refuse one outside its mounts.
- **Terraform roots and modules.** The roots, their lock files and their state are in the configuration and **MUST NOT** move; the modules are in the core, and the roots find them through `TF_VAR_core_dir` ([below](#terraform-roots-and-modules)).
- **The core commit.** A configuration names the core commit it uses in `core.ref`; the core names no configuration. Targets that change a live system **MUST** refuse a core at another commit.
- **Examples refuse live systems.** `grumpylab-config.yaml` marks a configuration `example: true` or `false`. Every target that reaches a live system **MUST** refuse `example: true`.
- **Two checks.** `make check` **MUST** validate the core with its own small test data in `tests/config` and ignore `GRUMPYLAB_CONFIG_DIR`, so that no installation's data reaches a public log. `make config-check` validates a configuration: its layout against `configuration-layout.tsv`, its facts, and the tests that check an installation's own values. A configuration's CI checks out the core at `core.ref` and runs `make config-check`.
- **Tests are core code; their values come from the configuration they are given.** A test **MUST NOT** hold an installation's value in its own text: it reads the value from the configuration (`tests/configuration.py`). `tests/config` holds invented data for every file a test reads. A test that checks an installation's own values is marked `real_configuration`: `make config-check` runs exactly those on the configuration it checks and fails if one skips, and they skip only where the configuration given is test data or an example. A value an installation expects that no configuration file states yet gets a file of its own, optional in `configuration-layout.tsv`, never a private test.
- **Order of changes.** A change that needs both sides goes to the core first, then to the configurations.

#### Terraform roots and modules

- **A module** is a reusable unit in the core, under `iac/terraform/modules/<name>` (today `proxmox-vm`). It **MUST NOT** hold an installation's facts: no default for a name, an address, a domain or a login. The root passes every such value.
- **A root** is one Terraform working directory in the configuration, under `iac/terraform/environments/<name>` (for example `private` and `agent-sandbox`). It holds the providers, the installation's values, read from the configuration's files, its `.terraform.lock.hcl` and its state. A root **MUST NOT** be in the core, and its state **MUST NOT** leave the configuration.
- **`core_dir`.** Each root **MUST** declare the variable `core_dir` with `const = true`, and **MUST** reach the core only through it:
  - its modules: `source = "${var.core_dir}/iac/terraform/modules/proxmox-vm"`;
  - the core files it reads, such as `virtual-machines/size-classes.yaml` (`local.core`).

  Terraform accepts only literals and `const` variables in a `source`, from version 1.17.2, the toolbox's.
- **Relative, never absolute.** `core_dir` is the core checkout relative to the root, for example `../../../../../grumpyLab`. An absolute path would make Terraform copy the module into `.terraform/modules`, and a plan would use a stale copy.
- **Who sets it.** `scripts/checkout_paths.py core-dir-from ROOT` computes it, after resolving links in both folders. `scripts/private-tf`, `scripts/sandbox-host-tf` and the `make tf-*` targets **MUST** set `TF_VAR_core_dir` on every run, replacing any value from the caller's environment.
- **What is refused:**
  - A root refuses a missing `core_dir`, an absolute one, and one that doesn't start with `../`. Its `validation` runs at `init`.
  - A `core_dir` where the module isn't stops `init`.
  - `core-dir-from` refuses a core at the root or inside it, and a root that doesn't exist.
- **One relative position.** `.terraform/modules/modules.json` records the module folder relative to the root. `init`, `plan` and the apply of a saved plan **MUST** see the core at the same relative path. After the module source or the layout of the two checkouts changes, the root **MUST** be initialised again before its next plan.
- **Validation.** `make tf-check` formats and validates every root without a backend, with `core_dir` set. In a core alone it validates the test data's roots (`tests/config`), and `tests/test_terraform_core_dir.py` validates roots copied outside the checkout.

---

## Network Implementation Guidance

An installation **SHOULD** segment its networks to separate management, trusted services, experimental workloads, DMZ exposure, and IoT isolation. The example lab's values illustrate the guidance.

Implementation guidance includes:

- treating the firewall pair's shared addresses on each segment (`192.0.2.1`, `203.0.113.1`, `198.51.100.1`) as the gateways when HA is active
- keeping the FS segment (`198.18.2.0/24`) unrouted for security (storage isolation): hosts that need it are dual-homed. A firewall name and address reserved there (`fw01-fs`, `198.18.2.1`) is a placeholder that is deliberately not implemented: no interface, VIP, or gateway may be configured for it without a new decision
- keeping DMZ-to-trusted access deny-by-default
- limiting storage access to required protocols and flows
- allowing the storage appliance (`nas01`) and similar storage systems to remain dual-homed where operationally justified
- keeping Proxmox hosts multi-homed so management, storage, and workload paths stay separable

See the [data specification](./data-specification.md#network-segment-model) for the segment model.

---

## DNS and Certificate Implementation

### DNS

DNS remains a **repo-owned**, Git-reviewed workflow rooted in `services/dns/`.

Current implementation choices:

- public DNS authority through **Cloudflare**
- private DNS rendered locally with an RFC2136/BIND9 path scaffolded for later use
- operator execution through the managed repo `.venv` on the host, or the bootstrap toolbox, which **MUST** use its image's Python and not the host's `.venv`
- entrypoints through supported `make` targets or `./scripts/octodns`

DNS changes are expected to follow this pattern:

1. update the zone definition under `services/dns/`
2. validate configuration
3. review the planned diff
4. apply only from an approved operator environment
5. verify public and private resolution behavior

### Certificates

Certificate implementation currently assumes:

- **Let’s Encrypt** as the issuing authority
- **DNS-01** validation through Cloudflare
- one certificate per host name, and no wildcard certificates. A certificate **MAY** also carry the service names its host answers to, as the [LDAP certificates](./runbooks/converge-identity-server.md#5-certificates) do
- automated renewal wherever possible
- vault-backed or otherwise protected secret storage for provider credentials

The [`cert_get_put`](https://github.com/grumpyLab/grumpyLab-ansible-cert_get_put) collection does this for every certificate: it requests and renews them with certbot in a container, and installs them on the hosts. No separate certbot service is used besides it.

Supporting services such as this one are typically expected to run as private operator-managed services unless a different placement is documented.

---

## Authentication and Authorization Implementation

Accounts, logins and least-privilege rules are in the [access specification](./access-specification.md#accounts). Private identity runs on OpenLDAP (ADR-009 in the [architecture specification](./architecture-specification.md#architectural-decision-summary)).

---

## Secret Leakage Prevention Implementation

Moved to the [access specification](./access-specification.md#leakage-prevention).

### Secrets Manager integration

The rules for Secrets Manager, secret sourcing and changes to the root `.env` are in the [access specification](./access-specification.md#secrets-manager-integration); usage is in [`../secrets/README.md`](../secrets/README.md#bitwarden-secrets-manager).

---

## Configuration Management vs Orchestration

### Configuration management

Configuration management means making a node or reusable node role converge to a desired state.

Typical home in this repo:

- `orchestration/ansible/roles/`

Typical examples:

- baseline OS tuning
- package installation
- service enablement
- kubelet, Podman, firewall, or utility host setup

#### Converge layers

Ansible configures a host in layers. They are not the platform layers L0-L9 of the [architecture specification](./architecture-specification.md#layered-operating-model), which say what the lab depends on.

| Converge layer | Question it answers | Examples |
|---|---|---|
| **Base** | Is it a managed Linux host? | `converge-base.yml` |
| **Platform** | What kind of host is it? | `converge-proxmox-node.yml`, `converge-podman-host.yml`, `converge-agent-host.yml` |
| **Service** | What does it do? | `converge-dns-server.yml`, `converge-identity-server.yml`, `deploy-podman-services.yml` |
| **Site** (not built) | Everything, in order | `site.yml` |

[`layers.yml`](../orchestration/ansible/layers.yml) lists each role and playbook with its layer, and the exceptions with their reasons. [`tests/test_ansible_layers.py`](../tests/test_ansible_layers.py) enforces these rules:

1. A role **MUST** belong to exactly one layer. Image builds, day-2 operations and appliances are outside the layers.
2. A playbook **MUST** use only roles of its own layer, and **MUST** import the next lower layer that its hosts have, before its own roles. A playbook for hosts of several platforms imports the base.
3. A limit of a playbook **MUST** also bind the layers it imports.
4. A role **MUST NOT** depend on a higher layer.

A difference between hosts **MUST** be a setting or a condition, never a copied role list (the tests find a base role outside the base playbook; other copies are unchecked). Checks that can refuse a host come before the first role that changes it (unchecked: the order in each playbook).

#### Base configuration

Every Linux host in the configuration's inventory (`metadata/inventory/private/hosts.yml`) **MUST** have the base: it belongs to the group `managed_linux`, and [`converge-base.yml`](../orchestration/ansible/playbooks/converge-base.yml) applies the base to it, alone (`make base-converge`) or as part of every platform and service converge. Anything added to it needs the operator's approval.

| Part of the base | Role | Exception | Check |
|---|---|---|---|
| cloud-init has finished | `cloud_init_base` | Proxmox nodes, which have no cloud-init | The converge stops if cloud-init failed |
| `agent-ro` and `agent-rw`, with the repository's keys; `agent-ro` reads the system logs | `agent_accounts` | Agent VMs: `agent-ro` only | `tests/test_agent_accounts.py`; `scripts/agent-login-check` on the host |
| Common packages, sshguard, the time zone, the `at` scheduler | `common_baseline` | — | A second run reports no changes |
| Automatic updates | `common_baseline` | Proxmox nodes, which are patched in stages, and the sandbox host (`testbed01`), which the [weekly patch test](#patch-test) updates. | A second run reports no changes |
| Extra local accounts: none today. Never one for emergencies ([rule](./access-specification.md#logins-on-hosts)) | `local_users` | — | `tests/test_baseline_family_maps.py` |
| Guest agent | `qemu_guest_agent` | Physical hosts | A second run reports no changes |

Hosts without the base, each with its reason, are in `agent_access_exceptions` in the configuration's `metadata/config/private/agent-access.yaml`. A described host that is neither in `managed_linux` nor listed fails `tests/test_agent_accounts.py`. The sandbox host is not in the inventory: `converge-sandbox-host.yml` adds it while it runs and applies the base to it. It is disposable; [how long it may live](#sandbox-host-rules) is specified with the sandbox.

A host is **finished** when the base is applied, a second run reports `changed=0`, and `scripts/agent-login-check` prints `PASS`. **Unchecked:** nothing records that this was done; the runbooks ask for it.

Every **MUST** about Ansible in the specifications **MUST** name the check that enforces it, or say that it is unchecked. **Unchecked** itself: reviewers look for it.

### Orchestration

Orchestration means coordinating ordered actions across systems or over time.

Typical homes in this repo:

- `orchestration/ansible/playbooks/`
- `orchestration/argocd/`
- `orchestration/rundeck/`

Typical examples:

- bootstrap sequencing
- maintenance windows
- staged rollout or reboot coordination
- GitOps deployment waves

---

## Deployment Workflows

### VMID allocation policy

VMIDs are readable at a glance and paired with tags: the VMID tells an operator what a VM is, and tags are the only thing tooling selects on.

| VMID | Purpose | Rule |
|---|---|---|
| `1` + last octet | Online or frequently used VMs on the primary segment | `1` followed by the last octet of the primary address, for example `old-dns-a` (`192.0.2.31`) is `1031` and `testbed01` (`192.0.2.70`) is `1070` |
| `2` + last octet | Online VMs on the private segment (Terraform-managed) | For example `app01` (`203.0.113.42`) is `2042` |
| `6000-6999` | Agent sandbox guests, only inside the nested sandbox host ([Agent sandbox](#agent-sandbox)) | Allocated lowest free; reaped when their expiry tag passes |
| `7000-7999` | Restore and drill copies | Allocated lowest free; tagged `src-<vmid>` and with an expiry tag; removed after use |
| `8NIG` | Template test clones | Mirrors the template under test (`9101` is tested as `8101`); destroyed after the test |
| `9NIG` | Cloud image templates ([Cloud template lifecycle](#cloud-template-lifecycle)) | `N` = node digit (`1`-`3` for `node01`-`03`, `0` inside the sandbox host); `I` = the image's `vmid_slot` in [`cloud-images.yaml`](../virtual-machines/templates/cloud-images.yaml); `G` = generation slot `0`-`9`, reused round-robin |

Policy guardrails:

1. Online VMs **MUST** use the address-derived VMID; an exception (for example a VM without a static address) **MUST** be documented with the VM.
2. Template VMIDs **MUST** follow `9NIG` inside the target's `vmid_block` (`9N00-9N99`) in the configuration's `metadata/config/private/proxmox-templates.yaml`, with the test block mirroring it in `8xxx`; image slots are unique in the catalog.
3. The nodes are standalone, so a VMID only has to be free on the node a VM runs on, but the NFS dump store is shared: a VM restored onto another node (migration) **MUST** get a VMID that is free there. Address-derived IDs and the node digit in template IDs keep that true by construction.
4. Lifecycle state (`candidate`, `tested`, `current`, `retired`, `failed`, expiry) lives in tags, never in the VMID, so promotion never renumbers a template. Consumers **MUST** select templates by tags, never by VMID.

Account UIDs and GIDs follow the same idea, a reserved block per purpose: see [Account UID and GID allocation](./data-specification.md#account-uid-and-gid-allocation).

#### VM size classes

VMs are sized by class, not one by one. The classes and their figures (vCPU, maximum and minimum RAM, root disk, guest swap) are in [`size-classes.yaml`](../virtual-machines/size-classes.yaml), their only home; the host data fields are in the [data specification](./data-specification.md#vm-size-fields).

1. Every VM of the private Terraform root **MUST** name a class in its host data. The agent sandbox host, its guests, and template build and test VMs are sized by their own configuration.
2. A VM **MAY** depart from its class only through an override in its host data that records the reason; `make config-validate` rejects one without it.
3. Root disks hold the operating system, packages, logs, and container images. Non-ephemeral data **SHOULD** live on NFS.
4. Memory balloons between the class's minimum and maximum. A VM starts at its minimum, so the minimum **MUST** be enough to run its workload. Turning ballooning on or off restarts a running VM.
5. A VM's sizes, its class with its overrides, **MUST** fit its node: no more vCPUs than the node has CPU threads (Proxmox refuses to start such a VM) and no more maximum memory than the node has. The node's capacity is in its host data ([fields](./data-specification.md#vm-size-fields)). `make config-validate` refuses a VM that doesn't fit unless its overrides bring it within, and lists an unknown capacity as pending, unchecked until it is read.

#### Snapshot names

Snapshots are named, not numbered:

| Name | Use | Retention |
|---|---|---|
| `pre-<change>-<YYYYMMDD>` | Manual snapshot before a change, for example `pre-pve-upgrade-20261208` | Removed once the change is confirmed |
| `auto-<schedule>-<YYYYMMDD>t<HHMM>` | Scheduled snapshots (the `auto` prefix used by common tools such as `cv4pve-autosnap`) | Pruned by count per schedule |
| Fixed name, for example `clean-baseline` | Reset points that tooling restores (the agent sandbox host) | Kept; retaken deliberately |

Every snapshot's description **SHOULD** say who took it and why. Snapshot names use lowercase letters, digits, and dashes (Proxmox allows letters, digits, `_`, and `-`, starting with a letter).

See [`docs/vm-template-workflow.md`](./vm-template-workflow.md) for the operator flow that uses these ranges.

#### Backup jobs

For all permanent VMs, not only new ones:

1. Every permanent VM **MUST** be in a Proxmox backup job on the node it runs on, also when it can be rebuilt from the repository.
2. Building, moving or removing a permanent VM **MUST** include its backup job ([steps](./vm-template-workflow.md#phase-5-add-the-vm-to-its-nodes-backup-job)). The nodes are standalone and the jobs list VMs by number, so nothing adds a new VM or moves an entry by itself.
3. Sandbox guests, the sandbox host, templates, test VMs, and the stopped copy that a move leaves behind are excluded.

**Check:** `scripts/pve-backup-check`, as the Tier 1 identity, compares each node's jobs with the configuration's `metadata/config/private/proxmox/backup-jobs.yaml`, and reports a VM whose newest finished backup is too old, a permanent VM in no job, and a job that differs. A VM that is not permanent is listed there with its node and the reason. Nothing runs it on a schedule yet.

#### Host names in operator commands

Commands and procedures written for the operator (runbooks, backlogs, scripts, agent hand-offs) **MUST** address hosts by FQDN (in the example lab `<host>.lab.example.net`) or IP address. Short host names **MUST NOT** be assumed to resolve; only hosts configured with the lab DNS search domain resolve them. Configuration and inventory **MAY** keep short names where the tooling supplies the domain.

### Cloud template lifecycle

Templates are built from the image catalog [`cloud-images.yaml`](../virtual-machines/templates/cloud-images.yaml) onto the targets in the configuration's `metadata/config/private/proxmox-templates.yaml` by [`scripts/pve-template`](../scripts/pve-template). The catalog holds no placement; placement holds no image details; neither is repeated in code.

- **Supply chain.** The vendor checksum file **MUST** be verified against a pinned signing key when the catalog declares a signature; an unsigned source **MUST** state `unsigned_reason`. Proxmox downloads the image itself and **MUST** check it against the trusted digest. Vendor keys are reviewed changes in [`keys/`](../virtual-machines/templates/keys/README.md).
- **Name.** `tmpl-<image-id>-<YYYYMMDD build date>-<first 8 hex of digest>`.
- **Tags.** `template`, `img-<image-id>`, `rel-<release>`, `ver-<upstream version>`, `built-<YYYYMMDD>`, `sha-<first 12 hex of digest>`, `base-<base template VMID>` on derived images, `from-<node>-<vmid>` on replicated templates (the node and VMID they were copied from, for example `from-node01-9101`; distinct from `src-<vmid>`, which is reserved for `7xxx` restore copies), and exactly one lifecycle tag. The description records source URL, checksum URL, full digest, signature status or signer, and test results.
- **Lifecycle.** `candidate` (built) → `tested` (a full clone booted and passed the smoke test) → `current` (at most one per image and target) → `retired` (kept up to the target's `retention`, then pruned). A template whose smoke test fails, or that a rollback replaces, becomes `failed` and is never selected again. Templates are full-cloned, so pruning never affects running VMs, and consumers **MUST NOT** replace running VMs when `current` moves; rebuilding from a newer template is an explicit replace.
- **Derived images** (for example `pve-9`) are cloned from their base image's newest `tested` or `current` template and tagged with its VMID; their digest covers the base and the build playbook and role. A derived template **MUST NOT** become `current` unless the base it was built from is `current` or is promoted in the same batch.
- **Refresh and promotion.** `refresh` builds what changed, tests it, and promotes each template that passes its smoke test, base images first, and continues past a failed image. The template it replaces becomes `retired` and is the rollback option: targets keep one (`retention: 1`), and `rollback` makes it `current` again. A manual `promote` moves templates left `tested` (`refresh --no-promote`) as one batch; `template-pending` shows that batch first.
- **Replication.** A target with `source` in `proxmox-templates.yaml` never builds; it carries `source` and `transfer_storage` in place of build settings. `replicate` (and `refresh` on such a target) copies only the source's `current` template: it dumps it onto the transfer storage with the source's identity, restores it into the target's block as `candidate`, and **MUST** fail and destroy the copy unless its `sha-` tag and recorded digest match the source. The copy keeps the source's provenance tags, gets `from-<node>-<vmid>`, and a derived image's `base-<VMID>` names the target's own base, which **MUST** be the copy of the source template's base. On the target the copy gets a quick boot check, not the full smoke test, which runs only on the source: a full clone in the test block with cloud-init `ip=dhcp` passes when the guest agent answers; its address is reported, not required. A copy that passes is promoted like a built template; one that fails becomes `failed`. The dump is deleted whether or not the restore worked. Native builds on a replicated target remain a fallback that needs a configuration change, not a mode of `replicate`.
- **Tiers.** The `templates` pool is a Tier 2 class on every node ([Access tiers](./access-specification.md#access-tiers)). `refresh` and `replicate` on any target are Tier 2, including the promotion inside them of templates that passed their smoke test or copies that passed the boot check. `plan`, `build`, `test`, `list`, and the promotion preview (`pending`) are Tier 2. `prune` is Tier 2: inside the target's VMID blocks it removes `retired` templates beyond the target's `retention`, `failed` templates, `candidate` and `tested` templates older than `current`, and build or test VMs older than the target's `stale_vm_hours`. `rollback` is Tier 2, because it moves back to a tested and approved state. A standalone `promote` is Tier 3: the agent runs it only after the operator approves the exact command. Inside the nested sandbox host, which is wholly a Tier 2 class, `promote` stays Tier 2.
- **Access.** Builds use the target's `template-builder` token; SSH to build VMs goes through an [agent jump host](./access-specification.md#agent-jump-hosts) with the VM's host key read through the guest agent, never trusted on first use. Each replicated target has its own `template-builder@pve!grumpylab` token (the nodes are standalone, so each is a separate identity with its own secret), scoped by pool to restore, boot-check, retag, promote, and prune in that node's `templates` pool; the source's token also holds `VM.Backup` on its `templates` pool to write and delete the dump.

### Agent sandbox

The Tier 2 sandbox is a nested Proxmox VE host (ADR-008), configured in the configuration's `metadata/config/private/agent-sandbox.yaml` and operated as described in [`agent-sandbox.md`](./agent-sandbox.md):

- the sandbox host **MUST** sit behind an operator-owned VM firewall that admits management only from the [agent jump hosts](./access-specification.md#agent-jump-hosts) and allows outbound traffic only to the configured resolvers and listed internet services, never to other private ranges
- the outer node grants agents nothing beyond the `sandbox-operator` identity (power, snapshot, rollback, and host-key reads on the sandbox pool)
- inside the nested host, the `agent@pve` token **MAY** manage VMs, templates, storage, and networks but **MUST NOT** hold user, realm, or node system rights
- every sandbox guest **MUST** carry an expiry tag within the configured maximum TTL and stay within the configured VMID range and quotas; `sandbox gc` destroys guests whose expiry has passed or is missing

<a id="sandbox-host-rules"></a>The sandbox host itself is disposable, with a maximum lifetime before it is rebuilt. The numbers are in `outer.lifetime` and `outer.idle`:

| Rule | Check |
|---|---|
| **Lifetime.** The host **MUST** be rebuilt 30 days after it was built at the latest. Age counts from the creation of its VM, also while it is off; a reset to the snapshot does not change it. | Unchecked: nothing starts the rebuild. `sandbox-list` shows the age and warns from day 25. |
| From day 30 it **MUST NOT** take new guests. Guests that exist may finish, up to the longest guest lifetime (72 hours) after day 30. | `scripts/sandbox` refuses `create`, `up` and a longer `extend` (`tests/test_sandbox_host.py`) |
| It **SHOULD** be rebuilt earlier after a new `pve-9` template, or when it no longer converges cleanly. | Unchecked |
| **Nothing unique.** Results, keys or data **MUST NOT** exist only there. | Unchecked |
| **Firewall first.** No guest may be created unless the live outer firewall is exactly the configured one. | `scripts/sandbox` compares them before each `create` and `up` (`tests/test_sandbox_host.py`) |
| **Idle shutdown.** The host **MUST** shut itself down after 60 minutes without use, and **MUST NOT** start with its node. | A timer on the host (`tests/test_sandbox_idle.py`); `on_boot` in the Terraform root |
| It **MUST NOT** shut down while a guest has time left, a task or template job runs, or someone is logged in or connected. If a check fails, it stays up. | The same |
| Commands that need the host **MUST** start it and wait until it answers. | `scripts/sandbox`, `scripts/pve-template` (`tests/test_sandbox_host.py`) |

<a id="patch-test"></a>**The weekly patch test.** The sandbox host gets Proxmox VE updates before the real nodes do ([runbook](./runbooks/test-proxmox-patches.md)):

| Rule | Check |
|---|---|
| The test **MUST** run every 7 days, and at once for an urgent security fix. | Unchecked: nothing starts it. `sandbox-list` shows when it is due. |
| It updates the host in place and reboots it, and only while nobody uses the host. | `make sandbox-host-patch-test` refuses otherwise (`tests/test_patch_sets.py`) |
| It records the exact version of every package, and a failure too. | The same |
| Nothing else **MAY** update the host. | `tests/test_patch_sets.py` |
| A real node **MUST** only get versions that passed at least 7 days ago, or 24 hours for an urgent security fix. | Unchecked: no command applies a set yet. `production_from` in the record gives the time. |

These checks keep agents to the rules. The security boundary stays the outer firewall and the outer node's permissions.

### Proxmox API identities

<a id="tier-1-proxmox-identity"></a>Moved to the access specification: [Proxmox API identities](./access-specification.md#proxmox-api-identities), including the [Tier 1 identity](./access-specification.md#tier-1-proxmox-identity).

### Proxmox pools

Proxmox pools are trust and lifecycle boundaries: `templates` (cloud templates), `agent-sandbox` (the sandbox host), `production` (workload VMs of the private Terraform root), `foundation` (foundational infrastructure VMs, such as the multi-role DNS/LDAP VMs: operator-applied only, and future unattended identities get no write rights there), and `agent-hosts` (the VMs that agent sessions run on, [below](#agent-hosts-pool)), defined per endpoint in the configuration's `metadata/config/private/proxmox-access.yaml`.

- framework identities **MUST** get VM write rights only through ACLs on a pool, never on `/vms` or `/`
- VMs not built by the framework **MUST NOT** be in any pool a framework identity can write to
- every standalone node uses the same standard pool names; a node carries a pool only when it hosts that lifecycle

<a id="agent-hosts-pool"></a>**`agent-hosts`** is for the agent VMs (`workbench01` and `workbench02`). An agent that could write to its own host's pool could roll back, stop or clone that host and the credentials on it, so:

- the pool is operator-applied only, like `foundation`: `terraform@pve` is its only writer
- no agent or unattended identity **MAY** hold write, power, snapshot or console rights on it
- agent VMs **MUST NOT** be placed in any other pool. They stay out of `foundation` so that a later repair grant on that pool never reaches the agents' own hosts

The configuration defines the pool in `proxmox-access.yaml` and the VMs in `hosts/agents/agent-vms.yaml`. Creating them is Tier 3.

### Infrastructure workflow

1. update metadata and infrastructure definitions
2. review Terraform formatting, initialization, validation, and plan output
3. apply approved infrastructure changes
4. converge hosts with Ansible
5. deliver workloads through Podman or Argo CD
6. validate DNS, TLS, auth, and observability outcomes

### Podman workflow

1. define the service under `services/containers/`
2. prepare the host through configuration management
3. deploy or restart the service
4. validate health, logs, metrics, and certificate behavior

### Kubernetes workflow

1. define workload manifests under `services/kubernetes/`
2. commit and review the change
3. let Argo CD reconcile desired state
4. validate sync health, ingress behavior, metrics, and rollback posture

### Bootstrap and recovery order

Bootstrap ordering has one home: the dependency layers (L0 toolbox through L9 day-2) and the build-from-scratch, failure-recovery, and AI-PDLC enablement paths in [`bootstrap-order.md`](./bootstrap-order.md).

### Operator toolbox prerequisites

The bootstrap toolbox **MUST** stay workstation-agnostic; its only host dependency is Podman:

1. Podman must be installed and running (on macOS, an initialized and started `podman machine`).
2. `podman compose` must have a discoverable compose provider on `PATH` (for example `podman-compose` or a Docker Compose plugin).
3. Operators should run preflight verification before bootstrap execution.
4. Once AI-PDLC enablement completes, the toolbox also runs on a platform VM for scheduled and agent work; the workstation toolbox remains the break-glass entry point ([`bootstrap-order.md`](./bootstrap-order.md#operator-toolbox)).

Operator environment bias:

- The repository root `.env` is the canonical local operator environment file.
- Toolbox-local `.env` files are not supported for bootstrap workflows.
- Bootstrap automation and compose startup should consume the root `.env` consistently.

Use [`../services/containers/bootstrap/podman-compose/README.md`](../services/containers/bootstrap/podman-compose/README.md#macos-prerequisites-and-preflight) for the canonical preflight commands (macOS today; other workstations are a backlog item) and [`../services/containers/bootstrap/podman-compose/README.md`](../services/containers/bootstrap/podman-compose/README.md#troubleshooting-macos-podman-compose) for troubleshooting and remediation.

---

## Agent Execution and Access

AI agents (GitHub Copilot and Claude Code) follow the shared instructions in [`../AGENTS.md`](../AGENTS.md) and the same toolchain and validation gates as human operators.

The lifecycle agents work through, from design to approval, is specified in [`ai-pdlc-specification.md`](./ai-pdlc-specification.md).

### Execution environment

- Agents **MUST** run Terraform, Ansible, OctoDNS, and secret tooling from the bootstrap toolbox image, either inside the container (Dev Containers) or from the host through `scripts/toolbox` / `make tb CMD='...'`.
- `make check` is the core's validation gate, on its own test data: unit tests, Terraform format and validation without a backend, Ansible syntax-check, `ansible-lint`, `yamllint`, a gitleaks history scan, and the [publication check](data-specification.md#publication-check). CI runs the same target in the toolbox image ([`.github/workflows/validate.yml`](../.github/workflows/validate.yml)). `make config-check` validates a configuration ([above](#the-core-and-a-configuration)).
- The hosted Copilot coding agent ([`.github/workflows/copilot-setup-steps.yml`](../.github/workflows/copilot-setup-steps.yml)) cannot reach the private network and is limited to Tier 0.

### Access tiers

Moved to the access specification: [Access tiers](./access-specification.md#access-tiers).

#### Grants

Moved to the access specification: [Grants](./access-specification.md#grants).

#### Grants by PR approval

Moved to the access specification: [Grants by PR approval](./access-specification.md#grants-by-pr-approval).

#### Tier 1 catalog

Moved to the access specification: [Tier 1 catalog](./access-specification.md#tier-1-catalog).

#### Elevated access

Moved to the access specification: [Elevated access](./access-specification.md#elevated-access).

#### Requirements

<a id="agent-jump-hosts"></a>Moved to the access specification: [Agent access requirements](./access-specification.md#agent-access-requirements), including the [agent jump hosts](./access-specification.md#agent-jump-hosts).

---

## Observability and Operations

The platform baseline should include:

- Prometheus
- Grafana
- Alertmanager
- Loki or equivalent log aggregation
- blackbox checks
- optional tracing as the platform matures

Operational expectations:

- observability components should remain useful during partial failures
- every service should have a health model, logging destination, and metrics or telemetry path
- day-2 procedures such as patching, backups, and recovery drills should be automatable through repo-owned workflows

---

## Validation and Runbooks

### Minimum validation gates

| Area | Expected validation |
|---|---|
| Terraform | formatting, validation, and reviewed plan output |
| Ansible | linting and convergence or check-mode validation |
| DNS | OctoDNS validation, plan review, and resolution checks |
| Certificates | issuance and renewal path verification |
| Podman | container health and dependency checks |
| Kubernetes | manifest validity and Argo CD sync health |
| Secrets | pre-commit secret scan pass, CI secret scan pass, SARIF report available (artifact, or code scanning when enabled) |
| Observability | metrics, logs, and alerts visibly working |
| Recovery | backup and restore approach documented |

### Required runbook themes

The repository should maintain runbooks for:

- provisioning new VMs
- onboarding standalone hosts
- converging Proxmox nodes
- building Podman hosts
- deploying private Kubernetes
- DNS change and rollback
- certificate renewal failure response
- identity outage response
- secret leakage triage, rotation, and history-remediation response
- observability stack recovery

These runbooks do not need to live in one file, but they should stay consistent with this technical baseline.
