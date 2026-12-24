# VM Template Workflow

**Kind:** runbook (in review)  
**Status:** Active runbook  
**Intended path:** `docs/vm-template-workflow.md`  
**Last updated:** 2026-12-23  
**Audience:** Operators, maintainers, agents  
**Scope:** Cloud image templates, Terraform Full Clone provisioning, and Ansible baseline convergence

This runbook covers the private VM workflow from template creation through host convergence. The normative rules (naming, tags, lifecycle, VMID blocks, tiers) are in [`technical-specification.md`](technical-specification.md#cloud-template-lifecycle).

## Where things are defined

| What | Where |
|---|---|
| Images: sources, signatures, guest settings, provisioning, defaults | [`metadata/virtual-machines/images/cloud-images.yaml`](../metadata/virtual-machines/images/cloud-images.yaml) |
| Vendor signing keys | [`metadata/virtual-machines/images/keys/`](../metadata/virtual-machines/images/keys/README.md) |
| Targets: node, storage, pool, VMID blocks, build network, images per target | The configuration's `metadata/config/private/proxmox-templates.yaml` |
| API identities, roles, ACLs, token secret names | The configuration's `metadata/config/private/proxmox-access.yaml` |
| API URLs and pinned CA certificates | The configuration's `hosts/hypervisors/proxmox-standalone-nodes.yaml` and `metadata/config/private/proxmox/ca/` |

No VMID, URL, storage name, or bridge is written in code. Templates are found by tags, never by VMID.

## One-time setup per target (Tier 3)

1. Name the node's CA file as `api_ca_file` in `proxmox-standalone-nodes.yaml`: `metadata/config/private/proxmox/ca/<node>.pem`. The next step writes it.
2. Apply the access model: `make proxmox-access-bootstrap PROXMOX_ACCESS_LIMIT=<node> ANSIBLE_CHECK=1`, review, then run it without `ANSIBLE_CHECK`. It creates the `templates` pool, the `template-builder@pve!grumpylab` token and its ACLs, enables `import` content on the image cache storage, installs the vendor-data snippet, and enables the datacenter firewall with permissive host policies. It also pins the node's API CA; commit that file in a pull request.
3. Store each new token secret from `secrets/runtime/proxmox-tokens/` in Secrets Manager under its `secret_env` name, put it in `.env`, and delete the file.
4. Set the target's `build_network.addresses` to free static addresses.

## Phase 1: Build, test, and promote templates

```bash
make template-refresh                                # Tier 2: build, test, and promote what changed
make template-rollback TEMPLATE_IMAGE=debian-13      # Tier 2: back to the previous template
make template-prune                                  # Tier 2: remove what nothing will select again
make template-pending                                # Tier 2: templates left tested, waiting for template-promote
make template-list
```

`template-refresh` is the routine entry point: for each image enabled on the target, base images first, it builds a new candidate when the vendor image or the build inputs changed, tests the newest untested candidate, and promotes it to `current` if it passes. The template it replaces becomes `retired`: that is the rollback option, and targets keep one. A failure is logged with guest diagnostics and the run continues with the next image; the summary lists what was promoted. `TEMPLATE_ARGS=--no-promote` leaves passing templates `tested` for a manual `template-promote`. Add `TEMPLATE_ARGS=--all-targets` to cover every target. The single steps (`template-plan`, `template-build`, `template-test`) remain for debugging.

Omit `TEMPLATE_IMAGE` to act on every image enabled for the target; add `TEMPLATE_TARGET=<target>` for a target other than the first.

`build`:

1. Lists the vendor index, picks the newest release (or the pinned one), fetches the checksum file, and verifies its signature when the catalog requires one.
2. Skips the image if a non-retired template with the same digest exists (`--force` through `TEMPLATE_ARGS=--force` rebuilds).
3. Has Proxmox download the image into the cache storage, checked against that digest (`download-url --checksum`); cached images are reused.
4. Creates the VM from the cached image (`import-from`) with the catalog's guest settings, a cloud-init drive, a static build address, a throwaway SSH key, and the vendor-data snippet that starts the guest agent.
5. Reads the VM's SSH host key through the guest agent and provisions it with Ansible through a jump host with strict host-key checking ([`template_provision`](../orchestration/ansible/roles/template_provision/README.md)): updates, packages, services, then cleanup so each clone is unique.
6. Removes the build network and key, records provenance in tags and the description, converts the VM to a template, and tags it `candidate`.

A derived image (`pve-9`) is cloned from its base image's newest `tested` or `current` template, tagged `base-<VMID>`, and runs its `build_playbook` first, so one refresh can rebuild a base and everything derived from it. A failed build is destroyed unless `TEMPLATE_ARGS=--keep-failed`.

`test` full-clones the newest candidate as its mirrored test VMID (`9101` is tested as `8101`), boots it without `ciuser`, logs in as the login the build baked in (its `login-` tag, the target's `login_user`), verifies that cloud-init finished with no error or deprecation, the OS family, the services, name resolution, and unique host keys over SSH, destroys the clone, and tags the template `tested`, or `failed` if any check fails.

Refresh promotes automatically. For templates left `tested`, `template-pending` lists, for each image, the newest `tested` template that is newer than `current`, and `template-promote` (Tier 3: the agent runs it only after the operator approves the exact command) moves all of them at once and retires the previous ones. A derived template moves only with the base it was built from. `TEMPLATE_IMAGE=<id> TEMPLATE_ARGS='--vmid N'` promotes one specific template. Promotion does not touch running VMs: the `proxmox-vm` module ignores clone-source changes.

`template-rollback` (Tier 2: it returns to a template that was tested and approved) makes the newest `retired` template `current` again and marks the replaced one `failed`. `template-prune` removes `retired` templates beyond the target's `retention`, `failed` templates, candidates and tested templates older than `current`, and build or test VMs left by interrupted runs (older than `stale_vm_hours`); `TEMPLATE_ARGS=--dry-run` lists them first.

### Replicate templates to the other nodes


A replicated target needs its own `template-builder` token and access, set up once.

In the example lab, `node02` and `node03` never build. They are replicated targets (`source: node01` in `proxmox-templates.yaml`) and get `node01`'s `current` template, which already passed the full test suite there:

```bash
make template-replicate TEMPLATE_TARGET=node02                         # Tier 2: every image enabled on the target
make template-replicate TEMPLATE_TARGET=node03 TEMPLATE_IMAGE=debian-13
make template-plan TEMPLATE_TARGET=node02                              # preview: replicate, resume, skip, or blocked
make template-list TEMPLATE_TARGET=node02
```

`template-refresh` on a replicated target does the same: it replicates what changed on the source. For each image, base images first:

1. **Dump on the source.** vzdump of the source's `current` template onto `transfer_storage` (in the example lab `nfs-nas01-vms`, mounted by every node), with the source's `template-builder` token. Other backups of that VMID are never pruned.
2. **Restore on the target.** `qmrestore` through the API into the next free generation slot of the target's block (`9101` becomes for example `9201`), into the `templates` pool on `local-lvm`. The copy's `sha-` tag and recorded digest must match the source, or the copy is destroyed.
3. **Retag.** The provenance tags stay; the lifecycle becomes `candidate`, `from-node01-<vmid>` records the source, and a derived image's `base-<VMID>` names the target's own base.
4. **Boot check on the target.** A full clone in the test block (`9201` as `8201`) starts with cloud-init `ip=dhcp` and passes when the guest agent answers; the DHCP address is reported if the guest gives one. The clone is always destroyed, and the copy becomes `tested`, or `failed`.
5. **Promote.** The copy becomes `current`; the previous one becomes `retired`, the rollback option (`make template-rollback TEMPLATE_TARGET=node02 TEMPLATE_IMAGE=<image>`, Tier 2).
6. **Clean up.** The dump is deleted from the shared store whether or not the restore worked. A run interrupted between dump and delete leaves a `vzdump-qemu-91IG-*` file there to remove by hand.

A copy already `current` is skipped; a `candidate` or `tested` copy left by an interrupted run is boot-checked and promoted without a new dump; a `failed` copy blocks the image until `template-prune` removes it or `TEMPLATE_ARGS=--force` makes a new copy. `TEMPLATE_ARGS=--no-promote` leaves passing copies `tested`. `template-build` refuses a replicated target; native builds there are a fallback that needs a configuration change.

## Phase 2: Provision running VMs with Terraform

Use the private Terraform environment and the [`proxmox-vm`](../iac/terraform/modules/proxmox-vm/) module. Set `template_image` to a catalog image id; the module clones that image's one `current` template on the VM's node, and the plan fails if there is none or more than one.

```bash
make tf-init-private
make tf-plan-private
make tf-apply-private
```

The module enforces Full Clone behavior (`clone.full = true`) and supplies cloud-init data for the SSH key, network, and DNS settings. With `cloud_init_login_from_template = true` it sets no `ciuser`, and the key goes to the login baked into the template ([specification](technical-specification.md#cloud-template-lifecycle)); set it only once every image the root uses has a `current` template with a `login-` tag: the module looks up only a template tagged `login-<cloud_init_user>` and fails the plan otherwise. Without it, the VM gets `cloud_init_user` as `ciuser`, and cloud-init reports the deprecated `user:` string.

## Phase 3: Converge with Ansible

After first boot and cloud-init completion:

```bash
make vm-converge
```

It applies the [base](./technical-specification.md#base-configuration) to the group `cloud_vms`.

## Phase 4: DNS workflow

Update the private DNS zone under `services/dns/zones/` (in the example lab `lab.example.net.yaml`) as needed.

```bash
make config-validate
make dns-plan
make dns-apply
```

## Phase 5: Add the VM to its node's backup job

Every permanent VM needs this when it is built, moved or removed ([rule](technical-specification.md#backup-jobs)). The example is for `node02`.

1. Change the VM's job in the configuration's `metadata/config/private/proxmox/backup-jobs.yaml`, in a pull request, and merge it.
2. Open an [elevated-access grant](access-specification.md#elevated-access) for `agent-rw` on the node. The preview needs it too, because only root there can read the jobs.
3. Preview it. This changes nothing. It shows what would change, the jobs that only the node has, and every permanent VM that is in no job:

   ```bash
   make proxmox-backup-jobs PROXMOX_LIMIT=node02 ANSIBLE_CHECK=1
   ```

4. Set it (Tier 3):

   ```bash
   make proxmox-backup-jobs PROXMOX_LIMIT=node02
   ```

   If it stops halfway, no VM has lost its job: VMs are added first and taken out last. Settle the error and run it again.

5. Check it: `scripts/toolbox python3 scripts/pve-backup-check node02`. A new VM has no backup until the job's next run, so it is reported until then.

- **Moved VM:** list it in a job of the new node and take it off the old node's, then set both nodes. A stopped copy left on the old node goes under `not_permanent`, with its reason. Otherwise the old job backs up the stopped copy, and retention deletes good backups in its favour.
- **Removed or replaced VM:** removing a VM can drop it from its job, depending on how it is removed. After a replacement, check that it is still listed. Take a removed VM out of `backup-jobs.yaml` too: the target refuses a job that names a VM which the node doesn't have.

## Full Clone policy

grumpyLab uses a Full Clone bias for operational independence and simpler recovery: removing or pruning a template never affects VMs cloned from it. Linked Clone is intentionally out of scope.
