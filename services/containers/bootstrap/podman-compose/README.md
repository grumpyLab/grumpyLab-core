# Bootstrap operator toolbox

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-23

The container that every repository command runs in, on macOS or Linux with Podman. It is for the command line and for bootstrap, not for hosting the platform.

| Here | What |
|---|---|
| [`Containerfile`](Containerfile), [`requirements.txt`](requirements.txt) | The image: tools and Python packages, pinned |
| [`compose.yaml`](compose.yaml) | The container: mounts, limits, name |
| [`no-agent-secrets/`](no-agent-secrets/README.md) | An empty stand-in for an agent host's fetched secrets |

- **Set it up, recreate it, fix it:** the runbook [Set up the toolbox](../../../../docs/runbooks/set-up-the-toolbox.md).
- **Where things are in it, and how `scripts/toolbox` works:** [toolbox structure](../../../../docs/toolbox-structure.md).
- **The rules for bootstrap:** [technical specification](../../../../docs/technical-specification.md#operator-toolbox-prerequisites).

## Included tooling

Versions are pinned in the [`Containerfile`](Containerfile) and [`requirements.txt`](requirements.txt):

- Python 3.13 base image
- `terraform` 1.17.2 (checksum verified)
- `ansible` 15.0.0 community package (`ansible-core` 2.22 plus bundled collections such as `community.general`), installed only from pip
- `ansible-lint`, `yamllint`
- `argocd` CLI v3.6.2
- `gitleaks` 8.30.1 (checksum verified)
- `dig`, `host` and `nslookup` (Debian's `bind9-dnsutils`), for reading DNS: `scripts/toolbox dig +short <name> @<server>`
- `bws` (Bitwarden Secrets Manager CLI, pinned to 1.0.0, checksum verified) and the Bitwarden Python SDK
- Python-based repo/script dependencies, including OctoDNS
- `certbot` 5.12.1 with its Cloudflare DNS plugin, for issuing certificates from the toolbox at bootstrap and as the failsafe ([certificates](../../../../docs/technical-specification.md#certificates)). The build fails if the plugin is missing

The Rundeck CLI (`rd`) is not included; the PyPI package named `rd` is an unrelated tool. Add the Rundeck CLI when Rundeck workflows become active.

## Quick start (Make targets)

```bash
make bootstrap-quickstart         # checks the machine, creates .env, builds and starts the toolbox
scripts/toolbox make check        # a command in the toolbox
scripts/toolbox                   # an interactive shell
```
