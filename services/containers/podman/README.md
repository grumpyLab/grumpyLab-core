# Podman Services

**Kind:** README

> See [`README.md`](../../../README.md) for the documentation hub and [`docs/technical-specification.md`](../../../docs/technical-specification.md#podman-workflow) for the Podman workflow.

This directory contains Podman service runtime artifacts for VM-hosted workloads.

## Layout

- `quadlets/`: systemd quadlet units (`.container`, `.network`, `.volume`)

## Deployment Model

- Runtime bias: private, non-foundational services
- Primary artifact format: quadlet units
- Primary execution path: Ansible playbooks and Make wrappers

## Build + Pull Strategy

Services can be sourced by either:

- pull of a pinned upstream image
- build from a local context and tag promotion pipeline

Use metadata under `metadata/config/private/podman/` to define source intent and pinning rules.
