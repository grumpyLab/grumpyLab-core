# No agent secrets

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2026-12-15

`compose.yaml` mounts this empty folder where an agent host mounts the folder of its fetched secrets (`GRUMPYLAB_AGENT_SECRETS_ROOT`, set by the `agent_host` role). It holds no set, so in a toolbox anywhere else the tools behave as before ([`scripts/agent_secrets.py`](../../../../../scripts/agent_secrets.py)).
