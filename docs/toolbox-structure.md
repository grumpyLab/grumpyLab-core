# Toolbox structure

**Kind:** specification  
**Audience:** Operators, agents and contributors who change the toolbox or what runs in it  
**Last updated:** 2026-12-21  
**Status:** Proposed. The certificate store's place is the operator's to decide ([below](#first-case-the-certificate-store))  
**Scope:** The operator's toolbox container: where each thing in it lives, who owns it, what survives a recreate, the rule for placing new things, the settings that move a location, and the checks for break-glass, repair and cleanup  
**Normative:** Yes: the RFC 2119 and RFC 8174 keywords, in capitals, state what is required

The toolbox is the container that every repository command runs in ([technical specification](./technical-specification.md#the-core-and-a-configuration)). It is built from `services/containers/bootstrap/podman-compose/` and entered with `scripts/toolbox`. This document says where things are in it, so that bootstrap, repair and later changes find them in one predictable place.

## The layout

The container runs as `root`, so `HOME` is `/root`. Its working directory is `/workspace/grumpyLab`. `GRUMPYLAB_TOOLBOX=1` tells Make and the scripts to use the image's Python; there is no venv.

```text
/
├── usr/local/bin/                    IMAGE   pinned tools: terraform, argocd, gitleaks, bws; pip's ansible, ansible-lint, certbot
├── usr/local/lib/python3.13/         IMAGE   pip packages from requirements.txt
├── workspace/
│   ├── grumpyLab/                    BIND    the core checkout, rw (worktrees under .claude/worktrees/)
│   │   ├── secrets/runtime/                  gitignored: key files (GRUMPYLAB_KEY_DIR)
│   │   └── orchestration/ansible/collections/  gitignored: collections that make installs
│   └── config/                       BIND    the configuration checkout, rw
├── root/                             VOLUME  grumpylab-bootstrap-home: tools' own caches and state
│   ├── .ansible/                             Ansible's temporary files and user collections
│   └── .terraform.d/                         Terraform's plugin cache and CLI state
├── run/grumpylab-agent/              BIND    ro: an agent host's fetched secrets; elsewhere an empty stand-in
└── (everything else)                 LAYER   the container's own file system
```

| Path | Kind | Owner (where it is defined) | Purpose | After `make bootstrap-recreate` |
|---|---|---|---|---|
| `/usr/local/bin`, `/usr/local/lib/python3.13` | image | `Containerfile`, `requirements.txt` | Pinned tools and Python packages | rebuilt from the same pins |
| `/workspace/grumpyLab` | bind, rw | `compose.yaml` (the core checkout) | The core, its worktrees, and the gitignored files that recipes write | host files, kept |
| `/workspace/config` | bind, rw | `compose.yaml` (`GRUMPYLAB_CONFIG_HOST_DIR`) | The configuration | host files, kept |
| `/root` | named volume | `compose.yaml` (`grumpylab-bootstrap-home`) | The tools' own caches and state in their usual places | **kept**: `--force-recreate` keeps volumes |
| `/run/grumpylab-agent` | bind, ro | `compose.yaml` (`GRUMPYLAB_AGENT_SECRETS_ROOT`) | An agent host's fetched secrets (`scripts/agent_secrets.py`); elsewhere the empty `no-agent-secrets/` | host files, kept |
| the rest (`/var`, `/opt`, `/srv`, `/tmp`, `/etc`) | container layer | — | Nothing of grumpyLab's, except what a decision record places there | **thrown away** |

`scripts/toolbox` adds no mount. It runs `podman exec` in the checkout's folder, translates a host `GRUMPYLAB_CONFIG_DIR` into one of the two binds, and forwards a few variables by name, never by value. Secret values reach a run only through `scripts/operator_env.py`, which takes only the keys that a target declares ([secrets](./access-specification.md#secrets-manager-integration)).

The folder `/run/grumpylab-agent` exists in **every** toolbox. Only the fetched set inside it (`$GRUMPYLAB_AGENT_SECRETS`, default `/run/grumpylab-agent/secrets`) or that set's status file marks an agent host.

## Where new things go

A change that adds, moves or removes anything in the toolbox:

1. **Tools** and their dependencies **MUST** be built into the image, pinned in `Containerfile` or `requirements.txt`. Nothing is installed into a running container.
2. **Files for a repository**, and files a recipe makes from one, **MUST** live in a bind, under the checkout they belong to. Generated files there **MUST** be gitignored.
3. **A tool's own caches and state** **MUST** stay in the tool's usual place under `/root`. grumpyLab does not move or configure them, unless a setting below says otherwise.
4. **grumpyLab's own state** in the toolbox **MUST** be at a location that has a setting in [the settings](#settings-that-move-a-location), with one default. It **MUST NOT** be created directly under `/`, `/etc`, `/var` or `/opt`, unless a decision record names that path. The certificate store is the [first case](#first-case-the-certificate-store).
5. **Secret values** **MUST NOT** be written into the container layer or `/root`, except for the length of one run, in a private folder that the run removes also after a failure. Keys at rest go only where a decision record places them.
6. **A new mount** **MUST** be added in `compose.yaml` and to the table above in the same change, with its host side, mode, owner and what a recreate does to it.
7. **Every location** in the table **MUST** have its checks in [break-glass, repair and cleanup](#break-glass-repair-and-cleanup).

## Settings that move a location

Each setting has one default, and this table is where it is documented. Other documents link here and don't repeat the default.

| Setting | Default | Moves | Read by |
|---|---|---|---|
| `GRUMPYLAB_CONFIG_HOST_DIR` | the core checkout | The host folder behind `/workspace/config`, set when the toolbox is created | `compose.yaml` |
| `GRUMPYLAB_CONFIG_DIR` | the core checkout | The configuration that a command uses: a host path under one of the two binds | `scripts/toolbox`, `scripts/checkout_paths.py` |
| `GRUMPYLAB_AGENT_SECRETS_ROOT` | `/run/grumpylab-agent` | The agent host's folder of fetched secrets, mounted at the same path | `compose.yaml`, `scripts/toolbox` |
| `GRUMPYLAB_AGENT_SECRETS` | `/run/grumpylab-agent/secrets` | The fetched set itself | `scripts/agent_secrets.py` |
| `GRUMPYLAB_KEY_DIR` | `secrets/runtime` in the main checkout | The key files: Ansible's key, and the agents' keys | `scripts/operator_env.py`, `scripts/checkout_paths.py` |
| `GRUMPYLAB_TOOLBOX_CONTAINER`, `GRUMPYLAB_TOOLBOX_IMAGE` | `grumpylab-bootstrap-toolbox`, `localhost/grumpylab-bootstrap-toolbox:latest` | Which container and image `scripts/toolbox` uses | `scripts/toolbox` |
| `collections_path` | `orchestration/ansible/collections` first | Where make installs collections | `orchestration/ansible/ansible.cfg` |
| `BUNDLE_DIR` | `recovery-bundles` | Where `make recovery-bundles` writes | `Makefile` |
| `CERTIFICATES_STORE` | **to be decided** | The bootstrap certificate store | [First case](#first-case-the-certificate-store) |

## Break-glass, repair and cleanup

These are run from the host with `scripts/toolbox`. Except where marked, they only read.

| Area | Look | Repair or clean up |
|---|---|---|
| The image | `scripts/toolbox sh -c 'terraform version; ansible --version; certbot --version'` | `make bootstrap-recreate` rebuilds from the pins; `scripts/toolbox` warns when the running image is older |
| The binds | `podman inspect --format '{{range .Mounts}}{{.Source}} -> {{.Destination}} {{.Mode}}{{println}}{{end}}' grumpylab-bootstrap-toolbox` (on the host) | Recreate with the right `GRUMPYLAB_CONFIG_HOST_DIR` |
| Gitignored files in the checkouts | `git -C <checkout> status --ignored --short` (on the host) | Delete by hand. `secrets/runtime` holds keys: delete only what you can fetch again |
| The home volume | `scripts/toolbox ls -la /root` | `podman volume rm grumpylab-bootstrap-home` after stopping the toolbox (**changes**: clears every tool's cache and state) |
| Agent host's set | `scripts/toolbox python3 scripts/agent_secrets.py status` (names and dates, never a value) | The agent host's own service; see its runbook |
| The container layer | `scripts/toolbox ls -la /var/lib /opt` | `make bootstrap-recreate` (**changes**) |

## First case: the certificate store

`make certificates-bootstrap` ([core#262](https://github.com/grumpyLab/grumpyLab-core/issues/262)) keeps keys, certificates and the ACME account key in a store, one folder per CA environment (`<store>/staging`, `<store>/production`). The technical specification, as merged, puts it at `/var/lib/grumpylab/certificates` in the container layer. That breaks rule 4. **Where it goes is the operator's decision. Nothing is chosen here.**

Whatever is chosen:
- The setting is `CERTIFICATES_STORE`, a Make variable with one default, documented in the settings table above.
- The target passes it to the playbook. The playbook sets the collection's `cert_get_put_state_dir` from it, and `put` picks up from there by default.
- The runbook names only the setting.
- One read-only target, `make certificates-store`, prints the path, the environments, and each certificate's names and dates, never a key.

| | **A. Home volume** | **B. Container layer** | **C. A volume of its own** | **D. Beside the key files** |
|---|---|---|---|---|
| Default | `/root/grumpylab/certificates` | `/opt/grumpylab/certificates` | volume `grumpylab-certificates` at `/root/grumpylab/certificates` | `secrets/runtime/certificates` in the main checkout |
| Found by hand | `scripts/toolbox ls ~/grumpylab/certificates` | `scripts/toolbox ls /opt/grumpylab/certificates` | as A, plus `podman volume inspect` | on the host, in the checkout |
| After a recreate | kept | **gone**: what is due is requested again | kept | kept |
| Cleanup | `rm -rf ~/grumpylab/certificates`, or remove the home volume | a recreate | `podman volume rm grumpylab-certificates`, which removes nothing else | delete the folder on the host |
| Against | Keys at rest under `/root`, where `ansible-keys-prepare` refuses key folders today, for no written reason. The merged texts say a recreate discards the store | A path under `/`. Keys gone after every recreate, inside the CA's limit of 5 per week | One more volume to know | Keys in a host folder inside a checkout, gitignored. The decision record rejected a host folder as not portable |
| What else changes | The mount refusal checks for binds instead | Nothing more | A volume in `compose.yaml`, and the refusal as in A | The refusal allows `secrets/runtime`, and `make check`'s secret scan keeps covering it |

**Recommendation (the operator decides): A.** `/root` is where the toolbox already keeps state, and `~` is where anyone looks first. It isn't in a repository. It avoids requesting again after a recreate, which fits "toolbox recreate should not request certs". It reverses one stated consequence ("a recreate discards it"), so the decision record and the merged texts have to say so. The undocumented refusal of key folders under the home has to get its reason, or be lifted for this store. If the store must go with every recreate, take B.

Commands for A, with the default path (`certbot` and `openssl` are in the image):

```bash
scripts/toolbox ls -la /root/grumpylab/certificates /root/grumpylab/certificates/production/live
scripts/toolbox certbot certificates --config-dir /root/grumpylab/certificates/production \
  --work-dir /tmp/certbot --logs-dir /tmp/certbot
scripts/toolbox openssl x509 -in /root/grumpylab/certificates/production/live/<name>/cert.pem -noout -subject -dates
scripts/toolbox find /root/grumpylab/certificates -maxdepth 1 -name 'credentials.*'   # must print nothing
scripts/toolbox sh -c 'test -e /root/grumpylab/certificates && echo "still there" || echo empty'
```

Certbot writes absolute paths into a store. A store moved to another path is refused (`cert_get_put`'s check), and its certificates are requested again.

### What the local runner relies on

`make certificates-bootstrap` runs the `cert_get_put` collection's `get` role with its local runner: certbot runs in the toolbox itself, not in a container of its own. A change to the collection or to the target **MUST** keep these, and a reviewer checks them against the rules above:

| What | Where, in the toolbox | Rule | After the run |
|---|---|---|---|
| certbot and its DNS plugin | `/usr/local/bin/certbot`, from `requirements.txt` (`cert_get_put_certbot_command`, default `certbot`) | 1 | in the image |
| The store's parent | `cert_get_put_state_dir`, set only from `CERTIFICATES_STORE`; the collection has no toolbox path of its own | 4 | kept, by the chosen option |
| The store | `<state dir>/<staging or production>`, certbot's `--config-dir`; its renewal files name this absolute path | 4 | kept, by the chosen option |
| The run's credentials folder | `<state dir>/credentials.<random>`, mode 0700, files 0600: the DNS credentials and, for a CA that binds accounts, certbot's account settings. The ACME account key itself is in the store | 5 | removed by the role, also after a failure; a run killed before that leaves it, and the target's first play removes any `credentials.*` |
| certbot's work and logs dirs | `<credentials folder>/work`, `<credentials folder>/logs` (`--work-dir`, `--logs-dir`) | 5 | removed with the credentials folder |
| certbot's default dirs | `/etc/letsencrypt`, `/var/lib/letsencrypt`, `/var/log/letsencrypt` | — | not used: all three are given on the command line |
| The DNS token | `CERT_GET_PUT_DNS_TOKEN`, from `scripts/operator_env.py` for that target only | 5 | in the run's environment and its credentials folder only |
| The timer | — | — | refused with the local runner |

Because the logs go with the credentials, a failed run's certbot log file is not kept. The role prints certbot's output when it fails, with every credential value removed: that is the record to read.

## Follow-ups

These existing things break the rules above. Nothing moves in the change that adds this document.

- **The certificate store's fixed path:** `/var/lib/grumpylab/certificates`, in the [technical specification](./technical-specification.md#bootstrap-from-the-toolbox), the runbook [Issue certificates from the toolbox](./runbooks/issue-bootstrap-certificates.md), and the installation's decision record. It breaks rule 4 until the operator decides ([core#262](https://github.com/grumpyLab/grumpyLab-core/issues/262)).
- **The home refusal for key folders:** `ansible-keys-prepare` refuses a key folder under `$HOME` or `/root`, and no document says why. Rule 5 needs its reason written down, or the refusal changed.
- **Settings documented in several places:** `.env.example`, Makefile comments and the specifications each describe some of the settings above. They are to link here instead of repeating the defaults.
- **The agent mark:** the technical specification's "Bootstrap from the toolbox" says the agent host is recognized by `/run/grumpylab-agent`, which every toolbox has. The fixed check is on the #262 branch; the text is to follow it.
- **Links:** the access specification names the toolbox's store, without a path, in its secrets table. It is to link here once its current writer is done. The specifications table in `AGENTS.md` is to list this document.
