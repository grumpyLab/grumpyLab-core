# Store and Change Secrets

**Kind:** runbook  
**Audience:** Operator  
**Last updated:** 2027-01-01  
**Status:** Active runbook  
**Scope:** Setting up Bitwarden Secrets Manager, storing secrets there, changing the root `.env`, and making the Ansible key

The rules are in the [access specification](../specifications/access-specification.md#secrets-manager-integration), and how the tools find a secret is in the [technical specification](../specifications/technical-specification.md#secrets-manager-integration). When a token is lost, or you can't get into Bitwarden: [Get back into the secrets manager](./get-back-into-the-secrets-manager.md). The commands run in the toolbox, from the host with `scripts/toolbox` in front. Those that ask for a token need a terminal.

## 1. Set up Bitwarden

1. Check the subscription and what it still has room for. The [Free plan](https://bitwarden.com/help/secrets-manager-plans/) allows two users, three projects and three machine accounts.
2. Create the projects: `grumpyLab-main`, and `grumpyLab-agents` for the agents' keys ([what belongs where](../specifications/technical-specification.md#two-projects)).
3. Create the machine accounts ([permissions](https://bitwarden.com/help/machine-accounts/)). These three are all that the Free plan allows. In each one's **Projects** tab, add the projects and choose the permission:

   | Account | For | Permission |
   |---|---|---|
   | `grumpylab-workstation-read` | Your workstation: the read token, which `.env` stores | **Can read** on both projects |
   | `grumpylab-bootstrap` | Storing secrets: the write token, which you type | **Can read, write** on both projects |
   | `grumpylab-agents-read` | The agent hosts | **Can read** on `grumpyLab-agents` only |

4. When you first make `.env` from its example, fill in the two projects' IDs by hand, `BWS_PROJECT_ID` and `BWS_PROJECT_ID_AGENTS`. They are no secrets. **Type no token and no secret into the file.**
5. Store the secrets, each with [step 3](#3-store-one-secret-without-env), and the Ansible key with [step 5](#5-make-the-ansible-key). A push needs only the write token, which it asks for. Make that token when you need it, under `grumpylab-bootstrap`, with a short expiry, and store it nowhere.
6. Store the read token, made under `grumpylab-workstation-read` with an expiry date, once every key of the catalog is stored:

   ```bash
   scripts/toolbox make env-set ENV_SET_ARGS=read-token
   ```

   It asks for the token at a hidden prompt, and stores it only when it can fetch every key. A new token later goes in the same way.

<a id="a-read-token-for-this-shell"></a>
**Until step 6 works,** a command that reads from Bitwarden takes the read token from your shell. **Paste this line alone,** press Enter, then paste the token and press Enter again. Nothing is shown:

```bash
read -rs BWS_ACCESS_TOKEN && export BWS_ACCESS_TOKEN
```

`scripts/toolbox` passes it on. Afterwards: `unset BWS_ACCESS_TOKEN`. With other lines pasted behind it, the shell would take the next line as the token, and show the real one when you type it.

### Change over to a token that only reads

For an installation whose stored token belongs to `grumpylab-bootstrap`, which can also change and delete every secret. No secret is touched, and the agent hosts go on as before.

1. See that every key can be read now:

   ```bash
   scripts/toolbox python3 scripts/secrets-manager-env.py --check
   ```

   Expect: `Found once, with a value:` and the names. If a key is missing, settle that first: step 4 would refuse the new token for it.

   **Then find out which token `.env` holds:** look at the names under `grumpylab-bootstrap`, tab **Access tokens**, and write its name down. If a copy of the same token is your way back from offline, or your write token, make a new one for that copy first. Until that is done, leave out step 6.
2. In Bitwarden's web app, under Secrets Manager: **New**, **Machine account**, the name `grumpylab-workstation-read`, **Save**. Open it, and in the tab **Projects** add `grumpyLab-main` and `grumpyLab-agents`, each with **Can read**.
3. In its tab **Access tokens**: **Create access token**, a name with today's date, and a date at **Expires** (it stands at "Never"). The value is shown only once. Leave the window open until step 4 is done.
4. Open a new terminal, and store the token. Paste it only when the hidden prompt is on the screen: earlier, it lands in the shell and its history. It is stored only if it can fetch every key:

   ```bash
   scripts/toolbox make env-set ENV_SET_ARGS=read-token
   ```

   **Go on only if** it says `BWS_ACCESS_TOKEN: replaced`. After any other answer revoke nothing: the old token is still in use.
5. Look at the **Projects** tab of `grumpylab-workstation-read` once more: both say **Can read**. That is the proof that the stored token can't write. Don't try it with a push: a token that can write after all would change a real secret.
6. Open `grumpylab-bootstrap`, tab **Access tokens**, and revoke the one token that `.env` held, with its menu and **Revoke access token**. No other one: a token there may be somebody's way back. A program that had logged in before may go on for up to an hour.
7. Run step 1 again. Expect the same answer. In a shell where the old token is exported: `unset BWS_ACCESS_TOKEN`.
8. Delete the `.env` backup that step 4 made (it prints the name): it holds the old token, which is worthless now, and the rest of `.env`.

**From now on** a push needs a new token from `grumpylab-bootstrap`. A push that is given the read token stores nothing and says that the operation failed.

**If step 4 refuses the token,** `.env` is unchanged and the old token still works. Look at the two projects and their permission, then run it again.

## 2. Push what `.env` holds

```bash
scripts/toolbox make bws-push
```

It asks for the write token at a hidden prompt, every time. It takes the keys that the catalog (`metadata/config/shared/secrets-manager-catalog.yaml`) lists, from the environment first and then from `.env`:

- a missing key is created, and an equal one skipped;
- an empty value or a known placeholder is reported and skipped;
- a key that differs or is there twice is reported as an error, and the others go on.

No value is printed or put into a command's arguments. Each value has to be on one line; a multiline key goes in as `ANSIBLE_PRIVATE_KEY_B64`.

**After looking at the differences,** `make bws-push-force` updates them. An update reaches every project that shares the secret.

**Only some keys:** `scripts/toolbox python3 scripts/push-secrets-manager.py --only KEY`, repeated as needed. A key named this way has to have a value.

## 3. Store one secret without `.env`

For example `CERT_GET_PUT_DNS_TOKEN`:

```bash
scripts/toolbox make bws-push BWS_PROMPT=CERT_GET_PUT_DNS_TOKEN
```

It asks for the value at a hidden prompt, then for the write token. It creates the key in its project. **A different value that is stored already is replaced without a question.** It prints only the name and the outcome. It refuses an empty value, one with spaces or line breaks and, for the certificates' DNS token, a global API key (37 hex digits).

## 4. Change `.env`

`make env-set` changes the file; don't edit it by hand ([rule](../specifications/access-specification.md#secrets-manager-integration)). It writes a backup first (`.env.bak-<time>`, mode `0600`, in the key folder's `env-backups/`), prints names and a status only, and can be run again. `--dry-run` shows what would change:

```bash
scripts/toolbox make env-set ENV_SET_ARGS='--dry-run fill --all'
```

| Case | Command (`ENV_SET_ARGS`) |
|---|---|
| Store new Proxmox token secrets from `secrets/runtime/proxmox-tokens/<node>-<identity>.json` (the key is the file's `secret_env`), push them, then delete the files | `from-token --identity agent-ro node01 node02 node03 --push --delete-files` |
| Rename keys (a map file holds `OLD: NEW` YAML or `OLD=NEW` lines; `--keep-old` copies instead) | `rename OLD=NEW ...` or `rename --map map.yaml` |
| Fill missing or empty keys from Secrets Manager, from [either project](../specifications/technical-specification.md#two-projects) (never overwrites; read-only token is enough) | `fill KEY ...` or `fill --all` |
| Remove keys the repository no longer uses (refuses a key that `.env.example` or the catalog still lists; does not change Secrets Manager) | `remove KEY ...` |
| Push named keys to Secrets Manager, each to [its own project](../specifications/technical-specification.md#two-projects) (asks for the write token) | `push KEY ... [--force]` |
| Renew the agents' SSH keys: create new ones, put them in use and push them, or go back (`switch` and `back` ask for the write token) | `agent-keys new`, `agent-keys switch`, `agent-keys back` |
| Store a new operations-read token as `BWS_ACCESS_TOKEN`: typed in at a hidden prompt, stored only if it fetches every catalog key. Then revoke the old token in Bitwarden. A shell in which the old one is exported still uses it: unset it there | `read-token` |

Token files are deleted only after a successful push. For a change that the tool doesn't cover, a script that follows the same rule is fine.

## 5. Make the Ansible key

At the first bootstrap, when there is no key anywhere. It needs a read token, from `.env` or [from your shell](#a-read-token-for-this-shell):

```bash
scripts/toolbox make env-set ENV_SET_ARGS='--dry-run ansible-key'
scripts/toolbox make env-set ENV_SET_ARGS=ansible-key
```

1. It looks for either half of a key in the key folder, the environment, `.env` and every project that the read token can see. It never replaces one.
2. When it finds none, it says where it looked and asks for the word `new`.
3. It asks for the write token, which looks as well: a project that the read token can't see may hold a key. If it does, the new key is removed again.
4. Until the new key is stored, it waits as `ansible-automation.key.new`, which nothing uses. A file of that name that was there before is never removed.

**With a key that exists already,** run `make ansible-keys-prepare` first, which writes its files, and then the command above. It stores only what isn't stored yet, such as the public half. The public half is optional, also in the configuration's secrets catalog: without an entry for `ANSIBLE_PUBLIC_KEY` only the private half is stored, and the public one is derived from it.

**Afterwards,** `scripts/toolbox make ansible-keys-prepare` and `scripts/toolbox make ansible-keys-check` before the first Ansible or template run. The settings:

- `GRUMPYLAB_KEY_DIR`
- `ANSIBLE_PRIVATE_KEY_FILE`
- `ANSIBLE_PRIVATE_KEY_B64` (if no file is pre-provisioned)
- `ANSIBLE_PUBLIC_KEY` (optional: otherwise derived from the private key)
- `ANSIBLE_PUBLIC_KEY_FILE`
- `TEMPLATE_SSHKEY`
- `TF_VAR_ssh_public_key` (optional: otherwise the public key above)

The rules for the key files are in the [access specification](../specifications/access-specification.md#ssh-key-handling).

## 6. Run one command with a secret

Make targets and `scripts/octodns` fetch what they need by themselves. For another command:

```bash
scripts/toolbox python3 scripts/secrets-manager-env.py --only KEY -- COMMAND
```

It takes the read token from `.env`, or [from your shell](#a-read-token-for-this-shell). Run only a command you trust: it gets the token too. To put missing values into `.env` instead, use `make env-set` ([step 4](#4-change-env)).

## 7. Check what is stored

| Question | Command |
|---|---|
| Is every catalog key in Bitwarden, once and not empty? | `scripts/toolbox python3 scripts/secrets-manager-env.py --check`, also with `--only KEY` |
| Does every target find its secrets without `.env`? | `scripts/toolbox make secrets-check` ([what it shows](../specifications/technical-specification.md#checking-what-env-still-holds)) |

Both print names only and change nothing.

## When a step fails

| What you see | What to do |
|---|---|
| A tool stops and names `BWS_PROJECT_ID` or `BWS_PROJECT_ID_AGENTS` | The two are equal, or the token can't read that project. Correct the ID or the account's access |
| A push refuses a key because it is in the other project | Move it in Bitwarden first; `--force` doesn't help |
| A push says `operation failed` for each key that it would store | The token that you typed can only read. Make one under `grumpylab-bootstrap` |
| A push refuses a new agents key | `BWS_PROJECT_ID_AGENTS` is empty. Set it first |
| `ansible-key` finds two keys that differ, and stores nothing | Find out which one the hosts accept before you change either |
| A command says that a value which `.env` holds is not set | Its target doesn't declare the name ([how](../specifications/technical-specification.md#runtime-retrieval)). That is a change of the `Makefile` |
| `.env` may have been seen by someone | 1. Revoke the token in Bitwarden at once. 2. Replace every secret that it could read, and every one in `.env`: whoever had the token may have copied them ([how each is replaced](../specifications/access-specification.md#classes-of-secret)). 3. Store a new token ([step 1](#1-set-up-bitwarden)) |
