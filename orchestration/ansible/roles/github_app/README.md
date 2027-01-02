# `github_app` role

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2027-01-01

Turns a GitHub App's private key into tokens of at most one hour. The roles [`agent_host`](../agent_host/README.md) and [`playbook_runner`](../playbook_runner/README.md) use it; the rules are in the [access specification](../../../../docs/specifications/access-specification.md#github-apps).

| On the host | What |
|---|---|
| `/etc/grumpylab/github-app/config.json` | The App's name and numbers, and what each token is narrowed to. No secret |
| `/etc/grumpylab/github-app-key/key.pem` | The host's own key of the App, for root alone. The operator installs it with `make agent-github-key`; this role never does |
| `/usr/local/libexec/grumpylab/grumpylab-github-token` | Makes a token, tries a key, revokes the token. It refuses the key of an App that can do more than the settings say |
| `/usr/local/libexec/grumpylab/git-credential-grumpylab` | Hands the token to Git, for the one organization only |

| Variable | Default | Meaning |
|---|---|---|
| `github_app_settings` | `{}` | `app`, `app_id`, `installation_id`, `org`, `permissions`, `token_dir`, `group` (who may read the token besides root), and optionally `repositories`: a token then reaches only these. Without it, a token reaches every repository that the App is installed on |
| `github_app_api_url` | GitHub's | Another one only in a test |

The role makes no token. An agent host renews its own every 20 minutes; an automation host makes one only while its converge reads the configuration's repository (`--briefly`), and revokes it afterwards. If the converge is broken off, a timer on the host revokes it after ten minutes.
