# `agent_host` role

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-15

> See [`docs/runbooks/converge-agent-host.md`](../../../../docs/runbooks/converge-agent-host.md) for the operator flow and the installation's backlog for what is left out.

Turn a Debian 13 VM into a host for Claude Code sessions that run around the clock. It installs no credential and signs in to nothing; the GitHub App key that `credentials` uses is the operator's to install.

| Tasks | What |
|---|---|
| `checks` | Refuse a host with LDAP or NFS client packages, LDAP in `nsswitch.conf`, or an NFS mount: sessions must keep working while both are down. Read-only; validation runs it too. |
| `account` | The account (UID 70006), with no password, no supplementary group and no sudo. The run fails if sudo grants it anything. Subordinate IDs for rootless Podman, and linger, so that its processes survive a logout and start at boot. |
| `swap` | `/swapfile`, sized by the VM's [size class](../../../../virtual-machines/size-classes.yaml). |
| `ssh` | Keys only, no root login, `AllowUsers`, no agent forwarding. The account's `authorized_keys` is root-owned, outside its home. |
| `guardrails` | Root-owned `/usr/local/lib/grumpylab/agent-guard`, `/usr/local/lib/grumpylab/session-title` and `/etc/claude-code/managed-settings.json`. |
| `claude` | Claude Code, if absent: the signed release manifest is checked against the pinned key in `files/`, and the binary against the manifest. |
| `credentials` | Imported last, only when `agent_host_github_org` is set. GitHub access: a root service (`files/grumpylab-github-token`) turns the root-only key of the host's own App into tokens of at most one hour, narrowed in permissions but not in repositories, which the account can read; Git's helper (`files/git-credential-grumpylab`) serves the one organization and otherwise stops Git; `/usr/local/bin/gh` (`files/gh-grumpylab`) passes the token per call and refuses `gh auth token` and the like; `/etc/gitconfig` sets the host's Git identity with `user.useConfigOnly`. `credentials-check` validates it and compares all agent hosts. |
| `secrets` | Imported after `credentials`, only when `agent_host_secrets_project_id` is set (the playbook takes it from `BWS_PROJECT_ID_AGENTS`). The one replaceable step: a root service (`files/grumpylab-agent-secrets`), at boot and once a day, runs a source command (`files/grumpylab-agent-secrets-bws`: `bws`, pinned to the toolbox's release) with the root-only token and a throwaway `HOME`, checks that every agents key is there once and not empty, and replaces `/run/grumpylab-agent/secrets` as a whole: an `env` file, one file per key, and each `*_SSH_PRIVATE_KEY_B64` as `NAME.key` and `NAME.pub`, root-owned and readable by the account. On a failure the old set stays and `secrets-status.json` says why. The tools read the set themselves ([`scripts/agent_secrets.py`](../../../../scripts/agent_secrets.py), [order](../../../../secrets/README.md#runtime-retrieval)): a tmpfiles entry creates its folder at every boot, before the toolbox starts, and `/etc/profile.d/grumpylab-agent-secrets.sh` sets `GRUMPYLAB_AGENT_SECRETS` and `GRUMPYLAB_AGENT_SECRETS_ROOT` for login shells, which the toolbox's compose file mounts read-only; a toolbox created before that warns on every call until `make bootstrap-recreate`. The token is the operator's to install (`make agent-secrets-token AGENT_VM=NAME`, `playbooks/install-agent-secrets-token.yml`). |

Values for the real hosts are in `metadata/config/private/agent-hosts.yaml`; every variable is explained in [`defaults/main.yml`](defaults/main.yml).

## Choices worth knowing

- **The guardrails' content is the operator's.** This role only installs the files. On a real host the playbook takes them, and `session-title`, only if they are identical to `origin/main`.
- **The guardrails bind Claude Code, not the account.** A process of the account can run any command without Claude Code, or another copy of it. What limits the account is that it has no sudo and that no Tier 3 credential is on the host.
- **Sessions name themselves** `<host> · <agent>`, the agent's name from `/etc/gitconfig`, so that a list of sessions shows the machine and the agent. [`scripts/session-title`](../../../../scripts/session-title) is a hook in the managed settings, because those allow no other hooks. It is no guardrail: it refuses nothing, and when it fails the session goes on without a title. How it names sessions: [specification](../../../../docs/technical-specification.md#agent-hosts).
- **Claude Code updates itself** inside the account's home, so the role never replaces an installed version. The native installation keeps the version a running session uses; Anthropic's apt repository does not update by itself.
- **TCP and socket forwarding stay on.** The desktop app's SSH connection reaches its helper through a forwarded socket.
- **No `useradd` subordinate IDs.** `useradd` gives none to a UID above `UID_MAX` (60000), so the role writes them, from 1000000.
- **The toolbox and Remote Control start again after a reboot** when `agent_host_autostart_toolbox` and `agent_host_autostart_remote_control` are on: user services of the account (`grumpylab-toolbox.service`, `grumpylab-remote-control.service`), enabled but not started by a converge, so one already running in tmux isn't doubled. Remote Control's first use still asks for a confirmation in a terminal; until then the service fails and is tried again every minute. Start them now with `systemctl --user start <unit>`.
- **A stale guardrail is reported:** `tasks/guardrail-check.yml` installs `grumpylab-guardrail-check.timer`, which compares the installed guard, session hook and managed settings with `main` of `agent_host_guardrail_repository`, after boot and every `agent_host_guardrail_check_every` (6h). It runs as the account through its `gh` and changes nothing. A difference fails the service with a warning in the journal (`journalctl -u grumpylab-guardrail-check`), and `systemctl --failed` lists it until a run passes. Without a repository it isn't installed.
- **Credentials have a place of their own:** `tasks/credentials.yml` and `tasks/secrets.yml`, imported last. The role never installs a key or a token. A local Vault later replaces `secrets.yml` and its source alone; whatever reads `/run/grumpylab-agent/secrets` stays as it is.
- **One App per host.** Pull requests and tickets show the name of the host's own App (`agent_host_github_apps`) with `[bot]`, and commits carry the host's Git identity (`agent_host_git_identities`): the agent's name and its App's noreply address, `<bot id>+<app>[bot]@users.noreply.github.com`, so that GitHub links the commits to the App. Neither may show an AI or a host name. The role refuses two hosts with the same App, the key playbook refuses a key of another App, and suspending one App's installation cuts off one host.
