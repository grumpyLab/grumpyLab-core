# grumpyLab Data Specification

**Kind:** specification  
**Audience:** Operators, maintainers, contributors  
**Last updated:** 2027-01-01  
**Status:** Accepted modeling baseline  
**Scope:** Metadata, inheritance, environment classification, what may be published, and platform data models  
**Normative:** Yes: the RFC 2119 and RFC 8174 keywords, in capitals, state what is required

> This document is the canonical source for the repo’s metadata and modeling rules.
> Use [`architecture-specification.md`](./architecture-specification.md) for architectural intent and [`technical-specification.md`](./technical-specification.md) for implementation and operational workflows.
> Names and addresses here are those of the invented [example lab](../example-lab.yaml). An installation keeps its own values in its configuration.

---

## Environment and Designation Model

Every service, host, or higher-level definition **SHOULD** use explicit environment and designation metadata.

| Designation | Meaning | Typical examples |
|---|---|---|
| `public` | Internet-facing resources and services | `status.example.net`, `mail.example.net` |
| `private` | Internal-only systems and services | `vault.lab.example.net`, `grafana.lab.example.net` |
| `hybrid` | Services spanning public and private responsibilities | DNS, email, edge ingress, some observability flows |

`hybrid` **SHOULD** be used when a service crosses trust zones, publishes across both domains, or has distinct internal and external operational concerns.

The designation is about reach only. Who may read a file is a separate question, answered under [Publication](#publication).

---

## Publication

"Public" has two meanings in this project:

| Meaning | Question | Values |
|---|---|---|
| **Reach** | Who can reach a service? | `public`, `private` or `hybrid`: the [designation](#environment-and-designation-model) |
| **Publication** | Who may read a file? | Everyone, or only the operator: the repository it is in ([repositories](./architecture-specification.md)) |

These rules cover everything in a public repository, not only its files: file names, commits, tickets, pull requests and CI logs. They apply from its first day, also while it is still private.

| | Rule | Check |
|---|---|---|
| **1** | A service's designation **MUST NOT** decide whether its file is published. | Unchecked |
| **2** | What describes this lab **MUST** stay private. What another lab could use **MAY** be public. In doubt, it **MUST** stay private. | Every file of the core is public, and so is the example's; an installation's configuration is its own private repository. Which paths are a configuration's is in [`scripts/checkout_paths.py`](../../scripts/checkout_paths.py). The [publication check](#publication-check) refuses a file at such a path. Whether any other new file belongs in the core is the reviewer's judgment. |
| **3** | The content listed below **MUST NOT** be published. | `gitleaks` finds many kinds of secret, in CI and before a commit, but not all, so a planted file of each kind must prove its rule before a repository is published. The [lab-value scan](#publication-check) finds names, addresses, MAC addresses, accounts, keys, password hashes and dated quotes in published files. Habits, weaknesses and undated quotes are left to the review before publishing. |

Never published (rule 3):

- real host names, also short ones without their domain
- real addresses, accounts and keys
- the operator's dated quotes: the public text states the rule, the private record keeps the words
- open weaknesses
- this lab's Terraform roots, and any Terraform state

Public examples **MUST** use invented values instead: the [example lab](../example-lab.yaml)'s. One known exception: commits show the operator's e-mail address.

Where tickets go follows from these rules, and is specified with the [tickets](./ai-pdlc-specification.md#where-a-ticket-lives).

### Publication check

`make publication-check` runs [`scripts/publication_check.py`](../../scripts/publication_check.py) with the installation's configuration in `GRUMPYLAB_CONFIG_DIR`. It builds the installation's values at run time from there (the DNS zones, inventory, networks, host and configuration files, keys and certificates) and stores none. It scans the contents and names of every file of the core, also new ones that aren't in Git yet, and the branch's name and own commit messages.

| When | What runs |
|---|---|
| Before a push to the core | `make publication-check`, by the author ([checks](./ai-pdlc-specification.md#checks)) |
| Before a pull request, ticket or comment is posted | The same with `PUBLICATION_ARGS=<file>` on its text. `make work-file` does it by itself |
| When a configuration pins a core | `make config-check`, on that core. It comes after the merge, so it only finds what the author missed |
| `make check`, and the core's public CI | Only the paths: a file where a configuration's files belong, such as `hosts/`, is refused whatever it holds. They have only test data, so they scan for no values, and say so. The real values **MUST NOT** reach a public CI |

It names the place and the kind of each finding, never the value: a part of a path that holds one is shown as `[…]`. Run by itself with an example configuration, it fails, since it scanned nothing. `make publication-list` shows the values, and its output **MUST NOT** be posted. A finding that the operator accepts goes into the configuration's `metadata/publication/accepted.tsv` with `--accept`, as its place, its kind and a hash, in a pull request there.

Generic words such as Greek letters or `test` are not searched; they are left to the review. Neither are the addresses reserved for documentation and benchmarks, which the example lab uses. Texts that are already on GitHub are scanned only by hand, with the script's `github` and `history` commands.

### Names that sound public

| Name | What it is | Published? |
|---|---|---|
| `metadata/config/public/` | An installation's overrides for its internet-facing services. "Public" means reach. | No |
| `metadata/config/shared/` | An installation's service catalog and defaults, shared between the three scopes, not with other people | No |
| `grumpyLab-config-public` | A repository with an example configuration: the same layout, the three scopes included, with invented data. "Public" means publication. | Yes |

The two directories hold an installation's facts and **MUST NOT** be published as they are (unchecked). A general part of them **MAY** move to a public repository once the lab facts are out of it.

## Document kinds

Every Markdown document **MUST** name its kind in a `**Kind:**` line under its title. A document under review adds "(in review)", and the rules for its kind wait until its review is done. Tool entry points that only point to `AGENTS.md`, generated files, files with front matter (skills) and the backlogs being retired carry no Kind line. [`tests/test_document_kinds.py`](../../tests/test_document_kinds.py) checks the kinds, where the specifications are, a runbook's audience, and that a specification holds no numbered procedure of more than five commands. Templates are in [`docs/templates/`](../templates/).

**Where a specification is.** Every specification **MUST** be `docs/specifications/<name>-specification.md`, and that folder **MUST NOT** hold anything else. So its place, its name and its Kind line always say the same. Three are elsewhere: `AGENTS.md`, where tools look for it, the naming standard beside the names it governs (`metadata/naming/standards.md`), and the template, with the other templates.

**The header block.** Every document starts with the same block under its title (and its badges, if any). Its fields **MUST** come in this order, one per line:

1. `**Kind:**`, as below;
2. `**Audience:**`, who reads it;
3. `**Last updated:**`, a date `YYYY-MM-DD`;
4. `**Status:**` and `**Scope:**` (one sentence), each where it helps the reader.

A specification **MUST** have Status and Scope, and **MUST** end the block with `**Normative:** Yes: the RFC 2119 and RFC 8174 keywords, in capitals, state what is required`. No other kind has that line. The test checks the block, except in documents under review.

**What notices a breach.** Each section of a specification that has a MUST **MUST** have an entry in [`spec-trace.yaml`](../spec-trace.yaml): the files that carry its rules out, the tests and `make` targets that fail when one is broken, and, in plain words, what nothing notices. A change to a rule changes its entry in the same pull request. [`tests/test_spec_trace.py`](../../tests/test_spec_trace.py) checks that each entry is there and that what it names exists; whether it is right, only a reader can tell. That something is unchecked is no permission.

| Kind | What it is |
|---|---|
| **specification** | Normative rules, written primarily for agents, which **MUST** follow them ([AI-PDLC](./ai-pdlc-specification.md#specifications-first)). Requirements use the RFC 2119 keywords, reasons stay short and next to their rule, and people can read it too. |
| **runbook** | Steps for people: what the operator runs, clicks and compares, and what to do when a step fails. It links to the specification that explains it; nothing an agent needs is only in a runbook. |
| **explanation** | Why and how, for people, such as [`ai-methodology.md`](../ai-methodology.md) beside the [AI-PDLC specification](./ai-pdlc-specification.md). It sets no rule: where it and a specification differ, the specification counts. |
| **README** | What a folder holds and where its rules are. |
| **record** | Decisions and history, written once and not changed afterwards. |
| **retire** | A document on its way out: its open items become tickets, and its rules move into a specification. Also the pointer that stays for a while where a document lay before. |

---

## Network Segment Model

The private network is divided into these segments. The CIDRs are the example lab's; an installation's are in its `metadata/networks/segments.yaml`.

| Segment | CIDR | Trust intent | Typical contents |
|---|---|---|---|
| Primary | `192.0.2.0/24` | Highest trust | Firewalls, appliance management, Proxmox management, admin tooling |
| Trusted Services / FS | `198.18.2.0/24` | High trust | Trusted control services, mature private platforms, storage and NFS paths |
| Private Lab | `203.0.113.0/24` | Medium trust | Experimental Podman hosts, Kubernetes lab nodes, ephemeral workloads |
| DMZ | `198.51.100.0/24` | Lower trust | Reverse proxies, relays, intentionally exposed edge services |
| IoT | `198.18.168.0/24` | Untrusted | NAT’d IoT estate and isolated device traffic |

<a id="address-plan"></a>
### The address plan

An installation **MAY** write down what the last octet of its addresses says, in `address_plan` in its `metadata/networks/segments.yaml`. `make config-check` then compares every fixed address with it: the A records of the zones, the inventory, and the host files.

```yaml
address_plan:
  segments: [primary, fs, private, dmz]          # the /24 networks that follow the plan
  ranges:
    - {first: 11, last: 19, use: Hypervisors, files: ["hosts/hypervisors/*.yaml"]}
    - {first: 170, last: 189, use: DHCP, dhcp: true, segments: [primary]}
  outside:                                       # known exceptions, each with its reason
    old-host: it moves with the next rebuild
```

- A fixed address **MUST NOT** be in a range with `dhcp: true`; no exception is accepted, because two machines could get the same address. Ranges **MUST NOT** overlap on a segment.
- An address in no range gives a warning that names the gap. So does a machine in the range of another kind; `files` says which host files' machines belong in a range. Only an address that stands at the machine's own `name` says its kind; one that a firewall pair answers for another machine doesn't.
- A new address **SHOULD** come from the range of its use.
- An exception in `outside` for a name that has no fixed address any more gives a warning.

<a id="one-address-one-machine"></a>
**One fixed address, one machine,** with or without a plan. Two machines **MUST NOT** have the same fixed address; `make config-check` refuses it and names both, with their files.

- **A machine** is an entry in the inventory or a host file. In a host file its own addresses are those under `address`, `addresses`, `ansible_endpoint`, `storage_address` and `service_addresses`, at any depth, and the nearest `name` around them is the machine's. Addresses under other keys, such as an export's clients, aren't its own and aren't compared.
- **A name with a domain** is a machine of its own in each domain: `app01.lab.example.net` isn't `app01.other.example.net`. The name alone, `app01`, is either of them.
- **An address under a further key in a list isn't seen,** such as `addresses: [{ip: 192.0.2.40}]`, because a gateway may stand beside it. Write `addresses: [192.0.2.40]` or `addresses: [{address: 192.0.2.40}]`.
- **Several names in a zone** may point to one machine. But a machine's own name in a zone **SHOULD** point to one of its own addresses; `make config-check` warns when it points elsewhere, and names the record, its address and what the machine has.
- **An address that two machines share on purpose,** or that one takes over from the other, stands in `shared_addresses` in `metadata/networks/segments.yaml`, with its reason: `shared_addresses: {192.0.2.13: infra02 takes it over from infra01}`. The shared gateway of a firewall pair needs no line: it belongs to the pair's own name.

### Observed gateway and host values

The hosts that the network and storage depend on, with the example lab's values. An installation records its own in `metadata/networks/segments.yaml` and the host files under `hosts/`.

| Name | Value |
|---|---|
| `fw01-ha` shared gateway | `192.0.2.1` |
| `fw01a` | `192.0.2.2` |
| `fw01b` | `192.0.2.3` |
| `nas01` | `192.0.2.5` |
| `nas01-fs` | `198.18.2.5` |
| `node01` | `192.0.2.11` |
| `node02` | `192.0.2.12` |
| `node03` | `192.0.2.13` |

---

## Metadata Directories

| Path | Role |
|---|---|
| `metadata/config/shared/services.yaml` | Shared service catalog and common defaults |
| `metadata/config/shared/defaults/` | Reusable default values |
| `metadata/config/shared/templates/` | Shared templates and render inputs |
| `metadata/config/public/` | Public-scope overrides |
| `metadata/config/private/` | Private-scope overrides |
| `metadata/config/hybrid/` | Hybrid-scope overrides |
| `metadata/inventory/private/hosts.yml` | Minimal execution inventory for private automation |
| `metadata/inventory/public/` | Public inventory scaffolding and execution inputs |
| `hosts/` | Machines, physical and virtual: richer metadata and descriptive manifests |
| `metadata/virtual-machines/size-classes.yaml` | VM size classes: vCPU, RAM range, root disk, swap (no placement) |
| `metadata/virtual-machines/images/cloud-images.yaml` | Cloud image catalog: sources, signatures, guest settings, provisioning (no placement) |
| `metadata/config/private/proxmox-templates.yaml` | Template placement: the Linux versions that are kept, targets, storage, pools, VMID blocks, build networks |
| `metadata/config/private/proxmox-access.yaml` | Proxmox pools, custom roles, identities, ACLs, and token secret names |
| `metadata/config/private/agent-sandbox.yaml` | Agent sandbox host, firewall, NAT network, guest limits |
| `metadata/config/private/terraform-private.yaml` | Private Terraform root: provider node and identity |
| `metadata/config/private/commit-identity.yaml` | Agent identities, and the names that branches and commits **MUST NOT** hold ([identity](ai-pdlc-specification.md#identity)) |
| `metadata/networks/segments.yaml` | Segment CIDRs, the [address plan](#address-plan), firewall gateways, VM resolvers and search domain, Proxmox bridges |
| `metadata/publication/` | In a configuration: the accepted findings of the [publication check](#publication-check) |
| `docs/records/` | In a configuration: dated readings kept as data, such as a list of guests. Nothing builds on them, but the publication check looks for their names and addresses |

Execution inventory **SHOULD** remain minimal. Richer intent **SHOULD** go in `hosts/` and shared metadata files.

Image, placement, access, sandbox, and size-class files are validated together by `make config-validate`. Values that are not yet known are left empty with a `DISCOVER:` or `DECIDE:` comment; validation reports them as pending rather than failing, and tools refuse operations that need them.

### Configuration tree

`GRUMPYLAB_CONFIG_DIR` **MAY** name another configuration tree by its absolute path; unset, the configuration is this checkout. Paths inside the tree are the same as in this repository. `scripts/checkout_paths.py` is the one place that decides which paths belong to the configuration, and `make` looks the tree up once and exports it. The tree's `grumpylab-config.yaml` says `example: true` or `example: false`; a checkout that still holds its own configuration needs no such file. A wrong, relative or empty value, or an unclear file, **MUST** stop the tool, and anything that reaches a live system **MUST** refuse an example.

<a id="named-files"></a>
**Files that must not get lost.** `files` in `grumpylab-config.yaml` **MAY** name files of the configuration. When a named one is missing, every playbook **MUST** stop before its first task, a preview and a sandbox run too, and `make config-check` refuses the configuration. A file whose absence would take something away from hosts is marked `named` in the [layout list](../../metadata/configuration-layout.tsv): if an installation has it, `files` **MUST** name it. An installation without such a file names nothing.

```yaml
example: false
files:
  - metadata/config/private/sshd.yaml
```

A setting that names a file **MUST** name one of the configuration's own files, by its path from the top of the tree. The checks refuse any other path before they read it. A link in the configuration **MUST** lead to another of its own files, with the same ending. An error about a file **SHOULD NOT** quote its text: for YAML it gives the line number.

---

## Required Host and Service Properties

Richer host and service records **SHOULD** include these properties when applicable:

| Property | Purpose |
|---|---|
| `environment` | `public`, `private`, or `hybrid` |
| `host_type` | `physical` or `virtual` |
| `machine_arch` | e.g. `x86_64`, `arm64` |
| `runtime` | `vm`, `podman`, `kubernetes`, or `provider-native` |
| `platform_role` | System or service role |
| `segment` | Network segment assignment |
| `foundational` | `true` or `false` |
| `location` | Site, provider, or failure domain |
| `owner` | Responsible operator or team |
| `fqdn` | Canonical hostname or endpoint |

These properties make placement, recovery, and automation behavior easier to reason about.

### VM size fields

A VM sized by class (rules: [VM size classes](./infrastructure-as-code-specification.md#where-a-value-comes-from)) carries these fields in its host data under `hosts/`:

| Property | Purpose |
|---|---|
| `size_class` | Required. A class in `metadata/virtual-machines/size-classes.yaml` |
| `size_overrides` | Optional. Maps a class field (`cores`, `memory_mb`, `memory_min_mb`, `disk_size`, `swap_mb`) to its `value` and the `reason` for departing from the class |
| `cpu_type` | Optional. An exception from the node's own processor type: its `value`, for example `x86-64-v2-AES`, and the `reason` |

```yaml
size_class: small
size_overrides:
  disk_size:
    value: 20
    reason: Built before the size classes; growing the disk is a later change.
```

A `memory_min_mb` override of `0` removes the balloon device; one equal to `memory_mb` fixes the size and keeps the device.

A node's capacity is in its entry in `hosts/hypervisors/` under `capacity`: `cpu_threads` and `memory_mb`, each `null` until read on the node (`DISCOVER`). A VM's sizes are checked against the capacity that is known.

A node's `cpu_level`, beside `capacity`, is the newest of `x86-64-v1` to `x86-64-v4` that its CPU has, or `null` until read on the node (`DISCOVER`). In the node's `/proc/cpuinfo`, `v2` needs the flag `sse4_2`, and `v3` needs `avx2`, `bmi2`, `fma` and `movbe` among others. The [Linux versions](./technical-specification.md#linux-versions) kept as templates are checked against it.

### VM backup posture

`backup_posture` in a VM's host data says how the VM comes back. `rebuild-from-repo-and-weekly-node-backup` means both: it is rebuilt from the repository, and it belongs in its node's weekly backup job ([rule](./technical-specification.md#backup-jobs)). The field states intent; it does not show that the job lists the VM.

---

## Inheritance and Override Order

Configuration and metadata **MUST** inherit in this order:

1. `metadata/config/shared/`
2. scope-specific overrides under `metadata/config/{public,private,hybrid}/`
3. a group's own settings, in `metadata/config/<scope>/groups/<group>.yaml`; a group inside another one wins over it
4. a host's own settings, in `metadata/config/<scope>/hosts/<host>.yaml`

Host-specific values **MUST** win over broader defaults.

- **Which files are settings** for every host is marked with `settings` in the [layout list](../../metadata/configuration-layout.tsv). Every file that a playbook takes settings from, below `metadata/config/`, **MUST** have the mark. The descriptions of machines under `hosts/` are no settings: a playbook that needs one loads it by its path.
- **A file that a group needs.** A settings file that the hosts of an inventory group need **MUST** have that group in its line of the layout list. With a host in the group and without the file, every playbook **MUST** stop before its first task, a preview too, and `make config-check` refuses the configuration. An installation with no host in the group needs no such file, and a sandbox guest doesn't count.
- **One place for each name.** Within one step a setting **MUST** be in one file only, and there only once, because nothing says which of two wins. A setting **MUST NOT** have a name that Ansible gives a meaning of its own, and one that a group or a host sets **MUST** also have its usual value in step 1 or 2. `make config-check` refuses all of these.
- **How Ansible gets them:** through the vars plugin `grumpylab_settings`, for every play. A file that a playbook loads itself would win over all four steps, so [none does](./ansible-specification.md#settings).
- **A file for a group or a host** changes real hosts at their next converge. Before that converge, the preview (`ANSIBLE_CHECK=1`) on one of those hosts with the file **MUST** differ from the one without it only in the wanted thing (unchecked). A host that isn't built yet has no such preview: there its first converge counts.

---

<a id="secret-references"></a><a id="per-node-variable-names"></a><a id="account-uid-and-gid-allocation"></a>
## Secrets and Account IDs

[Secret references](./access-specification.md#secret-references), [per-node variable names](./access-specification.md#per-node-variable-names) and the [allocation of account UIDs and GIDs](./access-specification.md#account-uid-and-gid-allocation) are in the access specification.

---

## Required Operational Metadata

Every service definition **SHOULD** describe its operational posture, including:

- owner
- designation
- runtime
- FQDN
- health-check method
- logging destination
- metrics or telemetry path
- backup and restore posture
- runbook reference

This requirement helps keep operational readiness visible in the same ecosystem as deployment and inventory data.

A service that has a `runtime` in `metadata/config/shared/services.yaml` **MUST** name each of `owner`, `fqdn`, `health_check`, `logging`, `metrics`, `backup` and `runbook`, none empty. A `runbook`, of a service or of a host, **MUST** be the path of a document that exists in the core or in the configuration, for example `docs/runbooks/converge-dns-server.md`. `make config-validate` refuses it otherwise.

---

## Service Classification Guidance

Common classification patterns include:

| Service type | Typical designation | Typical runtime bias |
|---|---|---|
| DNS / identity / core control plane | `private` or `hybrid` | `vm` |
| observability tools | `private` | `podman` or `kubernetes` |
| edge ingress and mail flows | `hybrid` | context-dependent |
| utility application services | `private` | `podman` or `kubernetes` |
| public endpoints | `public` | provider-native, DMZ, or public Kubernetes |

These are the defaults; an exception **MUST** be documented with its reason.