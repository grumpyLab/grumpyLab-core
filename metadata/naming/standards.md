# Naming Standards

**Kind:** specification  
**Audience:** Agents, and people who read the rules  
**Last updated:** 2026-12-23  
**Status:** Accepted  
**Scope:** How directories, repositories, hosts and files are named  
**Normative:** Yes: the RFC 2119 and RFC 8174 keywords, in capitals, state what is required

## Directory names

- Directory names **SHOULD** be spelled out where that makes navigation easier.
- The metadata directory **MUST** be `metadata/`, not a shortened form like `meta/`.
- The directory for VM sizes and images **MUST** be `metadata/virtual-machines/`, not an abbreviation. Until they move there (#321), they are in `virtual-machines/`, which **MUST NOT** take new files ([structure](../../docs/repo-structure.md#top-level-folders)).
- File names **SHOULD** be descriptive and match the system they document.

## Repository names

The platform's repositories are `grumpyLab-core`, `grumpyLab-config-public` and `grumpyLab-config-private`. A shareable component's repository **MUST** be named `grumpyLab-<kind>-<name>`; a name without a kind is part of the platform.

| Kind | For | Example |
|---|---|---|
| `ansible` | Ansible collections | `grumpyLab-ansible-cert_get_put` |
| `container` | Container images | `grumpyLab-container-apt-cacher-ng` |
| `terraform` | Terraform modules | — |
| `tool` | Standalone programs | — |

- `<name>` **MUST** be exactly what people install, so `cert_get_put` keeps its underscores and an image is named as it is pulled.
- `<kind>` **MUST** say what people install, not everything the component uses inside. A collection that runs other projects' images and publishes none is `ansible`; an image of its own gets its own `container` repository. If one product ships both, it **MUST** be named after the part people start with.
- Exception: a module in Terraform's public registry, which requires a name that starts with `terraform-`.
- Exception: `.github-private`, whose name GitHub fixes. It holds only the start page for the organization's members, **MUST** stay private, and **MUST NOT** get code or tickets.

## DNS safety rule

Existing DNS host names, records, aliases and FQDNs **MUST NOT** be renamed during repository cleanups.

Examples that **MUST** remain unchanged include, with the [example lab](../../docs/example-lab.yaml)'s names:

- the hypervisor nodes (`node01`, `node02`, `node03`)
- the storage appliance (`nas01`)
- the firewall pair's nodes (`fw01a`, `fw01b`)
- the public and the private domain (`example.net`, `lab.example.net`)
