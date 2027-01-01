# Secrets

**Kind:** README  
**Audience:** Operators, agents, and contributors  
**Last updated:** 2026-12-28

The local place for key files, `secrets/runtime/`. Git ignores all of this folder except this page, and no secret is ever committed.

- **Rules,** and which secrets there are: [access specification](../docs/specifications/access-specification.md#secrets)
- **How the tools find a secret:** [technical specification](../docs/specifications/technical-specification.md#secrets-manager-integration)
- **Storing and changing one,** for the operator: [Store and change secrets](../docs/runbooks/manage-secrets.md)

## What a run without a person does

A command that needs a secret gets it by itself, or stops and says what is missing. It names keys and settings, never a value. The tests beside each case hold it.

| Case | What happens | Test |
|---|---|---|
| Which workflow gets which secret | Each Make target declares its keys, and gets no others. Another command names them with `--only` | `test_secrets_runtime.py`, `test_secrets_manager_env.py` |
| The same key in several places | The [first source that has a value](../docs/specifications/technical-specification.md#which-source-counts) wins. An empty value or a placeholder is none | `test_secrets_manager_env.py`, `test_agent_secrets.py` |
| No token | It stops, and names the keys and `BWS_ACCESS_TOKEN` | `test_secrets_runtime.py` |
| A key that is missing, empty, or stored twice | It stops, and names the key and what is wrong | `test_secrets_manager_env.py` |
| The token has expired or was revoked, or the network is down | It stops, and names the token and the [way back](../docs/runbooks/get-back-into-the-secrets-manager.md) | `test_secrets_manager_env.py` |
| A new token | It is stored only when it reads every key; until then the old one stays. The next command uses it | `test_env_set.py`, `test_agent_host_secrets.py` |
| An agent host whose token no longer works | It keeps the set that it fetched last, and says why the next one failed | `test_agent_host_secrets.py` |
