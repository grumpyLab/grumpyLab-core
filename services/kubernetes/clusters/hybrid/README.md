# Hybrid Kubernetes cluster scaffolding

**Kind:** README

> See [`README.md`](../../../../README.md) for the documentation hub and [`docs/architecture-specification.md`](../../../../docs/architecture-specification.md#service-placement-and-runtime-bias) for the placement model.

## Purpose

Use this directory for manifests or overlays that bridge **private and public Kubernetes service placement**.

## Status

Currently **scaffold-only**. No dedicated hybrid cluster overlays are defined here yet.

## Add content here when

- a service needs Kubernetes placement across public and private concerns
- hybrid-specific manifests differ from the default private cluster layout
- Argo CD needs a separate hybrid application root or overlay structure
