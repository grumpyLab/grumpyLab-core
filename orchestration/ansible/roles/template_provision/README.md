# `template_provision` role

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-23

> See [the technical specification](../../../../docs/technical-specification.md#cloud-template-lifecycle) for the template lifecycle.

Provision and clean a cloud template build VM: wait for first-boot cloud-init, apply updates, install the catalog's packages and enable its services, clean package caches, then reset cloud-init state and machine-id and remove SSH host keys, build access, history, and logs so every clone is unique. Last, it deletes the build user (the image's default user, UID 1000) with its home and cloud-init's `/etc/sudoers.d/90-cloud-init-users`, so templates carry no login account; each clone's cloud-init creates its own user (`template_provision_remove_build_user`, default `true`).

Run only by [`scripts/pve-template`](../../../../scripts/pve-template) through [`build-cloud-template.yml`](../../playbooks/build-cloud-template.yml). Inputs come from the image's `provision` block in [`cloud-images.yaml`](../../../../metadata/virtual-machines/images/cloud-images.yaml): `template_provision_package_manager` (`apt` or `dnf`), `template_provision_packages`, `template_provision_services`, `template_provision_upgrade`, and `template_provision_build_user`.
