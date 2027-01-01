# Onboard a Host on a Standalone Node

**Kind:** runbook  
**Audience:** Operator  
**Last updated:** 2027-01-01  
**Status:** Active runbook (each step is the tested workflow it links; this page puts them in order)  
**Scope:** A new permanent VM on one of the standalone Proxmox VE nodes, from its first line of data to a converged, named, and backed-up host

Names here are examples: the new VM is `app01.lab.example.net` at `192.0.2.40`, on the node `node01`. The steps follow the [VM template workflow](vm-template-workflow.md), which holds the commands' detail. Tiers are in the [access specification](../specifications/access-specification.md#access-tiers).

## 1. Decide (operator)

- **The name**, under the [naming standards](../../metadata/naming/standards.md).
- **The node**, and what else runs there.
- **The size class:** [`size-classes.yaml`](../../metadata/virtual-machines/size-classes.yaml).
- **The segment and address.**
- **The roles.**

A VM whose name is not confirmed is never planned.

## 2. Describe it in the configuration (a pull request)

1. **The VM:** one entry in the host data that its kind of host uses, such as `hosts/infra/infra-vms.yaml` for foundation VMs. It holds:
   - the name, with `name_confirmed: true`;
   - the node, the VMID, the address;
   - the size class;
   - the roles;
   - the catalog image (`template_image`).
2. **The Terraform root:** its name in `enabled_vms` in `iac/terraform/environments/private/vms.tf`. Only listed VMs are planned.
3. **The inventory:** the VM in its groups in the private inventory, `cloud_vms` among them, so that the base reaches it.
4. **Its name in the private zone:** a record under `services/dns/zones/`. It goes live in step 6.
5. **Check:** `make config-validate` lists what is still pending, and `make check` must pass.

## 3. Make sure a template exists (Tier 2)

The VM clones the one `current` template of its image on its node. If there is none, build, test, and promote it first: [Phase 1](vm-template-workflow.md#phase-1-build-test-and-promote-templates), and replicate it to the node if it is not the build node.

## 4. Provision (Tier 3)

```bash
make tf-plan-private        # review: one VM added, nothing else changed
make tf-apply-private
```

Then pin its SSH host key, read out of band: `make pve-host-key HOST_KEY_ARGS='app01 --write'`, then `make pins-pr`, and merge that pull request before the converge. After a rebuild the VM has a new key: `scripts/toolbox make host-key-repin REPIN_HOST=app01` reads it through the guest agent and opens a held PR that pins it; compare its fingerprint with the VM's console, then merge it. On an agent host the guard may ask the operator first: the step is the operator's.

## 5. Converge (Tier 3)

Once cloud-init has finished:

```bash
make vm-converge LIMIT=app01 ANSIBLE_CHECK=1    # review
make vm-converge LIMIT=app01
make vm-converge LIMIT=app01                   # second run: expect changed=0
```

**Always pass `LIMIT`.** A VM with a platform role converges through that role's playbook instead, which applies the same base. Then check agent access: `scripts/agent-login-check app01.lab.example.net` must print `PASS`.

## 6. Register it in DNS (Tier 3 for the apply)

```bash
make config-validate
make dns-plan        # review: only the new name
make dns-apply DNS_CHECKSUM=<the plan's checksum>
```

Check that `app01.lab.example.net` resolves to `192.0.2.40` from a client.

## 7. Back it up (Tier 3)

Add the VM to its node's backup job: [Phase 5](vm-template-workflow.md#phase-5-add-the-vm-to-its-nodes-backup-job). `make proxmox-backup-jobs` then sets the node's jobs from the configuration.

## Afterwards

The host's ticket records:
- the VMID;
- the node;
- the first converge's result;
- that the backup job lists it.

If the host can't be reached by SSH later, see [Reach a VM without SSH](vm-without-ssh.md).
