# podman_bitwarden_secrets

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-15

The controller retrieves Secrets Manager project secrets and delivers only the
requested values to root-owned, mode `0600` files on managed hosts. `bws` and the
machine-account token are needed only on the controller. Ansible suppresses
secret-bearing task output; protect controller memory and Ansible transport.

Set `podman_bitwarden_secrets_enabled: true` and provide `BWS_PROJECT_ID` and a
read-authorized `BWS_ACCESS_TOKEN` to the controller environment. A nonempty
controller environment variable named by `key` takes precedence. Missing,
empty, or duplicate project keys cause deployment to fail.

```yaml
podman_bitwarden_secrets_entries:
  - key: EXAMPLE_SERVICE_TOKEN
    filename: example-service-token
```

`filename` is a single safe path component under
`podman_bitwarden_secrets_dir`, which defaults to `/etc/grumpylab/podman/secrets`.
Filenames must be unique within the entry list.
`BWS_ACCESS_TOKEN` cannot be used as an entry key. Do not pass the token or
secret values as Ansible arguments or variables in Git.
