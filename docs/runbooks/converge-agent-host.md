# Converge the Agent Hosts

**Kind:** runbook  
**Audience:** Operator  
**Last updated:** 2026-12-28  
**Status:** Active runbook  
**Scope:** Converging and validating the VMs that Claude Code sessions run on (in the [example lab](../example-lab.yaml), `workbench01` and `workbench02`), signing them in, and using them

How the hosts work, what the converge refuses and what the validation checks: [technical specification, agent hosts](../specifications/technical-specification.md#agent-hosts). Tiers are in the [access specification](../specifications/access-specification.md#access-tiers).

## 1. Before the first converge

1. The VM exists and its SSH host key is pinned ([`vm-template-workflow.md`](vm-template-workflow.md)). After a rebuild the VM has a new key: `scripts/toolbox make host-key-repin REPIN_HOST=<fqdn>` reads it through the guest agent and opens a held PR that pins it; compare its fingerprint with the VM's console, then merge it. On an agent host the guard may ask the operator first: the step is the operator's. It needs no converge of its own first: this one starts with the [base](../specifications/technical-specification.md#base-configuration).
2. Set `agent_host_authorized_keys` and commit the managed settings file. `make config-validate` lists what is pending.
3. The checkout is an up-to-date `main`.

## 2. Converge (Tier 3)

From your workstation, in the core's checkout, `workbench01` first. First read both commits on main:

```bash
scripts/toolbox make -s github-fetch
```

It prints two lines, `CORE_MAIN=…` and `CONFIG_MAIN=…`. Paste both into the shell; the next commands use them.

```bash
scripts/toolbox make agent-host-converge AGENT_HOST_LIMIT=workbench01 AGENT_HOST_MAIN="$CORE_MAIN" AGENT_HOST_CONFIG_MAIN="$CONFIG_MAIN" ANSIBLE_CHECK=1
```

```bash
scripts/toolbox make agent-host-converge AGENT_HOST_LIMIT=workbench01 AGENT_HOST_MAIN="$CORE_MAIN" AGENT_HOST_CONFIG_MAIN="$CONFIG_MAIN"
```

The guard and the hooks are compared with the core's main, the managed settings with the configuration's. Without the two values the converge asks GitHub from inside the toolbox, which works only for a public repository. A credential helper that an editor's Dev Container session left in the toolbox, whose `/tmp/vscode-remote-containers-*.js` is gone, is left out of that request.

Run the second command again: it must report `changed=0`. Then the same for `workbench02`. A converge reloads the account's systemd when it changed a unit, but never restarts Remote Control. So when it changed the service's unit (for example its permission mode), restart Remote Control once on each host, as the account, when no session is working:

```bash
systemctl --user daemon-reload
systemctl --user restart grumpylab-remote-control.service
```

Then start a fresh session on each host from claude.ai or the app, and check that it shows Auto. A resumed session may keep its old mode, so judge by a new one ([technical specification](../specifications/technical-specification.md#agent-hosts)). Check mode skips the Claude Code installation, so its preview of a new host shows less than the real run does.

## 3. Validate

```bash
scripts/toolbox make ansible-validate-agent-host AGENT_HOST_LIMIT=workbench01 AGENT_HOST_MAIN="$CORE_MAIN" AGENT_HOST_CONFIG_MAIN="$CONFIG_MAIN"
```

After the second host is converged, run it once without `AGENT_HOST_LIMIT`, so that it compares the hosts.

Then check that agents can log in. It must print `PASS` with the system logs readable:

```bash
scripts/agent-login-check workbench01.lab.example.net
```

**After a reboot,** and whenever a host seems off, read its session status. It is a Tier 1 read as `agent-ro` and changes nothing; without `AGENT_HOST_LIMIT` it reads every agent host:

```bash
make agent-host-status AGENT_HOST_LIMIT=workbench01
```

It shows Claude Code's version, the Remote Control and toolbox services (state, restarts, folder), whether Remote Control waits for its first-use question ([section 6](#6-ways-to-work)), the checksums of the managed settings, the guard, the session title hook, the pending-prompt hook and the folder's `CLAUDE.md` and settings, each checkout's branch, commit, changes and worktrees, tmux and the uptime. Under "waiting on" it shows each permission prompt a session waits on: the tool, the program and its subcommand (such as `make certificates-put`, never the arguments), how long it has waited, and the session and its folder. This is read when the prompt opens, not every two minutes. The host's own timer writes it every `agent_host_status_every` (two minutes by default), so it is at most that old; a status older than three of its runs means the timer stopped. What the host wrote is printed without control characters, so it can't steer your terminal. `--json` is for scripts: `scripts/agent-host-status workbench01 --json`.

## 4. First use

**Sign in.** The sign-in is your own account:

```bash
ssh -t agent@workbench01.lab.example.net '~/.local/bin/claude auth login'
```

`claude auth status --text` shows when it ends. Check it before unattended work: sessions stall once it lapses.

**Copy the repository over.** On the host, `~/src/grumpyLab` is the folder for all repositories of the organization, each under its GitHub name. The host has no GitHub access yet, so the repository travels from your workstation as a bundle. The first command below runs on the workstation, outside the toolbox, and its `git fetch` uses the workstation's own GitHub login. `<configuration>` is the name of your configuration's repository.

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

The first command takes several minutes. It fails when the image isn't built or the toolbox doesn't run. If a download timed out, run it again.

After a reboot the toolbox container is stopped; `make bootstrap-compose-up` starts it. Its message that the container name is already in use is harmless.

## 5. Test the guard in Claude Code

On each way of working in [section 6](#6-ways-to-work), ask a session to run exactly this one command, and to stop if it is refused:

```bash
cat guard-test.tfplan
```

The guard refuses to read a saved plan, by its name alone. No file of that name exists, so the test can't change anything.

| The command's own answer | What it means |
|---|---|
| It names `agent-guard` and `protected-path` | Passed |
| It is refused without that name, or it says `No such file or directory` | Not passed |
| The session didn't run it | No result; ask once more |

If it doesn't pass, use that way of working only for Tier 0 work, and record on the host's ticket which way of working it was, with the Claude Code version (`claude --version`).

## 6. Ways to work

| For | How |
|---|---|
| Unattended work | The account's `grumpylab-remote-control.service`: `claude remote-control` in server mode, in the folder that holds the checkouts, driven from claude.ai or the mobile app. New sessions start in Auto; a resumed one may keep its old mode. The converge installs and enables it; start it with `systemctl --user start grumpylab-remote-control.service`. Its very first use on a host asks "Enable Remote Control? (y/n)", which the service can't answer: it fails and is tried again every minute, and the converge and `make agent-host-status` warn about it. Answer once by hand in a terminal on the host, as the account: `cd ~/src/grumpyLab && ~/.local/bin/claude remote-control` (the full path, since a shell without a login has no `~/.local/bin` on its path), answer `y`, and stop it with Ctrl-C; the service takes over at its next try. Transcripts are stored by Anthropic while it is connected. |
| Hands-on work | The desktop app's SSH connection to `agent@workbench01.lab.example.net`. Its sign-in can end while the workstation sleeps. |
| Fallback | `claude` in tmux, for watching or a short task; never a second Remote Control next to the service |

```bash
ssh -t agent@workbench01.lab.example.net tmux new -A -s main
```

**What is trusted.** The converge trusts the sessions' folder and each checkout listed in `agent_host_github_checkouts`, and nothing outside the account's home ([technical specification](../specifications/technical-specification.md#agent-hosts)). A checkout's trust covers the worktrees agents make of it, so git reads there don't ask. If one still shows "Git would use a repository that Claude Code cannot match…", that repository isn't a listed checkout: add it to the list and converge, rather than accepting the question on the host.

A tmux session outlives the SSH connection, but not a reboot. Don't forward the SSH agent; the host refuses it.

**Name a session yourself** when `<host> · <agent>` says too little or the work changes: `/rename workbench01 · Ticket drafts`, or at the start:

```bash
claude --remote-control "$(hostname -s) · Ticket drafts"
```

### Check the session names

Do this after the first converge with the title hook, and after a Claude Code update that changes titles. How names are made is in the [specification](../specifications/technical-specification.md#agent-hosts). Only a signed-in session can show these:

1. A session without a name, started with Remote Control, shows `<host> · <agent>` (for example `workbench01 · Agent A`) on claude.ai/code, not only in the terminal, and keeps it after the first prompt.
2. A session started with `claude --remote-control "<host> · <work>"` keeps that name, also after the first prompt.
3. The same without the host in the name: claude.ai/code shows the host in front, or at least the name as given.
4. A session that `claude remote-control` (server mode) opens, and one opened by the desktop app over SSH, get a title too.
5. A name that already ends with the host, such as `Agent A · workbench01`, doesn't get the host a second time.
6. After `/rename` and after a rename on claude.ai/code, the next prompt leaves the name alone, apart from the host in front.

If one fails, start sessions with an explicit name until the hook is fixed.

## 7. Change the guardrails

`scripts/agent-guard` and the managed settings are yours to edit. After the merge, converge both hosts ([section 2](#2-converge-tier-3)) and repeat [section 5](#5-test-the-guard-in-claude-code).

To go back to an older guard, revert its change in a pull request, merge that, and converge both hosts again. The converge refuses a guard that differs from the core's main.
