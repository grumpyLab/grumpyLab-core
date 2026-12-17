# VM Templates

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-15

Cloud image templates for Proxmox, built by [`scripts/pve-template`](../../scripts/pve-template) as described in [`docs/vm-template-workflow.md`](../../docs/vm-template-workflow.md).

- [`cloud-images.yaml`](cloud-images.yaml) — the image catalog: sources, release resolution, checksums and signatures, guest settings, provisioning, and size defaults. It holds no VMIDs or placement; those are in `metadata/config/private/proxmox-templates.yaml`.
- [`keys/`](keys/README.md) — vendor signing public keys, verified out of band.
- [`snippets/`](snippets/) — cloud-init snippets installed on Proxmox storage by the access bootstrap.

Template naming, tags, and lifecycle are specified in [`docs/technical-specification.md`](../../docs/technical-specification.md#cloud-template-lifecycle).
