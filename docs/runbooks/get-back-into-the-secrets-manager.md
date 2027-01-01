# Get Back into the Secrets Manager

**Kind:** runbook  
**Audience:** Operator  
**Last updated:** 2027-01-01  
**Status:** Draft: written from the tools and from Bitwarden's help pages, not tried yet  
**Scope:** What to do when a token of Bitwarden Secrets Manager is lost or was revoked, or when only the offline copy is left; also as a trial

**Where to begin**
- **You can't log in to Bitwarden:** [part 3](#3-with-the-offline-copy-only).
- **You can, but a token is lost, or somebody may have seen it:** [part 1](#1-the-workstations-token) for the workstation, [part 2](#2-the-agent-hosts-tokens) for an agent host.

The rules are in the [access specification](../specifications/access-specification.md#secrets-manager-integration): a lost token is replaced, never restored, and this way back has to be tried. Everyday work with secrets is in [Store and change secrets](./manage-secrets.md), at `https://github.com/grumpyLab/grumpyLab-core/blob/main/docs/runbooks/manage-secrets.md`.

**Keep a printed or offline copy of this page with the recovery code.** You need it when nothing else is there. Print it again when it changes.

| Part | Needs | Doesn't need |
|---|---|---|
| 3, the way in | the offline copy, any device with a browser, the internet | the lab, GitHub, the password manager, your usual device |
| 1, the workstation's token | your login to Bitwarden, a workstation with both checkouts and the toolbox | the lab, GitHub |
| 2, the agent hosts' tokens | part 1, and the agent host running | GitHub |

If the workstation is gone too, part 3 comes first. Then the checkouts and the toolbox come back from GitHub or from the [recovery bundles](./recover-from-git-bundles.md) (`https://github.com/grumpyLab/grumpyLab-core/blob/main/docs/runbooks/recover-from-git-bundles.md`), and then part 1.

## As a trial

Take the three parts in this order, on a quiet day. Each can be tried alone. Write down only the date and the result, never a value. An emergency has none of what a trial needs first:

- You can log in to Bitwarden as an owner of the organization, and stay logged in on your usual device.
- For part 1, every key can be read now:

  ```bash
  scripts/toolbox python3 scripts/secrets-manager-env.py --check
  ```

- For part 3, the offline copy is at hand, and it has everything in [this list](#what-the-offline-copy-needs).

## 1. The workstation's token

The token belongs to the machine account `grumpylab-workstation-read`, which can only read. Whoever has it can read every secret, and change none. **If your stored token still belongs to `grumpylab-bootstrap`,** it can change them too: take [the steps for changing over](./manage-secrets.md#change-over-to-a-token-that-only-reads) instead of this part.

1. **If somebody may have seen the token, revoke it first:** in the web vault, `https://vault.bitwarden.com` or `https://vault.bitwarden.eu`, under Secrets Manager, Machine accounts, choose `grumpylab-workstation-read`, then Access tokens, the token's menu, Revoke access token. Everything that uses it stops until step 5. In a trial, leave it for step 6.
2. In the same place choose Create access token. Give it a name with today's date, and an expiry date. **Its value is shown only once.**
3. Open a new terminal, so that no old token is left in the shell.
4. **On a new workstation only:** there is no `.env` yet, and the next step would stop with "does not exist". Make it, and put in the two projects' IDs by hand, `BWS_PROJECT_ID` and `BWS_PROJECT_ID_AGENTS`. They are no secrets; Bitwarden shows them in the list of projects under Secrets Manager. Type nothing else into the file.

   ```bash
   make bootstrap-env-init
   ```

5. Store it. The command asks for the token at a hidden prompt, tries every key of the catalog with it, and changes nothing if one is missing:

   ```bash
   scripts/toolbox make env-set ENV_SET_ARGS=read-token
   ```

   Expect: `BWS_ACCESS_TOKEN:` with a status, and the reminder to revoke the old token.
6. Revoke the old token, as in step 1.
7. Read again, now without the old one:

   ```bash
   scripts/toolbox python3 scripts/secrets-manager-env.py --check
   ```

   Expect: every key is found.

**The write token** is stored nowhere, so there is nothing to replace on the workstation. It belongs to `grumpylab-bootstrap`. If it is lost, revoke it there, and create a new one when you next store a secret. The next push shows whether it works ([steps](./manage-secrets.md#2-push-what-env-holds)): a key that is stored with the same value is reported as `Unchanged`.

## 2. The agent hosts' tokens

One host after the other. The other ones keep working meanwhile.

1. Create a new access token under the machine account `grumpylab-agents-read`, named after the host, with an expiry date.
2. Install it. It asks for the token and its expiry date, tries it with a fetch, and only then puts it in the old one's place:

   ```bash
   scripts/toolbox make agent-secrets-token AGENT_VM=workbench01
   ```

   Expect: a line that says what was fetched, by name, and the reminder to revoke the old token.
3. Revoke the token that this host used before.
4. **The next day,** see whether the daily fetch worked with the new token:

   ```bash
   scripts/toolbox make agent-host-status LIMIT=workbench01
   ```

   Expect: a line `secrets` with a date after the old token was revoked, and no warning. If it shows `?`, the host hasn't had a converge since this line exists. Then look on the host itself, with `systemctl status grumpylab-agent-secrets.service`: a run after that date, with `status=0/SUCCESS`.

While a host has no working token, it keeps the secrets it fetched last, until it restarts.

## 3. With the offline copy only

This is the way back when the usual device and the password manager are gone.

**What it does to your account:** the recovery code turns off every two-step login method, and it works once. After it you have a new code, and the one in the offline copy is worthless. So a trial is finished only when the new code is in the offline copy.

**In a trial, first**
- Stay logged in on your usual device until the end. That is the way back if something goes wrong.
- Look whether the organization has the policy that asks every member for two-step login. If it does, stop here: Bitwarden removes a member from such an organization when the recovery code is used, and another admin or owner has to restore them.

**Then**
1. Take the offline copy, and nothing else: another device, or a private browser window without the extension. Look nothing up in the password manager. If you miss something, write down what: that is the result you are looking for.
2. Open the page for the recovery code at the address in the offline copy: `https://vault.bitwarden.com/#/recover-2fa/`, or `https://vault.bitwarden.eu/#/recover-2fa/` for an account in the EU.
3. Enter the e-mail address, the master password and the recovery code.
4. If it asks you to log in, do so with the e-mail address and the master password. Until two-step login is on again, Bitwarden sends a code to your e-mail address on a device it doesn't know. **So you need your mailbox too,** without the password manager.
5. Turn two-step login on again, under Settings, Security, Two-step login. The old device is gone, so this needs a new second factor: the spare key or the phone from the list below.
6. There, choose View recovery code, and put the new one into the offline copy in the place of the old one.
7. **You are in.** Show that you have the secrets manager back: open Secrets Manager, create an access token for `grumpylab-workstation-read`, and take part 1 with it from step 3 on. In a trial you may revoke it at once instead.

### What the offline copy needs

| What | Why |
|---|---|
| The account's e-mail address and its region (`.com` or `.eu`) | The page asks for the one and depends on the other |
| **The master password** | Without it nobody can open the account, Bitwarden neither |
| The recovery code for two-step login | The usual device is gone |
| The way into the mailbox without the password manager | The code for a new device goes there |
| A spare security key, or a phone that can take over as the second factor | Two-step login has to be on again, and the usual device is gone |
| Every secret that can't be made again: root passwords of physical devices, the recovery codes of other accounts, encryption keys of backups, a CA's private key ([all classes](../specifications/access-specification.md#classes-of-secret)) | If the account itself is gone |
| This page, printed | The links in it lead nowhere without GitHub |

**No token belongs in it.** With the account back, a new one takes a minute.

## If the account itself is gone

Without the master password there is no way back into it. [Bitwarden's page](https://bitwarden.com/help/forgot-master-password/), `https://bitwarden.com/help/forgot-master-password/`, lists what can still help: another device that is still logged in, or an emergency contact. That contact gets into your own vault; the page says nothing about Secrets Manager.

1. Make a new account, organization, projects and machine accounts ([steps](./manage-secrets.md#1-set-up-bitwarden)).
2. Store the secrets that can't be made again, from the offline copy.
3. Make every other secret new where it is issued, and store it ([classes of secret](../specifications/access-specification.md#classes-of-secret)). What is still in `.env` or on a running host can be read there first.
4. Take parts 1 and 2.

**A second owner of the organization avoids all this.** Bitwarden recommends a backup owner, and promotes nobody without a request from the owner's own e-mail address.

## When a step fails

| Part | What you see | What to do |
|---|---|---|
| 1 | `Secrets Manager login failed with BWS_ACCESS_TOKEN` | Look first whether the network and Bitwarden are up. If they are, the token has expired or was revoked: part 1 |
| 1 | `The new token could not fetch every catalog key: .env unchanged` | The new token belongs to an account that can't read both projects. Look at the machine account's projects, then create the token there |
| 1 | A command still uses the old token | `BWS_ACCESS_TOKEN` is set in that shell: `unset BWS_ACCESS_TOKEN` |
| 1, 2 | A revoked token still works for a while | A program that had logged in with it may go on for up to an hour ([Bitwarden](https://bitwarden.com/help/access-tokens/)) |
| 2 | `The token was not installed`, with a reason | The host still has its old token. Correct the reason and run it again |
| 2 | `The token is in use, but a later step failed` | On the host: `systemctl status grumpylab-agent-secrets` |
| 3 | The recovery code is refused | It was used before, and nobody wrote down the new one. Use the device that is still logged in to see today's code |
| 3 | You were removed from the organization | Its policy asks for two-step login. Turn it on again; another owner or admin restores you |

## Afterwards

- Record for each part the date and the result, and in part 3 what was missing. In the installation's records, never a value.
- The offline copy has the new recovery code.
- Every token that was replaced is revoked, and each new one has an expiry date that somebody will notice.
