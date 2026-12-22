# Secrets

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-20

Do not store plaintext credentials in this repository.

## Preferred handling model

The rules are in the [access specification](../docs/access-specification.md#secrets). The operator's decision on Bitwarden now and a local Vault later is in the installation's decision records. So far only the tools' support for [two projects](#two-projects) is built; this page describes how things work today.

## Automated leak prevention controls

The repository uses `gitleaks` as the canonical secret scanner with one shared policy file at [`.gitleaks.toml`](../.gitleaks.toml).

Controls in place:

- local pre-commit hook runs scanner before commits using [`.pre-commit-config.yaml`](../.pre-commit-config.yaml)
- CI scan runs on pushes and pull requests via [`.github/workflows/secret-scan.yml`](../.github/workflows/secret-scan.yml)
- CI scan uses full history mode and fails on findings
- redacted SARIF results are kept as a workflow artifact and uploaded to GitHub code scanning when it is enabled for the repository (public, or private with GitHub Advanced Security); the upload cannot fail the scan job
- scanner output is redacted to reduce risk of exposing secret values in logs

Coverage includes:

- API tokens and credentials (for example Cloudflare, Proxmox, OPNsense, Argo CD, Rundeck)
- private key material and high-risk key files
- kubeconfig and Terraform state-style artifacts
- accidental commits of resolved local env files

What operators must not do with secrets is in the [access specification](../docs/access-specification.md#leakage-prevention).

## Recommended GitHub settings for a public repository

For a public repository, enable and enforce:

1. Secret scanning and push protection (where available for the repository plan)
2. Code scanning alerts visibility for maintainers and owners
3. Dependency graph and Dependabot alerts
4. Dependency review checks on pull requests
5. Branch protection requiring the secret scan workflow status check before merge
6. Pull request review requirements and restricted direct pushes to protected branches

## Recommended secret categories

Moved to the access specification: [Classes of secret](../docs/access-specification.md#classes-of-secret).

## Bitwarden Secrets Manager

The Podman role retrieves Secrets Manager values on the controller, and the push and retrieval helpers below use a Secrets Manager catalog. The toolbox includes `bws` and the SDK dependency.

### Two projects

The catalog (`metadata/config/shared/secrets-manager-catalog.yaml`) says which Bitwarden project each key belongs to. A plain name belongs to the **main** project, `grumpyLab-main`; `{name: KEY, project: agents}` belongs to the **agents** project, `grumpyLab-agents`. The catalog uses the labels `main` and `agents`, not the projects' names. The list of agents keys is decided in the installation's decision records, and a test keeps the catalog equal to it.

| Setting | Project | When it is empty |
|---|---|---|
| `BWS_PROJECT_ID` | main | Error |
| `BWS_PROJECT_ID_AGENTS` | agents | Only the main project is used |

The two IDs must differ. The token must be able to read every project that is set; otherwise the tools stop and name the setting.

| Where the key is | Retrieval | Push |
|---|---|---|
| Its own project | Used | Updated as [below](#bootstrap-push) |
| The other project | Used, with a warning | Refused, also with `--force`: move it in Bitwarden first |
| Both projects, or twice in one | Error | Error |
| Neither | Error | Created in its own project |

**While `BWS_PROJECT_ID_AGENTS` is empty,** agents keys are read from the main project without a warning. A push updates an agents key that is already in main, and refuses to create a new one.

**Limit:** Bitwarden shows a token only what it can read. A copy in a project that is not set here goes unnoticed.

To check what is stored, `--check` looks up every catalog key in Bitwarden, even those already set in `.env`. It prints names only and changes nothing:

```bash
scripts/toolbox python3 scripts/secrets-manager-env.py --check
```

It fails if any key is missing, duplicated or empty, and names each one. Add `--only KEY` to limit it.

### Bootstrap push

The push helper reads populated, local `.env` values and processes the exact keys
listed in `metadata/config/shared/secrets-manager-catalog.yaml`.
Values must be single-line assignments; quote values containing spaces and use
`ANSIBLE_PRIVATE_KEY_B64` for multiline keys. Existing nonempty environment
values take precedence over `.env`. Empty values and known placeholders are
reported and skipped, except explicitly selected `--only` keys, which must be
populated. Supply the access token at runtime where you can. Keeping it in `.env`
is allowed only as the [accepted risk](#access-and-integration-prerequisites)
below, which an installation records with its conditions.

Use a dedicated bootstrap machine account, `grumpylab-bootstrap` on the
operator's workstation, with **Can read, write** on both projects, and a
separate read-only account for the agent hosts, `grumpylab-agents-read`, with
**Can read** on `grumpyLab-agents` only. The third account is kept free. Do not
create an account without approval. Use at most three accounts in total;
the [Free plan](https://bitwarden.com/help/secrets-manager-plans/) allows up
to two users, three projects, and three machine accounts. Check the actual
subscription and existing capacity first. Bitwarden's
[machine-account documentation](https://bitwarden.com/help/machine-accounts/)
describes these permissions but also notes a CLI write-support caveat; SDK
writes and the actual account permissions still require live verification.

The helper asks for the write token at a hidden prompt on every run, so it
needs a terminal. It never uses `BWS_ACCESS_TOKEN` from the environment or
`.env`: that is the read token.

```bash
export BWS_PROJECT_ID=00000000-0000-0000-0000-000000000000
.venv/bin/python scripts/push-secrets-manager.py
```

Replace the example project UUID with the project ID, and set
`BWS_PROJECT_ID_AGENTS` too once that project exists. The SDK must be installed
from the repository requirements first. The helper creates missing keys, skips
equal values, reports every differing or ambiguous key as an error, and
continues processing other keys. A collision makes the exit status nonzero.
After reviewing collisions, repeat with `--force` to update differing values.
Updates preserve project memberships and affect every project sharing that
secret. No secret values are placed in command arguments or printed by the
helper. `--only KEY` may be repeated to limit the push.
The equivalent all-key Make entrypoints are `make bws-push` and
`make bws-push-force`; use the script directly when selecting keys.

To store one secret without writing it to `.env`, such as
`CERT_GET_PUT_DNS_TOKEN`, run `make bws-push BWS_PROMPT=<cataloged key>` in a
terminal (from the toolbox, `scripts/toolbox make bws-push BWS_PROMPT=…`). It
asks for the value at a hidden prompt, then for the write token. It refuses an
empty value, a value with spaces or line breaks, and, for the certificates' DNS
token, a 37-hex global API key. It creates the key in its catalog project or
updates it, prints only the outcome and the key name, and a second run with the
same value reports it unchanged.

### Read-only retrieval

Grant a separate runtime machine account **Can read** on each configured project and provide
its token through a protected runtime input, never Git. On the agent hosts that
account is `grumpylab-agents-read`, which reads `grumpyLab-agents` only. On
the operator's workstation the stored token may instead come from
`grumpylab-bootstrap`, and then it can write: that is the
[accepted risk](#access-and-integration-prerequisites), which also covers a
token in `.env`. An installation that takes it records so in its private
records, with the ticket that ends it. With shell tracing disabled, for example:

```bash
set +x
read -rs BWS_ACCESS_TOKEN
export BWS_ACCESS_TOKEN
export BWS_PROJECT_ID=00000000-0000-0000-0000-000000000000
.venv/bin/python scripts/secrets-manager-env.py \
  --only CLOUDFLARE_TOKEN -- \
  .venv/bin/octodns-sync --config-file services/dns/config.yaml
unset BWS_ACCESS_TOKEN
```

Replace the example UUID. The helper resolves exact, case-sensitive keys only
in the [configured projects](#two-projects). Duplicate, missing, or empty requested keys fail.
Nonempty direct environment values take precedence over `.env`, which takes
precedence over Secrets Manager. `--only` restricts retrieval to the selected
workflow; without it all catalog keys are required. The helper runs the
requested command as a child with the resolved values in its environment;
the token is inherited too, so run trusted commands only. The OctoDNS wrapper
and root Makefile preserve nonempty inherited operator values over `.env`
assignments.

To populate missing entries in the protected local file instead, use the same
selection with `--write-env .env` and omit the command. Existing populated file
values are not overwritten. Make and the OctoDNS wrapper load assignments as
literal values, without executing shell substitutions or expanding dollar
expressions. Use single-line assignments and shell quoting for spaces and
special characters; shell interpolation is not supported.

### Runtime retrieval

Make targets and the Proxmox tools fetch a secret when they need it, so `.env` can hold settings and the read token only. **A value in the environment or in `.env` always wins**; only a catalog key that is in neither is fetched, with `BWS_ACCESS_TOKEN`, from the project the [catalog](#two-projects) names. Values stay in memory: nothing is written to `.env` or to disk. Without a token (or, on an agent host, a set that holds the key), or for a key that is not in the catalog, the command stops and names the key.

- **Proxmox tokens** (`*_TOKEN_SECRET_*`): `proxmox_config.token_secret()` fetches the one token a tool asks for. This covers `pve-read`, the template and sandbox targets, `pve-host-key`, `scripts/private-tf` and `scripts/sandbox-host-tf`. Their targets declare the tokens' names as prefixes (`TEMPLATE_BUILDER_TOKEN_SECRET_*`), which pass what the file holds and are never fetched, and `BWS_ACCESS_TOKEN`, so the tool can fetch the rest. A prefix is a whole family's name up to `_SECRET` or `_SECRET_`, so it can't take in another family's names.
- **Everything else:** each target names what it needs in the `Makefile` (`target: private export GRUMPYLAB_SECRETS = KEY ...`), and [`scripts/operator_env.py`](../scripts/operator_env.py), which every recipe line runs through, fetches the missing ones first. `KEY@FILEVAR` means only when the file in `FILEVAR` is missing: `ansible-keys-prepare` fetches `ANSIBLE_PRIVATE_KEY_B64` only to write a key file that isn't there.
- **A recipe gets nothing else from the file** (grumpyLab-config-private#341): only what its target declares, and the settings that `SETTINGS` in `scripts/operator_env.py` lists (addresses, names, paths, public keys). The read token, too, serves the fetch and is passed on only to a target that declares it. The caller's own environment is passed as it is, and the toolbox container has no value from the file. A caller can't widen what a target gets: the `Makefile` clears `GRUMPYLAB_SECRETS` and `GRUMPYLAB_ENV_ALL` from the environment and the command line, and only the targets' own declarations set them. A target that stops with a value "not set" that the file holds needs that name declared, or, if it is no secret, added to `SETTINGS`.
- **Each recipe line fetches on its own,** and there is no cache, so a fetched value never outlives the command. A target with several lines logs in to Bitwarden once per line, and only while `.env` lacks the value.
- **On an agent host** the agents project's secrets are already in memory: the `agent_host` role's fetch writes them to `/run/grumpylab-agent/secrets`. A key that neither the environment nor `.env` holds comes from that set before Secrets Manager, so the order is: environment, `.env`, the fetched set, Secrets Manager. The agent SSH tools (`scripts/agent-ssh`, the sandbox tools) take `agent-ro.key` and `agent-rw.key` from the set when the checkout's `secrets/runtime` has neither. The toolbox mounts the set's folder read-only, so each daily replacement shows without a recreate. A set whose token has expired, or that lacks a key a command needs, stops it with the key's name and `python3 scripts/agent_secrets.py status`, which shows the set's state and never a value. The operator's machine has no set, and nothing changes there. The code is [`scripts/agent_secrets.py`](../scripts/agent_secrets.py).
- **Not covered:** make 3.81, macOS's own, has no `private`, so outside the toolbox no target can declare, and every recipe gets the whole file, as before. That is the one use of `GRUMPYLAB_ENV_ALL`, which only the `Makefile` sets, and only there.
- **`scripts/octodns`** declares its own secrets, whoever calls it: `CLOUDFLARE_TOKEN`, and `INTERNAL_DNS_KEY_SECRET` when `services/dns/config.yaml` reads it (`env/INTERNAL_DNS_KEY_SECRET`, for the RFC2136 provider). Each is fetched when missing, as for the `dns-*` targets.

The code is [`scripts/secrets_runtime.py`](../scripts/secrets_runtime.py). A new target that needs a secret declares it in the `Makefile`, and a test checks every declared name against the catalog.

**Checking that `.env` needs only settings and the read token** (core#118): `make secrets-check`, the operator's, in a terminal. For every key a target declares, it prints the first source that holds it, in the order above (environment, `.env`, the fetched set, Secrets Manager), and the targets that declare it. It then lists the names in `.env` that are neither settings nor the read token.
- It never prints a value, a length or a hash.
- It asks Secrets Manager only which keys exist, from the list of secrets, which holds no values.
- The proof holds when it ends with "every declared secret resolves without .env": then no key comes from `.env`, none is missing, and no other name is left in the file.
- Without a terminal, as when an agent runs it, it refuses and reads nothing, because it reads `.env`.
- The code is [`scripts/secrets_check.py`](../scripts/secrets_check.py).

### Lookup mapping

One secret per value, named after its environment variable ([rule](../docs/access-specification.md#secrets-manager-integration)). For example:

| Workflow | Secrets Manager key | Consumer environment variable |
|---|---|---|
| Public DNS | `CLOUDFLARE_TOKEN` | `CLOUDFLARE_TOKEN` |
| OPNsense | `OPNSENSE_API_KEY`, `OPNSENSE_API_SECRET` | Same names |
| Ansible SSH | `ANSIBLE_PRIVATE_KEY_B64` | `ANSIBLE_PRIVATE_KEY_B64` |
| Internal DNS, when enabled | `INTERNAL_DNS_KEY_SECRET` | `INTERNAL_DNS_KEY_SECRET` |
| Argo CD / Rundeck, when enabled | `ARGOCD_AUTH_TOKEN`, `RD_TOKEN` | Same names |
| Agent access, when enabled | `AGENT_RO_SSH_PRIVATE_KEY_B64`, `AGENT_RW_SSH_PRIVATE_KEY_B64`, `AGENT_RO_TOKEN_SECRET_<NODE>`, `SANDBOX_TOKEN_SECRET` | Same names |
| Templates and sandbox host, when enabled | `TEMPLATE_BUILDER_TOKEN_SECRET_NODE01`, `SANDBOX_OPERATOR_TOKEN_SECRET_NODE01`, `TERRAFORM_TOKEN_SECRET_NODE01` | Same names |
| Tier 1 Proxmox reads (`scripts/pve-read`) | `AGENT_RO_TOKEN_SECRET_NODE01`, `AGENT_RO_TOKEN_SECRET_NODE02`, `AGENT_RO_TOKEN_SECRET_NODE03` | Same names |
| SSH host-key reads (`scripts/pve-host-key`) | `HOST_KEY_READER_TOKEN_SECRET_NODE01`, `HOST_KEY_READER_TOKEN_SECRET_NODE02`, `HOST_KEY_READER_TOKEN_SECRET_NODE03` | Same names |

Per-node and per-host names follow the [naming rule](../docs/access-specification.md#per-node-variable-names). Non-secret values such as endpoints and public keys can remain in configuration. Add only credentials needed by the selected workflow; retain the Ansible public key and key-file configuration required by the existing [SSH key handling policy](#ansible-ssh-key-handling-policy).

Agent keys are used only by agent workflows; retrieve them with `--only`, since
retrieval without `--only` requires every catalog key to exist.

**Precedence:** Make recipes and `scripts/octodns` load the root `.env`
without evaluating it. Nonempty inherited values take precedence over file
values; empty values and known placeholders do not override populated values.
Set `GRUMPYLAB_ENV_FILE` to select an alternate file. A git worktree under
`.claude/worktrees/` has no `.env` of its own, so its Make recipes load the main
checkout's `.env`; a worktree's own `.env`
still wins. The agent key paths (`AGENT_RO_SSH_PRIVATE_KEY_FILE`,
`AGENT_RW_SSH_PRIVATE_KEY_FILE`) and the default `GRUMPYLAB_KEY_DIR` (the
Ansible automation key) always use the main checkout's `secrets/runtime`, even
when the worktree has a folder of that name; `make ansible-keys-prepare` writes
missing key files there. The rule is in `scripts/checkout_paths.py`. Running `scripts/octodns` directly, outside Make, still reads
`./.env` only. Use the retrieval helper
for catalog-scoped project lookup and missing-key checks; direct `bws run` is
not integrated into those checks.

### Changing `.env`

Changes to the root `.env` reach the operator as a script, never as hand-edit instructions: it backs up `.env` first (mode `0600`), prints names only, prompts with hidden input for tokens, and is safe to re-run. The rule is in the [access specification](../docs/access-specification.md#secrets-manager-integration).

The recurring cases use the reviewed tool `scripts/env-set` (`make env-set ENV_SET_ARGS='...'`), which follows that rule: it backs up `.env` (`.env.bak-<time>`, mode `0600`, in the key folder's `env-backups/`, never beside `.env`) before every write, writes atomically at `0600`, prints names and a status only, prompts for the read token with hidden input unless one is in the environment (Enter keeps the one in `.env`), lets every push ask for the write token, and is safe to re-run. `--dry-run` reports what would change and writes nothing.

| Case | Command (`ENV_SET_ARGS`) |
|---|---|
| Store new Proxmox token secrets from `secrets/runtime/proxmox-tokens/<node>-<identity>.json` (the key is the file's `secret_env`), push them, then delete the files | `from-token --identity agent-ro node01 node02 node03 --push --delete-files` |
| Rename keys (a map file holds `OLD: NEW` YAML or `OLD=NEW` lines; `--keep-old` copies instead) | `rename OLD=NEW ...` or `rename --map map.yaml` |
| Fill missing or empty keys from Secrets Manager, from [either project](#two-projects) (never overwrites; read-only token is enough) | `fill KEY ...` or `fill --all` |
| Remove keys the repository no longer uses (refuses a key that `.env.example` or the catalog still lists; does not change Secrets Manager) | `remove KEY ...` |
| Push named keys to Secrets Manager, each to [its own project](#two-projects) (asks for the write token) | `push KEY ... [--force]` |
| Create the TSIG key for RFC2136 DNS updates and push its secret (asks for the write token) | `tsig-key [--name NAME] [--replace]` |
| Renew the agents' SSH keys: create new ones, put them in use and push them, or go back (`switch` and `back` ask for the write token) | `agent-keys new`, `agent-keys switch`, `agent-keys back` |
| Store a new operations-read token as `BWS_ACCESS_TOKEN`: typed in at a hidden prompt, stored only if it fetches every catalog key. Then revoke the old token in Bitwarden and run `make bootstrap-recreate` | `read-token` |

Token files are deleted only after a successful push.

`tsig-key` generates an `hmac-sha256` key and sets `INTERNAL_DNS_KEY_NAME` (default `grumpylab-update`), `INTERNAL_DNS_KEY_SECRET` and `INTERNAL_DNS_KEY_ALGORITHM`. Only the secret goes to Secrets Manager; the name and algorithm are plain settings and stay in `.env`.

- A secret already in `.env` is kept and pushed, never regenerated, so after a failed push run the same command again.
- `--replace` generates a new key and overwrites the old one in both places ([key rotation](../docs/runbooks/converge-dns-server.md#6-rotate-the-rfc2136-key)). If its push fails, run `push INTERNAL_DNS_KEY_SECRET --force`; repeating `--replace` generates yet another key.
- If the push reports a collision, Secrets Manager already holds a different key and is left unchanged. To keep the new key, run `push INTERNAL_DNS_KEY_SECRET --force`. To keep the old one, run `rename INTERNAL_DNS_KEY_SECRET=INTERNAL_DNS_KEY_SECRET_UNUSED`, then `fill INTERNAL_DNS_KEY_SECRET`.

A one-off script is still acceptable for a change the tool does not cover, under the same rule.

### Access and integration prerequisites

1. Create a Secrets Manager project and a machine account with access limited to required secrets. Use read-only access for retrieval; use a separately controlled write-capable identity only if automated population is required.
2. Supply the machine token as `BWS_ACCESS_TOKEN`, either injected at runtime or, as a tactical risk-accepted measure, in the root `.env` (mode `0600`); a runtime value takes precedence. Never put it in command arguments, logs, or Git. Define rotation, revocation, and recovery procedures.

   A stored token with write access is a risk an installation may accept; it records the conditions in its own private records.
3. Use the catalog to select workflow keys and fail closed on missing or duplicate values.
4. Validate permissions, token rotation, and offline recovery. The [Podman role](../orchestration/ansible/roles/podman_bitwarden_secrets/README.md) retrieves project keys on the controller using `bws`.

## Ansible SSH key handling policy

Moved to the [access specification](../docs/access-specification.md#ssh-key-handling).

### Required runtime variables

- `GRUMPYLAB_KEY_DIR`
- `ANSIBLE_PRIVATE_KEY_FILE`
- `ANSIBLE_PRIVATE_KEY_B64` (if no file is pre-provisioned)
- `ANSIBLE_PUBLIC_KEY` (optional: otherwise derived from the private key)
- `ANSIBLE_PUBLIC_KEY_FILE`
- `TEMPLATE_SSHKEY`
- `TF_VAR_ssh_public_key` (optional: otherwise the public key above)

### Operator flow

At the first bootstrap, when no key exists anywhere, make one and store it:

```bash
scripts/toolbox make env-set ENV_SET_ARGS='--dry-run ansible-key'
scripts/toolbox make env-set ENV_SET_ARGS=ansible-key
```

It asks for the Bitwarden write token at a hidden prompt. It first looks for
either half of a key in the key folder, the environment, `.env` and every
project that the read token can see, and never replaces one. When it finds none,
it says where it looked and asks for the word `new`. A key in a project that the
read token can't see doesn't show there. Before anything is stored, the write
token looks as well, and when it sees another key, the one just made is removed.
Until it is stored, a new key waits as `ansible-automation.key.new`, which nothing
uses. A file of that name that was there before is never removed.

With a key that exists already, run `make ansible-keys-prepare` first, which
writes its files, and then the command above: it only stores what isn't stored
yet, such as the public half. When it finds two keys that differ, it stores
nothing. Find out which one the hosts accept before changing either.

After that, supply the private key directly or resolve `ANSIBLE_PRIVATE_KEY_B64` with the
read-only helper, then run `make ansible-keys-prepare` and `make ansible-keys-check`.
Run the selected Ansible or template workflow with those prepared key files.

