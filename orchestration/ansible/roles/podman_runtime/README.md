# podman_runtime

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-15

Installs and prepares Podman runtime prerequisites on hosts in the `podman_hosts` group.

## Responsibilities

- install Podman runtime packages
- ensure quadlet and environment directories exist
- optionally enable Podman socket
- optionally enable linger for non-root service users

## Key Variables

- `podman_runtime_packages`
- `podman_runtime_enable_socket`
- `podman_runtime_enable_linger`
- `podman_runtime_service_user`
- `podman_runtime_quadlet_dir`
- `podman_runtime_env_dir`
- `podman_runtime_secret_dir`
