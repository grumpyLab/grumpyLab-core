# Podman VM Workflow

**Kind:** runbook  
**Audience:** Operator  
**Last updated:** 2026-12-29  
**Status:** Scaffold: not yet run from start to end on a real host  
**Scope:** Deploying, checking and rolling back a container service on a Podman host

How services are described, and how their secrets reach the host: [technical specification, Podman workflow](../specifications/technical-specification.md#podman-workflow). `<host>` is the host's name in the inventory group `podman_hosts`, and `whoami` stands for a service. Each converge and deploy is Tier 3.

## Before you start

- The host is in `podman_hosts` in the inventory and described in the configuration's `hosts/podman/hosts.yaml`.
- If the containers' files are on shares of a Synology NAS: the host has its `storage_address` there, and `make storage-shares SHARE=all` has opened the shares to it, first with `ANSIBLE_CHECK=1`. Until then its first converge can't mount them.
- The service has its quadlet under `services/containers/podman/quadlets/`, its entry in `metadata/config/shared/services.yaml`, and its settings for this installation in `metadata/config/private/podman/services.yaml`.
- If it needs secrets: they are in Secrets Manager, and `BWS_PROJECT_ID` and a read token are set where Ansible runs.

## Deploy

1. Set up the host. This applies the base and Podman:

   ```bash
   make podman-converge ANSIBLE_LIMIT=<host>
   ```

2. Deploy its services:

   ```bash
   make podman-deploy ANSIBLE_LIMIT=<host>
   ```

3. Check them:

   ```bash
   make podman-validate ANSIBLE_LIMIT=<host>
   ```

## When a service doesn't work

1. Read its log: `make podman-logs ANSIBLE_LIMIT=<host> PODMAN_SERVICE=whoami`.
2. If the new version is at fault, roll back: restore the image's earlier tag or digest in the quadlet, through Git, then deploy and check again (steps 2 and 3).
