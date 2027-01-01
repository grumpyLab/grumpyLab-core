# Podman Services

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2026-12-28

> See [`README.md`](../../../README.md) for the documentation hub and [`docs/specifications/technical-specification.md`](../../../docs/specifications/technical-specification.md#podman-workflow) for the Podman workflow.

This directory contains Podman service runtime artifacts for VM-hosted workloads.

## Layout

- `quadlets/`: systemd quadlet units (`.container`, `.network`). No `.volume`: a container's files lie in the [pod layout](../../../docs/specifications/technical-specification.md#the-pod-layout)

## Deployment Model

- Runtime bias: private, non-foundational services
- Primary artifact format: quadlet units
- Primary execution path: Ansible playbooks and Make wrappers

## Build + Pull Strategy

Services can be sourced by either:

- pull of a pinned upstream image
- build from a local context and tag promotion pipeline

Use metadata under `metadata/config/private/podman/` to define source intent and pinning rules.
