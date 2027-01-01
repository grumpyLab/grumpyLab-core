# Bootstrap operator toolbox

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2026-12-25

The container that every repository command runs in, on macOS, Windows (in WSL 2), and Linux or another Unix, with Podman ([what each needs, and what was tried](../../../../docs/specifications/technical-specification.md#operator-toolbox-prerequisites)). It is for the command line and for bootstrap, not for hosting the platform.

| Here | What |
|---|---|
| [`Containerfile`](Containerfile), [`requirements.txt`](requirements.txt) | The image: tools and Python packages, pinned |
| [`ansible-requirements.txt`](ansible-requirements.txt) | Ansible and what it needs, in exact versions; the [automation hosts' image](../../playbook-runner/Containerfile) installs the same list |
| [`compose.yaml`](compose.yaml) | The container: mounts, limits, name |
| [`no-agent-secrets/`](no-agent-secrets/README.md) | An empty stand-in for an agent host's fetched secrets |

- **Set it up, recreate it, fix it:** the runbook [Set up the toolbox](../../../../docs/runbooks/set-up-the-toolbox.md).
- **Where things are in it, and how `scripts/toolbox` works:** [toolbox structure](../../../../docs/specifications/toolbox-structure-specification.md).
- **The rules for bootstrap:** [technical specification](../../../../docs/specifications/technical-specification.md#operator-toolbox-prerequisites).

## Included tooling

Versions are pinned in the [`Containerfile`](Containerfile) and [`requirements.txt`](requirements.txt):

- Python 3.13 base image
- `terraform` 1.17.2 (checksum verified)
- `ansible` 15.0.0 community package (`ansible-core` 2.22 plus bundled collections such as `community.general`), installed only from pip
- `ansible-lint`, `yamllint`
- `argocd` CLI v3.6.2
- `kustomize` 5.8.3 (checksum verified), the version Argo CD v3.6.2 builds with, so a manifest that builds here builds there
- `gitleaks` 8.30.1 (checksum verified)
- `gh` 2.108.0 (checksum verified), the agent hosts' version. The image holds no GitHub token
- `ldapsearch`, `ldapmodify`, and the other LDAP clients (Debian's `ldap-utils`), for looking at the directory by hand; `make ldap-ids-plan` and `ldap-ids-apply` use the jump host's
- `dig`, `host`, and `nslookup` (Debian's `bind9-dnsutils`), for reading DNS: `scripts/toolbox dig +short <name> @<server>`
- `bws` (Bitwarden Secrets Manager CLI, pinned to 1.0.0, checksum verified) and the Bitwarden Python SDK
- Python-based repo/script dependencies, including OctoDNS
- `certbot` 5.12.1 with its Cloudflare DNS plugin, for issuing certificates from the toolbox at bootstrap and as the failsafe ([certificates](../../../../docs/specifications/technical-specification.md#certificates)). The build fails if the plugin is missing

The Rundeck CLI (`rd`) is not included; the PyPI package named `rd` is an unrelated tool. Add the Rundeck CLI when Rundeck workflows become active.

`kubectl` is not included either: it has to fit the cluster's version, and no cluster is described yet ([core#309](https://github.com/grumpyLab/grumpyLab-core/issues/309)).

## Quick start (Make targets)

```bash
make bootstrap-quickstart         # checks the machine, creates .env, builds and starts the toolbox
scripts/toolbox make check        # a command in the toolbox
scripts/toolbox                   # an interactive shell
```
