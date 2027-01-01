# Terraform Modules

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2026-12-25

> See [`README.md`](../../../README.md) for the documentation hub and [`docs/specifications/technical-specification.md`](../../../docs/specifications/technical-specification.md#infrastructure-workflow) for the infrastructure workflow.

One module exists:

- [`proxmox-vm/`](proxmox-vm/main.tf): a VM on a Proxmox node, cloned from a cloud image template. An installation's private root builds every VM with it. A container host is such a VM too; what makes it one is the role `podman_runtime`.

**Deferred,** each until there is a reason to write it. There is no empty stub for any of them.

| Module | Worth writing when |
|---|---|
| `podman-host` | container hosts need Terraform settings that other VMs don't have |
| `kubernetes-node` | the cluster's VMs are planned, and need settings that `proxmox-vm` doesn't have |
| `opnsense` | the firewalls are to be managed by Terraform; today Ansible reads and compares them |
| `network-segment` | bridges or VLANs on the nodes are to be made by Terraform |
| `synology-nfs` | the storage appliance's shares are to be made by Terraform |
