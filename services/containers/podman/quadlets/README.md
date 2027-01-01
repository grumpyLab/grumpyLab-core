# Podman Quadlets

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2026-12-28

> See [`README.md`](../../../../README.md) for the documentation hub and [`docs/specifications/technical-specification.md`](../../../../docs/specifications/technical-specification.md#podman-workflow) for the Podman workflow.

Store `.container`, `.network`, and related systemd quadlet files here for standalone Podman hosts. No `.volume`: a container's files lie in the [pod layout](../../../../docs/specifications/technical-specification.md#the-pod-layout), and a volume of Podman's own doesn't.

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
