# Kubernetes Cluster Manifests

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2026-12-15

> See [`README.md`](../../../../README.md) for the documentation hub and [`docs/specifications/technical-specification.md`](../../../../docs/specifications/technical-specification.md#kubernetes-workflow) for the Kubernetes workflow.

Place the private cluster manifests here.

Suggested structure:

- `kustomization.yaml`
- `namespaces/`
- `platform/`
- `apps/`
- `storage/`
- `networking/`

This path is the default source for the Argo CD root application scaffold.
