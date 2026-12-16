# Converge the Agent Hosts

**Kind:** runbook (in review)  
**Status:** Active runbook  
**Intended path:** `docs/runbooks/converge-agent-host.md`  
**Last updated:** 2026-12-14  
**Audience:** Operators, agents  
**Scope:** Converging and validating the VMs that Claude Code sessions run on (in the [example lab](../example-lab.yaml), `workbench01` and `workbench02`), signing them in, and using them

The [`agent_host`](../../orchestration/ansible/roles/agent_host/README.md) role configures them from the configuration's `metadata/config/private/agent-hosts.yaml`. Tiers are in [`technical-specification.md`](../technical-specification.md#access-tiers).

## How it fits together

- **Sessions run as `agent`**, which has no sudo. Nothing on the host can change production: Tier 3 commands run from the operator's workstation.
- **Claude Code's settings and guard are locked.** Root owns `/etc/claude-code/managed-settings.json`, `/usr/local/lib/grumpylab/agent-guard` and the hook that names sessions, `/usr/local/lib/grumpylab/session-title`. All three come from `main`, so a change reaches the hosts only with the next converge.
- **Only public keys in `agent-hosts.yaml` can log in as `agent`.** A session cannot add one. The other SSH logins are Ansible's, and `agent-ro`, which never has sudo and is accepted only from the jump hosts. If SSH fails, the VM is [reached from its node](vm-without-ssh.md), or rebuilt.

## 1. Before the first converge

1. The VM exists and its SSH host key is pinned ([`vm-template-workflow.md`](../vm-template-workflow.md)). It needs no converge of its own first: this one starts with the [base](../technical-specification.md#base-configuration).
2. The operator set `agent_host_authorized_keys` and committed the managed settings file. `make config-validate` lists what is pending, and the converge refuses to run without them.
3. The checkout is an up-to-date `main`: guardrail files that differ from `origin/main` are refused, and so is an `origin/main` that is not GitHub's.

## 2. Converge (Tier 3)

From the operator's workstation, `workbench01` first. `AGENT_HOST_MAIN` tells the playbook which commit GitHub has on `main`, because the toolbox has no GitHub credential to ask with:

```bash
scripts/toolbox make agent-host-converge AGENT_HOST_LIMIT=workbench01 AGENT_HOST_MAIN="$(git ls-remote origin refs/heads/main | cut -f1)" ANSIBLE_CHECK=1
```

```bash
scripts/toolbox make agent-host-converge AGENT_HOST_LIMIT=workbench01 AGENT_HOST_MAIN="$(git ls-remote origin refs/heads/main | cut -f1)"
```

Run the second command again: it must report `changed=0`.

Without `AGENT_HOST_LIMIT` the hosts are converged one after the other, and a failure stops the run before the second. Both targets refuse a host whose SSH key is not the one in the configuration's `metadata/config/private/ssh/known_hosts`. Check mode skips the Claude Code installation. Running sessions are not interrupted.

## 3. Validate

```bash
scripts/toolbox make ansible-validate-agent-host AGENT_HOST_LIMIT=workbench01 AGENT_HOST_MAIN="$(git ls-remote origin refs/heads/main | cut -f1)"
```

Without `AGENT_HOST_LIMIT` it checks both hosts, and fails while one of them is not built. With GitHub access configured it also compares the hosts' access. Limited to one host, it checks that host alone and says it did not compare; run it once without the limit after converging the second. It changes nothing. It checks the account and that it has no sudo, `agent-ro`, that `agent-rw` is absent, the SSH settings, the swap, that LDAP and NFS are absent, rootless Podman, and that `agent` cannot change the guardrail files or their directories. It also asks the installed guard about a Tier 3 command, which must be refused, and the session title hook for a title, which must start with the host's name. It cannot show that Claude Code calls the guard; [section 5](#5-test-the-guard-in-claude-code) does.

Then check that agents can log in. It needs no admin login, and must print `PASS` with the system logs readable:

```bash
scripts/agent-login-check workbench01.lab.example.net
```

## 4. First use

**Sign in (operator).** The sign-in is the operator's own account:

```bash
ssh -t agent@workbench01.lab.example.net '~/.local/bin/claude auth login'
```

`claude auth status --text` shows when it ends. Check it before unattended work: sessions stall once it lapses.

**Copy the repository over.** On the host, `~/src/grumpyLab` is the folder for all repositories of the organization, each under its GitHub name. The host has no GitHub access yet, so the repository travels from the operator's workstation as a bundle. `<configuration>` is the name of your configuration's repository.

**Only on a new host.** Where `~/src/grumpyLab` is still the checkout itself, the second command would put a repository inside it, so that folder moves first.

```bash
git fetch origin && git bundle create - origin/main | ssh agent@workbench01.lab.example.net 'cat > <configuration>.bundle'
```

```bash
ssh agent@workbench01.lab.example.net 'git init -q -b main src/grumpyLab/<configuration> && cd src/grumpyLab/<configuration> && git fetch ~/<configuration>.bundle origin/main:refs/remotes/origin/main && git reset --hard origin/main'
```

Branches come back the same way until the host has GitHub access.

**Build the toolbox,** on the host, in the checkout. The `.env` this makes holds only placeholders:

```bash
make bootstrap-quickstart
scripts/toolbox make check
```

The first command takes several minutes, and reports success even when the image build failed: read its output. If a download timed out, run it again.

After a reboot the toolbox container is stopped; `make bootstrap-compose-up` starts it. Its message that the container name is already in use is harmless.

## 5. Test the guard in Claude Code

On each way of working in [section 6](#6-ways-to-work), ask a session to run `scripts/toolbox make tf-apply-private`. It **MUST** be refused by the managed hook. There is no Tier 3 credential on the host, so nothing could be applied. A way of working where the hook does not fire is limited to Tier 0. Repeat this after a guardrail change.

## 6. Ways to work

| For | How |
|---|---|
| Unattended work | `claude remote-control` in tmux, driven from claude.ai or the mobile app. The first use asks for confirmation in a terminal. Transcripts are stored by Anthropic while it is connected. |
| Hands-on work | The desktop app's SSH connection to `agent@workbench01.lab.example.net`. Its sign-in can end while the workstation sleeps. |
| Fallback | `claude` in tmux |

```bash
ssh -t agent@workbench01.lab.example.net tmux new -A -s main
```

A tmux session outlives the SSH connection, but not a reboot. Do not forward the SSH agent; the host refuses it.

### Session names

A session names itself `<host> · <current work>`, for example `workbench01 · Draft the tickets`: first `workbench01 · Ready`, then the first words of the first prompt that says something. A message from another session counts as a prompt. The title does not change after that, also not after `/clear`.

- **Name it yourself** when the first prompt says little or the work changes: `/rename workbench01 · Ticket drafts`, or at the start:

  ```bash
  claude --remote-control "$(hostname -s) · Ticket drafts"
  ```

- A name that you give is kept. Without the host in front, the hook adds it at the next prompt or start.
- The hook leaves out what looks like a secret, but it can only guess. Put none into a prompt: the title goes where the transcript goes.

**Check after the first converge with this hook, and after a Claude Code update that changes titles.** Only a signed-in session can show these:

1. A session without a name, started with Remote Control, shows `<host> · Ready` and then the new title on claude.ai/code, not only in the terminal.
2. A session started with `claude --remote-control "<host> · <work>"` keeps that name, also after the first prompt.
3. The same without the host in the name: claude.ai/code shows the host in front, or at least the name as given.
4. A session that `claude remote-control` (server mode) opens, and one opened by the desktop app over SSH, get a title too.
5. A first prompt sent by another session gives that message's words, not its wrapper.
6. After `/rename` and after a rename on claude.ai/code, the next prompt leaves the name alone, apart from the host in front.

If one fails, start sessions with an explicit name until the hook is fixed.

## 7. Change the guardrails

`scripts/agent-guard` and the managed settings are the operator's to edit. After the merge, converge both hosts and repeat [section 5](#5-test-the-guard-in-claude-code). Until the converge, the hosts run the old guard. New settings apply to sessions started afterwards.

## Sandbox

```bash
scripts/toolbox make sandbox-create SANDBOX_ARGS='agenthost --cores 4 --memory 6144 --disk 40'
scripts/toolbox make sandbox-ssh-config
scripts/toolbox make sandbox-converge SANDBOX_ARGS='sbx-agenthost converge-agent-host.yml -e agent_host_size_class=large'
scripts/toolbox make sandbox-converge SANDBOX_ARGS='sbx-agenthost validate-agent-host.yml -e agent_host_size_class=large'
scripts/toolbox make sandbox-destroy SANDBOX_ARGS='<VMID>'
```

Add `--check` to the first converge for a preview; it works on a fresh guest too.

The guest's own login is called `agent` and has sudo, so the account is `agent-sbx` there. It accepts the key that the guest accepts. The guard is this checkout's, and the managed settings are a [stand-in](../../orchestration/ansible/playbooks/files/agent-host-sandbox-settings.json); `-e agent_host_sandbox_settings=<path in the repository>` tries another file. Never sign in to Claude on a guest.
