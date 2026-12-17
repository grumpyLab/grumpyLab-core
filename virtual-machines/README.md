# Virtual Machines

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-15

This area holds VM-specific definitions and supporting metadata.

- `definitions/` — logical VM instances and their roles
- `templates/` — golden images and build templates
- `roles/` — reusable VM role descriptions
- [`size-classes.yaml`](size-classes.yaml) — VM size classes ([rules](../docs/technical-specification.md#vm-size-classes))

Keep Ansible inventory minimal and store richer VM intent here instead.

VM template workflow guidance is documented in [`docs/vm-template-workflow.md`](../docs/vm-template-workflow.md).

VMID preferences and guardrails are documented in [`docs/technical-specification.md`](../docs/technical-specification.md#vmid-allocation-policy):

- `1` + last octet of the primary address for online VMs (`192.0.2.11` is `1011`); `2` + last octet on the private segment
- `9NIG` for templates (node digit, image slot, generation) and `8NIG` for their test clones
- `6xxx` for agent sandbox guests
- `7xxx` for restore and drill copies
