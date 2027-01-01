# podman_bitwarden_secrets

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2026-12-29

The controller looks up a service's secrets in Secrets Manager and writes each one into that service's `secrets/` in the [pod layout](../pod_layout/README.md), on the host that has the service. `bws` and the machine account's token are needed on the controller only; the token never reaches a host. Ansible shows no value.

Set `podman_bitwarden_secrets_enabled: true`, and give the controller's environment `BWS_PROJECT_ID` and a `BWS_ACCESS_TOKEN` that may read. A variable of the environment with the name in `key` wins over the lookup. A key that is missing, empty, or there twice stops the run.

```yaml
podman_bitwarden_secrets_entries:
  - key: EXAMPLE_SERVICE_TOKEN      # its name in Secrets Manager; never BWS_ACCESS_TOKEN
    service: demo                   # an entry of podman_pod_services, with secrets in its parts
    filename: example-service-token # one safe name, once in each service
```

- **Who may read it:** root owns the file. A service with an account of its own reads it through its group (`0640`) and can't change it. A container that runs as root, and a file that Podman itself reads, have `0600`: a name that ends in `.env` is such an environment file. It is never mounted.
- **The folder is the pod layout's.** This role makes none and changes no mode; `make podman-converge` comes first.
- **A changed secret** reaches the host with the next `make podman-deploy`. The service gets it with its next start.
- `make config-check` refuses an entry without its service, and one whose service has no `secrets/`.

Never pass the token or a value as an argument or a variable in Git.

**From before the pod layout** all of them lay together in `/etc/grumpylab/podman`. What becomes of that folder is in the role [`podman_runtime`](../podman_runtime/README.md).
