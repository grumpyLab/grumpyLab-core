# Attributions

**Kind:** README  
**Audience:** Anyone who uses or copies this repository  
**Last updated:** 2026-12-25  
**Status:** In use; new entries follow the rule below  
**Scope:** Whose code the repository contains, who and what inspired it, and the tools it installs

grumpyLab is licensed under the Apache License 2.0 ([`LICENSE`](../LICENSE), [`NOTICE`](../NOTICE)). This page credits the people whose code it contains and who inspired it, lists the public keys it carries, and names the tools it installs. It isn't a complete list of everything that comes from elsewhere. If someone is missing, please report it, so that they can be credited.

Entries are sorted by last name, or by handle or organization where there is none; upper and lower case don't matter.

## Included or adapted

| Who | What | Where | Source | License, as stated |
|---|---|---|---|---|
| Vitaly Potyarkin | Makefile.venv, version 2023.04.17: Make rules that manage a Python virtual environment | [`Makefile.venv`](../Makefile.venv), included by the `Makefile` | [sio/Makefile.venv](https://github.com/sio/Makefile.venv), copyright 2019-2023 | Apache License 2.0, in the file's header. Changed here on 2026-12-07: the `shell` target starts `bash` instead of `$(SHELL)`. |

## Inspiration

Work and people that gave ideas, a starting point, or motivation. No code from the gist below is in this repository today.

| Who | What | Source or profile |
|---|---|---|
| chriswayg | `create-cloud-template.sh`, which downloads a cloud image and turns it into a Proxmox VM template: the starting point of the first template scripts, since replaced by `scripts/pve-template` | [gist](https://gist.github.com/chriswayg/43fbea910e024cbe608d7dcb12cb8466), no license stated |
| Adrian Terranova ([peril99](https://github.com/peril99)) | A friend who pushed the operator to lean into AI, which led to the restart of this project | [github.com/peril99](https://github.com/peril99) |

## Public keys included

Signing keys that the repository carries to verify downloads. They are public, are used unchanged, and state no license.

| Whose | Where | Source |
|---|---|---|
| Canonical: UEC Image Automatic Signing Key, for Ubuntu cloud images | [`metadata/virtual-machines/images/keys/ubuntu-cloud-image.asc`](../metadata/virtual-machines/images/keys/ubuntu-cloud-image.asc) | The signer of `SHA256SUMS.gpg` on cloud-images.ubuntu.com; the same key from keyserver.ubuntu.com and keys.openpgp.org ([how it was checked](../metadata/virtual-machines/images/keys/README.md)) |
| Rocky Enterprise Software Foundation: Release key 2022, for Rocky Linux 9 | [`metadata/virtual-machines/images/keys/rocky-9-release.asc`](../metadata/virtual-machines/images/keys/rocky-9-release.asc) | dl.rockylinux.org/pub/rocky/RPM-GPG-KEY-Rocky-9; the fingerprint also on rockylinux.org/resources/gpg-key-info and keyserver.ubuntu.com ([how it was checked](../metadata/virtual-machines/images/keys/README.md)) |
| The vendor of the agent hosts' CLI: its release signing key | [`orchestration/ansible/roles/agent_host/files/claude-code-release.asc`](../orchestration/ansible/roles/agent_host/files/claude-code-release.asc) | Byte for byte the key the vendor publishes at downloads.claude.ai/keys/claude-code.asc (SHA-256 `bd70a5e4a268002704024ceba7f8446024114e94f3f0bdd11c23a9e592be81c6`); its fingerprint `31DD DE24 DDFA B679 F42D 7BD2 BAA9 29FF 1A7E CACE` is the one in the vendor's installation guide. Both checked on 2026-12-14. |

## Installed, not included

The repository installs or runs these by name and version. None of their code is copied here, and each has its own license.

- **Toolbox image:** the Argo CD CLI; the Bitwarden Secrets Manager CLI (`bws`); Debian packages; the GitHub CLI (`gh`); gitleaks; kustomize; the `python:3.13-slim` base image; Terraform.
- **Python packages:** Ansible, ansible-lint, the Bitwarden SDK, dnspython, Jinja2, jmespath, natsort, netaddr, octoDNS and its Cloudflare provider, podman-compose, pre-commit, PyYAML, yamllint.
- **Lab watcher:** the container image of [Gatus](https://github.com/TwiN/gatus), unchanged; the project states the Apache License 2.0. nginx in front of it comes from the host's distribution.
- **Terraform provider:** `bpg/proxmox`.
- **CI:** the GitHub Actions `actions/checkout`, `actions/setup-python`, `actions/upload-artifact`, `github/codeql-action/upload-sarif`, and `hashicorp/setup-terraform`.
- **On hosts:** BIND 9, Claude Code on the agent hosts, OpenLDAP, Podman, and Proxmox VE.
- **Mail:** the mail hub runs the container image of [devture/exim-relay](https://github.com/devture/exim-relay) unchanged. The project states the Apache License 2.0 and calls itself a fork of industrieco/docker-exim-relay, which can't be found on GitHub any more. Exim itself, inside the image, has its own license, the GNU General Public License. On every host that sends mail, exim4 or postfix from its distribution hands it to the hub.
