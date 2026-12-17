# Podman Quadlets

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-15

> See [`README.md`](../../../../README.md) for the documentation hub and [`docs/technical-specification.md`](../../../../docs/technical-specification.md#podman-workflow) for the Podman workflow.

Store `.container`, `.network`, `.volume`, and related systemd quadlet files here for standalone Podman hosts.

For the local operator/bootstrap toolbox used with macOS + Podman + VS Code Remote Development, see `services/containers/bootstrap/podman-compose/`.

Deployed targets in this repository use `quadlet-first` runtime management through Ansible playbooks:

- `orchestration/ansible/playbooks/deploy-podman-services.yml`
- `orchestration/ansible/playbooks/validate-podman-services.yml`

Reference unit included in this directory:

- `whoami.container`

Example targets:

- reverse proxies
- utility services
- monitoring agents
- backup helpers
