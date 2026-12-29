# podman_runtime

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-29

Installs and prepares Podman runtime prerequisites on hosts in the `podman_hosts` group.

## Responsibilities

- install Podman runtime packages
- ensure the quadlet directory exists
- optionally enable Podman socket
- optionally enable linger for non-root service users
- clear `/etc/grumpylab/podman`, where all containers' secrets and environment files lay together before the [pod layout](../pod_layout/README.md) (`tasks/old-folder.yml`, at the end of the converge and of the deploy)

**The old folder.** A preview names the same as a run and changes nothing. Only paths are shown, never what is in a file.

- Empty, it is removed.
- A file that an entry of `podman_bitwarden_secrets_entries` has written to its new place is deleted by `make podman-deploy`, once no unit names the old folder any more.
- **A file that no entry knows stays and is named.** Look whose it is. An environment file belongs in its service's `secrets/`; then delete the old one by hand.

## Key Variables

- `podman_runtime_packages`
- `podman_runtime_enable_socket`
- `podman_runtime_enable_linger`
- `podman_runtime_service_user`
- `podman_runtime_quadlet_dir`
- `podman_runtime_old_folder`
