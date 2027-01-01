# grumpyLab

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2026-12-15

[![License: Apache 2.0](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](./LICENSE)

grumpyLab runs a home lab as code. Terraform creates the virtual machines on Proxmox VE, Ansible configures the hosts, and a container toolbox holds every tool that both need. Most of the writing and testing is done by AI agents, under written specifications, a command guard, and a disposable test environment. One person decides and merges.

## Getting started

```bash
curl -fsSL https://raw.githubusercontent.com/grumpyLab/grumpyLab-core/main/scripts/get-started | sh
```

It makes a `grumpyLab/` folder with the core and the example configuration side by side. [docs/getting-started.md](./docs/getting-started.md) explains each repository and the folder, shows how to read the script before running it or clone by hand, and gives the first checks.

## What this repository holds

`grumpyLab-core` is the part another lab could use:

- Terraform modules, and the scripts that plan with narrow credentials;
- Ansible roles and playbooks: one base for every Linux host, with platform and service layers on top;
- the toolbox, and `make check`, which runs the tests, Terraform validation, Ansible syntax and lint, YAML lint, and the secret scan, the same in CI as on a laptop;
- the specifications the work follows, and the rules and guard that keep agents inside them.

The facts of one particular lab are not part of it: its host names, addresses, accounts, and Terraform roots stay in that lab's own private configuration, which the core reads through one setting. An example configuration with invented data is a separate repository, [`grumpyLab-config-public`](https://github.com/grumpyLab/grumpyLab-config-public).

## Status

**The code is here.** It was published after a review, so that nothing describing the lab it was built for is published with it.

To begin, follow [getting started](./docs/getting-started.md), then read [the bootstrap order](./docs/specifications/bootstrap-order-specification.md). The core reads a configuration from the folder that the setting `GRUMPYLAB_CONFIG_DIR` names ([configuration tree](./docs/specifications/data-specification.md#configuration-tree)); [`grumpyLab-config-public`](https://github.com/grumpyLab/grumpyLab-config-public) is one to try it with.

Why the project exists is told in [docs/why.md](./docs/why.md), and how it got here in [docs/journey.md](./docs/journey.md). [docs/attributions.md](./docs/attributions.md) credits the work it includes or builds on.

## Tickets and questions

Use this repository's [issues](https://github.com/grumpyLab/grumpyLab-core/issues) for questions, ideas, and comments on the plan. [CONTRIBUTING.md](./CONTRIBUTING.md) says what helps most today.

Security problems never go into an issue: see [SECURITY.md](./SECURITY.md).

## Licence

Apache License 2.0: [LICENSE](./LICENSE) and [NOTICE](./NOTICE).
