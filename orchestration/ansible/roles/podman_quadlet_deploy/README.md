# podman_quadlet_deploy

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2026-12-15

Deploys and manages Podman quadlet units on Podman VM hosts.

## Responsibilities

- copy quadlet unit files from repository to host
- reload systemd when unit files change
- enable and manage generated service units

## Key Variables

- `podman_quadlet_deploy_services`
- `podman_quadlet_deploy_source_dir`
- `podman_quadlet_deploy_target_dir`
