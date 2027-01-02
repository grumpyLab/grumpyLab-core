# Infrastructure as Code

**Kind:** specification  
**Audience:** Agents, and people who change what exists in the lab  
**Last updated:** 2027-01-01  
**Status:** Proposed  
**Scope:** What exists outside a single host (VMs, their networks and sizes, storage, the firewall's objects): where it is defined, how a definition becomes real, and how a difference is found  
**Normative:** Yes: the RFC 2119 and RFC 8174 keywords, in capitals, state what is required

What exists in the lab is written down once, and made from there, mainly with Terraform. A rule that waits for a step of the [plan](https://github.com/grumpyLab/grumpyLab-core/issues/643) says so and binds from that step on; until then today's way holds, which it names. Names and addresses here are those of the invented [example lab](../example-lab.yaml).

## Purpose and borders

- **It ends where a VM boots with its login.** What is inside a host, and how a playbook is written, is in the [Ansible specification](./ansible-specification.md).
- **In which order** things are made and changed is [orchestration](./orchestration-specification.md). **Who may** plan and apply is in the [access specification](./access-specification.md#access-tiers).

## Layout

| Part | Where | Holds |
|---|---|---|
| Module | The core, `iac/terraform/modules/<name>` | How one kind of thing is made. No fact of an installation |
| Root | A configuration, `iac/terraform/environments/<name>` | The providers, the lock file, the state, and which modules are called with which data |
| Facts | A configuration, `hosts/` and `metadata/` | Every machine and network, once |
| Sizes | The core, `metadata/virtual-machines/size-classes.yaml` | What each size class provides |

- A module **MUST NOT** have a default for a name, an address, a domain or a login. The root passes every such value.
- A root **MUST NOT** be in the core, and its state **MUST NOT** leave the configuration.
- <a id="core-dir"></a>**`core_dir`.** A root **MUST** reach the core only through its variable `core_dir`, declared with `const = true` (Terraform 1.17.2 or newer): for its modules (`source = "${var.core_dir}/iac/terraform/modules/proxmox-vm"`) and for the core's files that it reads. It is the core's checkout relative to the root, never absolute: Terraform would copy the module then, and a plan would use a stale copy. A root **MUST** refuse any other value at `init`.
- `scripts/private-tf`, `scripts/sandbox-host-tf` and the `make tf-*` targets **MUST** set `TF_VAR_core_dir` themselves on every run (`scripts/checkout_paths.py core-dir-from ROOT`). `init`, `plan` and the apply of a saved plan **MUST** see the core at the same relative path; after a change there, or of a module's source, the root **MUST** be initialised again.

## Where a value comes from

For a size, the machine's own entry in `hosts/` wins over its size class, and gives a reason for each difference ([fields](./data-specification.md#vm-size-fields)). Everything else has one place.

- **A root computes, and holds no fact** (steps 1 to 3). It **MUST NOT** contain a machine's address, number or name, nor a list that repeats `hosts/` or `metadata/`. It reads them. Until then a root may keep what it has.
- A module **MUST NOT** have a default for a size, because the classes are its only home (step 5). Until then every call passes all sizes.
- Whether a VM is built **MUST** be a field of its entry in `hosts/` (step 4). Until then the root lists the names of those that are built, and a new VM needs its line there.
- Every VM of a root **MUST** name a size class. The sandbox host, its guests, and template build and test VMs are sized by their own configuration.
- A VM's sizes **MUST** fit its node: no more vCPUs than the node has threads, no more memory than it has. Memory balloons between the class's minimum and maximum, so the minimum **MUST** be enough for its workload. Turning ballooning on or off restarts a running VM.
- A VM's processor type **MUST** be its node's own (`host`), the default of the module `proxmox-vm`. VMs aren't moved between running nodes, so nothing needs a common, older type. The generic one hides features of the real processor and makes Linux guard against faults that the real one may not have, which slows it down. An exception stands in the VM's host data (`cpu_type`) with its reason; a VM that is to move between running nodes would be one. `make config-validate` rejects one without a reason. **A change takes effect when the VM is stopped and started, and Terraform's provider does that by itself during the apply.** So two VMs that stand in for each other **MUST** be changed one after the other, each in an apply of its own.
- The root disk holds the system, packages, logs and images. Data that has to last **SHOULD** lie on network storage; for containers the [pod layout](./technical-specification.md#the-pod-layout) says which.

## From a change to a real machine

1. Change `hosts/` or `metadata/`, and a root or a module only when a kind of thing changes. `make tf-check` and `make config-validate` pass.
2. `make tf-plan-private` saves the plan, and a person reads it.
3. The operator applies **that** saved plan with `make tf-apply-private` (Tier 3). An apply **MUST** take a saved plan and nothing else, show it again, and ask at the terminal.
4. A second plan **MUST** show no change. Then the host is converged.

- **Before every apply the plan of the unchanged configuration MUST be known to be empty.** What shows up there is [drift](#drift), and is settled first, in a change of its own.
- **Replacing one VM** is `make tf-plan-private REPLACE_VM=<name>` ([steps](../runbooks/vm-template-workflow.md#replace-one-vm)). It leaves a plan only when that replaces this VM and changes nothing else. After an apply that broke off, it also leaves one that only creates the missing VM, or that replaces the VM because Terraform marked it as tainted, and says which.
- A VM **MUST** be a full clone of the one `current` [template](./technical-specification.md#cloud-template-lifecycle) of its image. A newer template never replaces a running VM. `cloud_init_login_from_template = true` **MUST** be set only once every image that the root uses has a `current` template with a `login-` tag ([login](./technical-specification.md#cloud-template-lifecycle)).
- VMs in `production`, `foundation` and `agent-hosts` **MUST** be protected against removal by default. Taking the protection off is a Tier 3 step of its own.

## State and saved plans

State, saved plans and files with values **MUST NOT** be in Git. Agents don't read them ([rule](./access-specification.md#agent-access-requirements)).

## Drift

Drift is a difference between the configuration, the state and the real machines. It is found by a plan of the unchanged configuration for what Terraform makes, and by the commands in the next table for the rest.

- What this specification covers **MUST NOT** be changed by hand on a node, on the storage appliance or in the firewall, except to repair a failure. Such a repair **MUST** be put into the configuration on the same day.
- A difference **MUST** be settled in one of two ways: it is taken into the configuration, or the machine is put back. `ignore_changes` in a module is no third way: it **MUST** name its reason beside it.

## What is defined without Terraform

| What | Its definition | Compared with reality by | Still by hand |
|---|---|---|---|
| DNS records ([rules](./technical-specification.md#dns)) | The zone files in `services/dns/zones/` | `make dns-plan` | — |
| VM templates | `proxmox-templates.yaml`, the core's `cloud-images.yaml` | `make template-plan` | — |
| Pools, roles and API identities of a node | `proxmox-access.yaml` | `make proxmox-access-bootstrap` with `ANSIBLE_CHECK=1`: what is missing, not what is too much | The node's installation, its bridges and its storage |
| Backup jobs | `proxmox/backup-jobs.yaml` | `scripts/pve-backup-check` | — |
| Storage shares and exports | `hosts/storage/nfs-server.yaml` | `make ansible-validate-nfs` | Every share that isn't for containers |
| Firewall aliases | `firewall-policy.yaml` | The playbook `opnsense-aliases.yml` in check mode; no target runs it | Rules, NAT, VLANs, addresses |

What the table calls "still by hand" stays allowed by hand until a definition exists. It **MUST** have its export or its description in the configuration, so that a new device can be set up from it.

## Names and numbers

A root is called after what it holds (`private`), a module after the thing that it makes (`proxmox-vm`).

<a id="vmid-allocation-policy"></a>**VM numbers** say what a VM is. Tools **MUST** select by tags, never by number.

| Number | For |
|---|---|
| `1` or `2` + last octet of the address | VMs on the primary and on the private segment, for example `infra01` (`192.0.2.53`) is `1053` |
| `6000-6999` | Sandbox guests, only inside the sandbox host |
| `7000-7999` | Restored copies and drills, tagged `src-<number>` and with an expiry |
| `8NIG`, `9NIG` | Template test clones and templates: `N` the node's digit, `I` the image's `vmid_slot`, which **MUST** be unique in the catalog, `G` the generation. A template's number **MUST** lie in its target's `vmid_block` |

A VM that can't follow its address **MUST** say why in its entry. A number only has to be free on its node, but the shared dump store needs one that is free on both when a VM moves.

<a id="proxmox-pools"></a>**Pools** are borders of trust. An identity of the framework **MUST** get rights to write VMs only on a pool, never on `/vms` or `/`, and a VM that the framework didn't build **MUST NOT** be in such a pool. The names are the same on every node.

| Pool | For |
|---|---|
| `production` | Workload VMs |
| `foundation` | DNS and directory servers; only the operator applies, and a future unattended identity gets no right to write there |
| <a id="agent-hosts-pool"></a>`agent-hosts` | The VMs that agents work on, and never in another pool; only the operator applies, and no agent or unattended identity **MAY** have any right to write, start, snapshot or open a console there |
| `templates`, `agent-sandbox` | Templates; the sandbox host |

## When something new is allowed

| New | Only when | Otherwise |
|---|---|---|
| A VM | — | An entry in `hosts/`, and until step 4 its name in the root's list |
| A root | It needs a state of its own: another provider account, another person who applies, or a thing that is thrown away as a whole | More data for an existing root |
| A module | The same block would stand twice (step 2 does that for the VMs of a node) | The block stays in the root |
| A variable of a root | It is a secret, a key, or `core_dir` | A field in `hosts/` or `metadata/` |
| A variable of a module | Two calls need different values | A fixed value in the module |
| A provider | The operator has approved it, because it gets write access | — |

## What is checked

| Rule | By |
|---|---|
| Format, and that every root and module is valid | `make tf-check` |
| `core_dir`: missing, absolute or wrong | `tests/test_terraform_core_dir.py` |
| No fact in a root; no default for a size | `tests/test_terraform_facts.py`, for a real configuration in `make config-check`. It names what older roots still keep. `memory_min_mb` still has a default: [core#644](https://github.com/grumpyLab/grumpyLab-core/issues/644) |
| Size classes, overrides and another processor type with a reason, a VM that fits its node | `make config-validate`, `tests/test_vm_size_classes.py` |
| Only a saved plan, shown and confirmed; no file with values; secrets only in the environment | `tests/test_private_tf.py`, `tests/test_sandbox_host_tf.py` |
| VMs protected by default; pools from the inventory | `tests/test_private_tf.py` |
| An empty plan before and after an apply; no change by hand | Review: the ticket says so |

## When to change this specification

A new kind of thing outside a host, another tool than Terraform for one of them, or an exception that comes a second time. An exception **MUST** stand beside the code with its reason and its ticket.
