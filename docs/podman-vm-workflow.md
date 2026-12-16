# Podman VM Workflow

**Kind:** runbook  
**Status:** Active runbook scaffold  
**Intended path:** `docs/podman-vm-workflow.md`  
**Last updated:** 2026-12-06<br>
**Audience:** Operators, maintainers  
**Scope:** Deploying and validating Podman quadlet workloads on VM hosts

This runbook defines the execution path for private Podman workloads on VM hosts.

## Preconditions

1. Podman host exists in `metadata/inventory/private/hosts.yml` under `podman_hosts`.
2. Host and VM metadata are present in `hosts/podman/hosts.yaml` and `virtual-machines/definitions/private-platform.yaml`.
3. Quadlet artifact exists under `services/containers/podman/quadlets/`.
4. Service metadata exists in `metadata/config/shared/services.yaml`.
5. Private overrides exist in `metadata/config/private/podman/services.yaml`.

## Converge Host Baseline

```bash
make podman-converge ANSIBLE_LIMIT=<host>
```

## Deploy Services

```bash
make podman-deploy ANSIBLE_LIMIT=<host>
```

## Validate Services

```bash
make podman-validate ANSIBLE_LIMIT=<host>
```

## Inspect Logs

```bash
make podman-logs ANSIBLE_LIMIT=<host> PODMAN_SERVICE=whoami
```

## Secret Retrieval Pattern

- Enable `podman_bitwarden_enabled: true` in private Podman metadata when ready.
- Supply `BWS_PROJECT_ID` and a read-only `BWS_ACCESS_TOKEN` to the Ansible controller.
- Define secret keys and destination filenames in `podman_bitwarden_secret_entries`.
- Lookup happens on the controller; only secret values, not the access token, are
  delivered to managed hosts. See the [role documentation](../orchestration/ansible/roles/podman_bitwarden_secrets/README.md).

## Rollback Pattern

1. Restore previous image tag/digest in quadlet unit.
2. Re-run deploy playbook.
3. Re-run validate playbook.
