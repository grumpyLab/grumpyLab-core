# VM Template Workflow

**Kind:** runbook  
**Audience:** Operator  
**Last updated:** 2027-01-01  
**Status:** Active runbook  
**Scope:** From a cloud image to a running VM: the templates, the VM through Terraform, its converge, its DNS record, and its backup job

How templates are built, tested, copied, and named, and which command is in which tier: [technical specification, cloud template lifecycle](../specifications/technical-specification.md#cloud-template-lifecycle). Names here are those of the [example lab](../example-lab.yaml): `node01` builds, `node02` and `node03` get copies.

## One-time setup per target (Tier 3)

1. Name the node's CA file as `api_ca_file` in the configuration's `hosts/hypervisors/proxmox-standalone-nodes.yaml`: `metadata/config/private/proxmox/ca/<node>.pem`. The next step writes it. For a node whose web interface gets a certificate of the public CA, see [TLS to a Proxmox node](../specifications/access-specification.md#tls-to-a-proxmox-node).
2. Preview the access model, then apply it:

   ```bash
   make proxmox-access-bootstrap LIMIT=<node> ANSIBLE_CHECK=1
   make proxmox-access-bootstrap LIMIT=<node>
   ```

   It creates the `templates` pool, the `template-builder` token and its rights, and pins the node's API CA. Commit that CA file in a pull request. It also turns on the node's datacenter firewall, with [host policies that let everything through](../specifications/access-specification.md#proxmox-api-identities).
3. Store each new token secret from the configuration's `secrets/runtime/proxmox-tokens/` in Secrets Manager under its `secret_env` name, put it in `.env`, and delete the file.
4. On a node that builds, set the target's `build_network.addresses` in `proxmox-templates.yaml` to free static addresses.

## Phase 1: Build, test, and promote templates

An agent can do steps 1, 2, and 4.

1. Refresh the templates. This builds what changed, tests it, and promotes what passes:

   ```bash
   make template-refresh
   ```

2. Read the summary: it names what was promoted and what failed. A failed image doesn't stop the others. An image is "blocked" while another run is at work on it: wait until that has ended. The summary says so, and what to do if that run was broken off.
   When the catalog's [disk size](../specifications/technical-specification.md#cloud-template-lifecycle) changed, all images of that size are built again, `debian-13` before `pve-9`; name both if you name images. Then [copy them to the other nodes](#replicate-templates-to-the-other-nodes) again; `make template-list` shows the sizes.
   When only the build itself changed, such as the role `template_provision`, a refresh doesn't notice it for an image from a vendor: build it again with `make template-refresh TEMPLATE_IMAGE=debian-13 TEMPLATE_ARGS=--force`. The copies notice it by themselves.
3. If you kept templates back with `TEMPLATE_ARGS=--no-promote`, look at them and promote them (Tier 3):

   ```bash
   make template-pending
   make template-promote
   ```

4. Remove what nothing will select again. `TEMPLATE_ARGS=--dry-run` lists it first:

   ```bash
   make template-prune
   ```

**If a new template turns out bad,** go back to the one before: `make template-rollback TEMPLATE_IMAGE=debian-13`. On a node with copies, name the node too (`TEMPLATE_TARGET=node02`): without it, the command acts on the first target. Running VMs are never touched by a refresh, a promotion, or a rollback.

### Replicate templates to the other nodes

After `node01` has its `current` templates, copy them to each other node:

```bash
make template-plan TEMPLATE_TARGET=node02          # what would be copied
make template-replicate TEMPLATE_TARGET=node02
make template-list TEMPLATE_TARGET=node02
```

- **An image is "blocked":** the summary says why. If its last copy failed, `make template-prune TEMPLATE_TARGET=node02` removes it, then replicate again. If another run is at work on it, wait until that has ended.
- **A run was interrupted:** it can leave its dump on the shared store, a file `vzdump-qemu-91IG-*`. Remove by hand only the file with the source template's own number (`make template-list` shows it, for example `9101`) and the time of the interrupted run. Files with other numbers are backups of other VMs.

### Change which Linux versions are kept

1. Change `linux_versions` in the configuration's `proxmox-templates.yaml` ([what it can say](../specifications/technical-specification.md#linux-versions)), in a pull request, and merge it. `make linux-releases` shows whether a vendor has a newer long-term release.
2. Look at what would happen, then build:

   ```bash
   make template-plan
   make template-refresh
   ```

   The first lines say what `LTS` stands for, and which templates are of versions that aren't kept any more.
3. Copy the new templates [to the other nodes](#replicate-templates-to-the-other-nodes).
4. When you no longer need the old version, remove its templates, on each node. It asks you to type the image's name:

   ```bash
   scripts/toolbox make template-prune TEMPLATE_TARGET=node01 TEMPLATE_IMAGE=ubuntu-24.04 TEMPLATE_ARGS=--not-kept
   ```

## Phase 2: Provision running VMs with Terraform

1. Describe the VM in the configuration, with its `template_image`. The [onboarding runbook](onboard-standalone-host.md) has the fields.
2. Plan, read the plan, and apply it (Tier 3):

   ```bash
   make tf-init-private
   make tf-plan-private
   make tf-apply-private
   ```

   The plan fails if the VM's node has no `current` template of that image, or more than one.
3. Pin the new VM's SSH host key, and merge that change. Until then the converge is refused. The command is at the end of [step 4 of the onboarding runbook](onboard-standalone-host.md#4-provision-tier-3).

### Replace one VM

For a VM that is built again from its template. **Everything on its disk is lost,** so what it alone has is copied away first.

1. If the VM has `protection`, take that off in a change of its own, and apply it. Proxmox deletes no protected VM.
2. Plan with the VM's name, read the plan, and apply it (Tier 3):

   ```bash
   scripts/toolbox make tf-plan-private REPLACE_VM=app01
   scripts/toolbox make tf-apply-private
   ```

   The first command plans twice: it looks for the VM by its name, then plans its replacement. An earlier saved plan is deleted first. The new one is there only when it replaces this VM and changes nothing else. If anything else is pending, the command names it, and there is no plan to apply.

   **If the apply breaks off,** run the same two commands again. The first one says what it found: the VM is missing, and the plan only creates it, or the VM is half made and marked as tainted, and the plan deletes it and makes it again. Here too there is a plan only when it changes nothing else.
3. Pin the new host key: `make host-key-repin REPIN_HOST=app01.lab.example.net`, and merge that change. Then converge the VM, and put the protection back.

## Phase 3: Converge with Ansible

When cloud-init is done and the VM's host key is pinned and merged, apply the [base](../specifications/technical-specification.md#base-configuration) (Tier 3). Without a limit, this covers every host in `cloud_vms`:

```bash
make vm-converge LIMIT=app01
```

## Phase 4: DNS workflow

Add the VM's record to the private zone and apply it: [the onboarding runbook, step 6](onboard-standalone-host.md#6-register-it-in-dns-tier-3-for-the-apply).

## Phase 5: Add the VM to its node's backup job

Every permanent VM needs this when it is built, moved, or removed ([rule](../specifications/technical-specification.md#backup-jobs)). The example is for `node02`.

1. Change the VM's job in the configuration's `metadata/config/private/proxmox/backup-jobs.yaml`, in a pull request, and merge it.
2. Open an [elevated-access grant](../specifications/access-specification.md#elevated-access) for `agent-rw` on the node. The preview needs it too, because only root there can read the jobs.
3. Preview it. This changes nothing. It shows what would change, the jobs that only the node has, and every permanent VM that is in no job:

   ```bash
   make proxmox-backup-jobs LIMIT=node02 ANSIBLE_CHECK=1
   ```

4. Set it (Tier 3):

   ```bash
   make proxmox-backup-jobs LIMIT=node02
   ```

   If it stops halfway, no VM has lost its job: VMs are added first and taken out last. Settle the error and run it again.

5. Check it: `scripts/toolbox make pve-backup-check PVE_BACKUP_NODES=node02`. It lists the newest backup of every VM with its time. A new VM has no backup until the job's next run, so it is reported until then, also when it took over the number of a VM that was destroyed.

- **Moved VM** ([the whole move](move-a-vm.md)): list it in a job of the new node and take it off the old node's, then set both nodes. A stopped copy left on the old node goes under `not_permanent`, with its reason. Otherwise the old job backs up the stopped copy, and retention deletes good backups in its favour.
- **Removed or replaced VM:** removing a VM can drop it from its job, depending on how it is removed. After a replacement, check that it is still listed. Take a removed VM out of `backup-jobs.yaml` too: the target refuses a job that names a VM which the node doesn't have.
