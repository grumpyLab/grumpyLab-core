# Naming Standards

**Kind:** specification (in review)  
**Audience:** Agents, and people who read the rules  
**Last updated:** 2026-12-15  
**Status:** Accepted  
**Scope:** How directories, repositories, hosts and files are named  
**Normative:** Yes: the RFC 2119 and RFC 8174 keywords, in capitals, state what is required

## Directory names

- Prefer fully spelled-out directory names where readability improves navigation.
- Use `metadata/` instead of shortened forms like `meta/`.
- Use `virtual-machines/` instead of abbreviated directory names when practical.
- Keep filenames descriptive and aligned to the system they document.

## Repository names

The platform's repositories are `grumpyLab-core`, `grumpyLab-config-public` and `grumpyLab-config-private`. A shareable component gets a repository of its own named `grumpyLab-<kind>-<name>`; a name without a kind is part of the platform.

| Kind | For | Example |
|---|---|---|
| `ansible` | Ansible collections | `grumpyLab-ansible-cert_get_put` |
| `container` | Container images | `grumpyLab-container-apt-cacher-ng` |
| `terraform` | Terraform modules | — |
| `tool` | Standalone programs | — |

- `<name>` is exactly what people install, so `cert_get_put` keeps its underscores and an image is named as it is pulled.
- `<kind>` says what people install, not everything the component uses inside. A collection that runs other projects' images and publishes none is `ansible`; an image of its own gets its own `container` repository. If one product ships both, it is named after the part people start with.
- Exception: a module in Terraform's public registry, which requires a name that starts with `terraform-`.
- Exception: `.github-private`, whose name GitHub fixes. It holds only the start page for the organization's members, stays private, and gets no code or tickets.

## DNS safety rule

Do **not** rename existing DNS hostnames, records, aliases, or FQDNs during repository cleanups.

Examples that must remain unchanged include, with the [example lab](../../docs/example-lab.yaml)'s names:

- the hypervisor nodes (`node01`, `node02`, `node03`)
- the storage appliance (`nas01`)
- the firewall pair's nodes (`fw01a`, `fw01b`)
- the public and the private domain (`example.net`, `lab.example.net`)
