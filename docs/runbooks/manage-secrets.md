# Store and Change Secrets

**Kind:** runbook  
**Audience:** Operator  
**Last updated:** 2027-01-01  
**Status:** Active runbook  
**Scope:** Setting up Bitwarden Secrets Manager, storing secrets there, changing the root `.env`, and making and replacing the Ansible key

The rules are in the [access specification](../specifications/access-specification.md#secrets-manager-integration), and how the tools find a secret is in the [technical specification](../specifications/technical-specification.md#secrets-manager-integration). When a token is lost, or you can't get into Bitwarden: [Get back into the secrets manager](./get-back-into-the-secrets-manager.md). The commands run in the toolbox, from the host with `scripts/toolbox` in front. Those that ask for a token need a terminal.

## 1. Set up Bitwarden

1. Check the subscription and what it still has room for. The [Free plan](https://bitwarden.com/help/secrets-manager-plans/) allows two users, three projects, and three machine accounts.
2. Create the projects: `grumpyLab-main`, and `grumpyLab-agents` for the agents' keys ([what belongs where](../specifications/technical-specification.md#two-projects)).
3. Create the machine accounts ([permissions](https://bitwarden.com/help/machine-accounts/)). Use at most these two and keep the third free:

   | Account | For | May |
   |---|---|---|
   | `grumpylab-bootstrap` | Your workstation | Read and write both projects |
   | `grumpylab-agents-read` | The agent hosts | Read `grumpyLab-agents` only |

4. When you first make `.env` from its example, fill in the two projects' IDs by hand, `BWS_PROJECT_ID` and `BWS_PROJECT_ID_AGENTS`. They are no secrets. **Type no token and no secret into the file.**
5. Store the secrets, each with [step 3](#3-store-one-secret-without-env), and the Ansible key with [step 5](#5-make-the-ansible-key). A push needs only the write token, which it asks for.
6. Store the read token, with an expiry date set in Bitwarden, once every key of the catalog is stored:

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
| Store new Proxmox token secrets from the configuration's `secrets/runtime/proxmox-tokens/<node>-<identity>.json` (the key is the file's `secret_env`), push them, then delete the files. It fails when none of the files is there | `from-token --identity agent-ro node01 node02 node03 --push --delete-files` |
| Rename keys (a map file holds `OLD: NEW` YAML or `OLD=NEW` lines; `--keep-old` copies instead) | `rename OLD=NEW ...` or `rename --map map.yaml` |
| Fill missing or empty keys from Secrets Manager, from [either project](../specifications/technical-specification.md#two-projects) (never overwrites; read-only token is enough) | `fill KEY ...` or `fill --all` |
| Remove keys the repository no longer uses (refuses a key that `.env.example` or the catalog still lists; does not change Secrets Manager) | `remove KEY ...` |
| Push named keys to Secrets Manager, each to [its own project](../specifications/technical-specification.md#two-projects) (asks for the write token) | `push KEY ... [--force]` |
| Renew the agents' SSH keys: create new ones, put them in use, and push them, or go back (`switch` and `back` ask for the write token) | `agent-keys new`, `agent-keys switch`, `agent-keys back` |
| Replace the key for Ansible's login: create a new one, put it in use, or go back (`switch` and `back` ask for the write token). Then the [hosts](#replace-the-ansible-key) | `ansible-key new`, `ansible-key switch`, `ansible-key back` |
| Store a new operations-read token as `BWS_ACCESS_TOKEN`: typed in at a hidden prompt, stored only if it fetches every catalog key. Then revoke the old token in Bitwarden. A shell in which the old one is exported still uses it: unset it there | `read-token` |

Token files are deleted only after a successful push. For a change that the tool doesn't cover, a script that follows the same rule is fine.

## 5. Make the Ansible key

At the first bootstrap, when there is no key anywhere. It needs a read token, from `.env` or [from your shell](#a-read-token-for-this-shell):

```bash
scripts/toolbox make env-set ENV_SET_ARGS='--dry-run ansible-key'
scripts/toolbox make env-set ENV_SET_ARGS=ansible-key
```

1. It looks for either half of a key in the key folder, the environment, `.env`, and every project that the read token can see. It never replaces one.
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

### Replace the Ansible key

After a leak, or whenever you want a new one ([rules](../specifications/access-specification.md#exchange-ansible-key)). In a shell where one of the key's settings is exported, unset it first.

1. Make the new key and put it in use. From here until step 3, other Ansible runs from this workstation fail on a host that has only the old key:

   ```bash
   scripts/toolbox make env-set ENV_SET_ARGS='ansible-key new'
   scripts/toolbox make env-set ENV_SET_ARGS='ansible-key switch'
   ```

2. Exchange it on one host that you can do without, first as a preview:

   ```bash
   scripts/toolbox make ansible-key-converge LIMIT=<host> ANSIBLE_CHECK=1
   scripts/toolbox make ansible-key-converge LIMIT=<host>
   ```

3. Then on all of them: `LIMIT=managed_linux`. It changes nothing on a host that has the new key already. Run it again until it passes for every host.
   - **A host that is off** ends the run, and the hosts after it aren't reached. Leave it out, `LIMIT='managed_linux:!<host>'`, and take it by its name once it is up. Write down which ones are left: each accepts the old key until then.
   - **A host outside `managed_linux`** may have this login too: an appliance, or a VM that Terraform built and nobody has converged. `scripts/toolbox make ansible-ping-private` tries the new key on every host of the inventory: look at each one that refuses it. Go through the VMs in the Terraform configuration too. Take each such host by its name, the preview first. A host that isn't in the inventory gets in there first, or the key is replaced on its console.
4. Read what it says about each host. After a leak, end every login that you can't explain. Where it names another file with the old key, remove the key there. It looks only in `~/.ssh/authorized_keys*` of the local accounts and in `/etc/ssh/authorized_keys.d/`.
5. Another workstation or checkout with its own key folder still has the old files. Remove them there; `make ansible-keys-prepare` writes the new ones.
6. Keep `ansible-automation.key.old` as long as you keep a backup of a VM from before the exchange: a VM that is restored from one accepts only the old key, and needs step 2 again. Then remove it.

**When the new key doesn't get in, or the connection is lost,** the run stops at that host, and the host puts its old file back within ten minutes. Run it again, without the preview: it ends what the broken run left, and goes on. To go back everywhere: `ansible-key back`, then step 3.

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
| A push refuses a new agents key | `BWS_PROJECT_ID_AGENTS` is empty. Set it first |
| `ansible-key` finds two keys that differ, and stores nothing | Find out which one the hosts accept before you change either |
| `ansible-key switch` says that `ansible-automation.key.old` is in the way | It is the key from the last replacement. Remove it once every host refuses it |
| `make ansible-key-converge` says that a host accepts none of the keys | The host has another key, or refuses the login. Look on its console |
| A command says that a value which `.env` holds is not set | Its target doesn't declare the name ([how](../specifications/technical-specification.md#runtime-retrieval)). That is a change of the `Makefile` |
| `.env` may have been seen by someone | 1. Revoke the token in Bitwarden at once. 2. Replace every secret that it could read, and every one in `.env`: whoever had the token may have copied them ([how each is replaced](../specifications/access-specification.md#classes-of-secret)). 3. Store a new token ([step 1](#1-set-up-bitwarden)) |
