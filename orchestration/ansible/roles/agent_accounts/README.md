# `agent_accounts` role

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-27

> See [`README.md`](../../../../README.md) for the documentation hub and [`docs/specifications/access-specification.md`](../../../../docs/specifications/access-specification.md#access) for agent access tiers.

Puts `agent-ro` and `agent-rw` on a host. A group can be left without one of them: the agent VMs get only `agent-ro` (`agent_access_withheld` in the private file). It applies [`agent_access`](../agent_access/README.md) to each account in the shared `metadata/config/shared/defaults/agent-access.yaml`, with the public keys and the jump host from the private `metadata/config/private/agent-access.yaml`. A playbook passes the paths of both files, `agent_accounts_shared_file` and `agent_accounts_private_file`, each from the lookup `grumpylab_path`; the role reads them.

**The role is part of the [base](../../../../docs/specifications/technical-specification.md#base-configuration),** right after `cloud_init_base`, so that agents can look at a host whose converge failed later. [`tests/test_agent_accounts.py`](../../../../tests/test_agent_accounts.py) fails when a described host does not get it.

| Variable | Default | Purpose |
|---|---|---|
| `agent_accounts_public_keys` | From the repository | Per account, a list of `key` and `expires` |
| `agent_accounts_key_sources` | From the repository | Addresses the keys are accepted from: the jump hosts |
| `agent_accounts_is_jump_host` | From the repository | On a jump host each account's key is accepted from its own list instead, `agent_access_jump_host_sources` in the private file |
| `agent_accounts_sudo_hours` | `""` | `agent-rw` sudo. Empty leaves a running grant alone; a number grants that many hours; `0` removes it |

`tasks_from: validate` checks, without changing anything, that the host's accounts match the repository, that it has no withheld one, and that `agent-ro` has no sudo.

To change only the accounts on hosts that are already running, use `make agent-access-converge`. [`test-agent-accounts.yml`](../../playbooks/test-agent-accounts.yml) rehearses the role on a sandbox guest.
