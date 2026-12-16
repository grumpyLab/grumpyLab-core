# podman_quadlet_deploy

**Kind:** README

Deploys and manages Podman quadlet units on Podman VM hosts.

## Responsibilities

- copy quadlet unit files from repository to host
- reload systemd when unit files change
- enable and manage generated service units

## Key Variables

- `podman_quadlet_services`
- `podman_quadlet_source_dir`
- `podman_quadlet_target_dir`
