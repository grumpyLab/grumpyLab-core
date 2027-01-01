# VM Sizes and Images

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2026-12-23

What VMs are made from. The machines themselves are in a configuration's `hosts/`.

- [`size-classes.yaml`](size-classes.yaml): what each size class provides ([rules](../../docs/specifications/infrastructure-as-code-specification.md#where-a-value-comes-from))
- [`images/cloud-images.yaml`](images/cloud-images.yaml): the catalog of cloud images, with sources, checksums and signatures, guest settings, and provisioning. Where templates are built, and their VMIDs, is in a configuration's `metadata/config/private/proxmox-templates.yaml`.
- [`images/keys/`](images/keys/README.md): the vendors' public signing keys, and how each was checked
- `images/snippets/`: cloud-init data that the Proxmox access role installs on the nodes

Templates: [rules](../../docs/specifications/technical-specification.md#cloud-template-lifecycle) and [steps](../../docs/runbooks/vm-template-workflow.md). VMIDs: [policy](../../docs/specifications/technical-specification.md#vmid-allocation-policy).
