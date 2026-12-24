# Toolbox structure

**Kind:** specification  
**Audience:** Operators, agents and contributors who change the toolbox or what runs in it  
**Last updated:** 2026-12-24  
**Status:** Proposed. The certificate store's place is decided ([below](#first-case-the-certificate-store))  
**Scope:** The operator's toolbox container: where each thing in it lives, who owns it, what survives a recreate, the rule for placing new things, the settings that move a location, and the checks for break-glass, repair and cleanup  
**Normative:** Yes: the RFC 2119 and RFC 8174 keywords, in capitals, state what is required

The toolbox is the container that every repository command runs in ([technical specification](./technical-specification.md#the-core-and-a-configuration)). It is built from `services/containers/bootstrap/podman-compose/` and entered with `scripts/toolbox`. This document says where things are in it, so that bootstrap, repair and later changes find them in one predictable place. Every bootstrap command runs in it ([the rule](./technical-specification.md#operator-toolbox-prerequisites)), so what bootstrap needs **MUST** be in the image, in a mount listed below, or made by a recipe at a place listed below.

## Two checkouts, two mounts

The toolbox mounts two checkouts. Each folder in them has a host path and a toolbox path, and both name **the same folder**:

| Checkout | On the host | In the toolbox | What it holds |
|---|---|---|---|
| The core | `<core checkout>` | `/workspace/grumpyLab` | Code, `Makefile`, tests, specifications. Public, and the same for every installation |
| The configuration | `<configuration checkout>` | `/workspace/config` | Hosts, inventory, decision records, `.env`, and the key folder. Private to one installation |

**The key folder** is `<configuration checkout>/secrets/runtime`, in the configuration's main checkout. In the toolbox it is `/workspace/config/secrets/runtime`. It holds the installation's keys: Ansible's key, the agents' keys, and the certificate store. It is gitignored, and agents never open it. Everywhere in this document, "the key folder" means this folder, the configuration's, never the core's. The core has a gitignored folder of the same name, used only when no configuration is given ([core#288](https://github.com/grumpyLab/grumpyLab-core/issues/288) asks whether to retire it).

Every command below says where it runs, and uses the path that matches:
- **on the host**: `<configuration checkout>/…`;
- **in the toolbox** (`scripts/toolbox …`, run from the core's checkout on the host): `/workspace/config/…`.

## The layout

The container runs as `root`, so `HOME` is `/root`. Its working directory is `/workspace/grumpyLab`. `GRUMPYLAB_TOOLBOX=1` tells Make and the scripts to use the image's Python; there is no venv.

```text
/
├── usr/local/bin/                    IMAGE   pinned tools: terraform, argocd, kustomize, gitleaks, bws; pip's ansible, ansible-lint, certbot
├── usr/bin/                          IMAGE   Debian packages: git, make, ssh, curl, jq, rsync, dig, ldapsearch; and gh, pinned, from its own release
├── usr/local/lib/python3.13/         IMAGE   pip packages from requirements.txt
├── workspace/
│   ├── grumpyLab/                    BIND    the core checkout, rw (worktrees under .claude/worktrees/)
│   │   └── orchestration/ansible/collections/  gitignored: collections that make installs
│   └── config/                       BIND    the configuration checkout, rw
│       └── secrets/runtime/                  gitignored: the key folder (GRUMPYLAB_KEY_DIR)
│           └── certificates/                 the certificate store (CERTIFICATES_STORE)
├── root/                             VOLUME  podman-compose_grumpylab-bootstrap-home: tools' own caches and state
│   ├── .ansible/                             Ansible's temporary files; make installs no collection here
│   └── .terraform.d/                         Terraform's plugin cache and CLI state
├── run/grumpylab-agent/              BIND    ro: an agent host's fetched secrets; elsewhere an empty stand-in
└── (everything else)                 LAYER   the container's own file system
```

| Path | Kind | Owner (where it is defined) | Purpose | After `make bootstrap-recreate` |
|---|---|---|---|---|
| `/usr/local/bin`, `/usr/local/lib/python3.13`, `/usr/bin` | image | `Containerfile`, `requirements.txt` | Pinned tools and Python packages; Debian packages | rebuilt: the same pins, and what Debian has that day |
| `/workspace/grumpyLab` | bind, rw | `compose.yaml` (the core checkout) | The core, its worktrees, and the gitignored files that recipes write | host files, kept |
| `/workspace/config` | bind, rw | `compose.yaml` (`GRUMPYLAB_CONFIG_HOST_DIR`) | The configuration | host files, kept |
| `/root` | named volume | `compose.yaml` (`grumpylab-bootstrap-home`, which Podman names `podman-compose_grumpylab-bootstrap-home` after the compose folder) | The tools' own caches and state in their usual places | **kept**: `--force-recreate` keeps volumes |
| `/run/grumpylab-agent` | bind, ro | `compose.yaml` (`GRUMPYLAB_AGENT_SECRETS_ROOT`) | An agent host's fetched secrets (`scripts/agent_secrets.py`); elsewhere the empty `no-agent-secrets/` | host files, kept |
| the rest (`/var`, `/opt`, `/srv`, `/tmp`, `/etc`) | container layer | — | Nothing of grumpyLab's, except what a decision record places there | **thrown away** |

`scripts/toolbox` adds no mount. It runs `podman exec` in the checkout's folder, translates a host `GRUMPYLAB_CONFIG_DIR` into one of the two binds, and forwards a few variables by name, never by value. Secret values reach a run only through `scripts/operator_env.py`, which takes only the keys that a target declares ([secrets](./access-specification.md#secrets-manager-integration)).

**What `scripts/toolbox` does on each run:**

- It runs the command in the checkout the script belongs to. In a worktree under `.claude/worktrees/`, that is the worktree, so `make check` there validates its branch. A worktree's `.git` file names its Git folder by host path, so the script makes that path resolve in the container; the link is in the container layer and comes back on the next run after a recreate.
- It forwards only `BWS_ACCESS_TOKEN`, `BWS_PROJECT_ID`, `BWS_PROJECT_ID_AGENTS` and `ANSIBLE_LIMIT` from the caller's environment.
- It warns when the container is on an older image than the newest one built.
- **On macOS it checks the clock.** Podman's machine falls behind while the Mac sleeps, and then GitHub refuses App tokens, make warns about clock skew, and tests that compare file times fail. Past 5 seconds, it asks chrony in the machine to step the clock, and if that doesn't help, sets it from the Mac's. chrony answers "200 OK" and changes nothing when it reaches no source. If both fail, the run stops with the offset and the command. `GRUMPYLAB_TOOLBOX_SKIP_CLOCK=1` skips the check.

The folder `/run/grumpylab-agent` exists in **every** toolbox. Only the fetched set inside it (`$GRUMPYLAB_AGENT_SECRETS`, default `/run/grumpylab-agent/secrets`) or that set's status file marks an agent host.

## Where new things go

A change that adds, moves or removes anything in the toolbox:

1. **Tools** and their dependencies **MUST** be built into the image, pinned in `Containerfile` or `requirements.txt`. No tool is installed into a running container. Ansible collections are not tools here: make installs them from their pins into the checkout's gitignored `orchestration/ansible/collections`, under rule 2, and never into `/root/.ansible/collections`, which is on Ansible's search path only.
2. **Files for a repository**, and files a recipe makes from one, **MUST** live in a bind, under the checkout they belong to. Generated files there **MUST** be gitignored.
3. **A tool's own caches and state** **MUST** stay in the tool's usual place under `/root`. grumpyLab does not move or configure them, unless a setting below says otherwise.
4. **grumpyLab's own state** in the toolbox **MUST** be at a location that has a setting in [the settings](#settings-that-move-a-location), with one default. It **MUST NOT** be created directly under `/`, `/etc`, `/var` or `/opt`, unless a decision record names that path. The certificate store is the [first case](#first-case-the-certificate-store).
5. **Secret values** **MUST NOT** be written into the container layer or `/root`, except for the length of one run, in a private folder that the run removes also after a failure. Keys at rest go only where a decision record places them: a setting alone is not enough. The certificate store is in the key folder, where keys at rest already go, and its decision record is revised to say so ([first case](#first-case-the-certificate-store)).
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
| `GRUMPYLAB_KEY_DIR` | the key folder: on the host `<configuration checkout>/secrets/runtime`, in the toolbox `/workspace/config/secrets/runtime` | The key files: Ansible's key, and the agents' keys | `scripts/operator_env.py`, `scripts/checkout_paths.py` |
| `GRUMPYLAB_TOOLBOX_CONTAINER`, `GRUMPYLAB_TOOLBOX_IMAGE` | `grumpylab-bootstrap-toolbox`, `localhost/grumpylab-bootstrap-toolbox:latest` | Which container and image `scripts/toolbox` uses | `scripts/toolbox` |
| `collections_path` | `orchestration/ansible/collections` first | Where make installs collections | `orchestration/ansible/ansible.cfg` |
| `BUNDLE_DIR` | `recovery-bundles` | Where `make recovery-bundles` writes | `Makefile` |
| `CERTIFICATES_STORE` | the key folder's `certificates`: on the host `<configuration checkout>/secrets/runtime/certificates`, in the toolbox `/workspace/config/secrets/runtime/certificates` | The bootstrap certificate store, the collection's `cert_get_put_state_dir` | `Makefile` ([first case](#first-case-the-certificate-store)) |

## Break-glass, repair and cleanup

A command with `scripts/toolbox` in it runs **in the toolbox**. Every other one runs directly **on the host**, and is marked so: Podman and the targets that build or create the toolbox are only there. The `make bootstrap-…` targets run from the core's checkout. Except where marked **changes**, the commands only read.

**With a configuration beside the core, always create or recreate the toolbox with `GRUMPYLAB_CONFIG_HOST_DIR=<configuration checkout>`**, as an absolute path. Without it, the core is mounted at `/workspace/config` in place of the configuration, and nothing says so until a later command refuses.

| Area | Look | Repair or clean up |
|---|---|---|
| The image | `scripts/toolbox sh -c 'terraform version; ansible --version; certbot --version'` | On the host: `GRUMPYLAB_CONFIG_HOST_DIR=<configuration checkout> make bootstrap-recreate` (**changes**: rebuilds from the pins). `scripts/toolbox` warns when the running image is older |
| The binds | On the host: `podman inspect --format '{{range .Mounts}}{{.Source}} -> {{.Destination}} rw={{.RW}}{{println}}{{end}}' grumpylab-bootstrap-toolbox`. `/workspace/config` must come from `<configuration checkout>` | On the host: `GRUMPYLAB_CONFIG_HOST_DIR=<configuration checkout> make bootstrap-recreate` (**changes**) |
| Gitignored files in the checkouts | On the host: `git -C <checkout> status --ignored --short` | On the host, by hand (**changes**). The key folder holds keys: delete only what you can fetch again |
| The home volume | `scripts/toolbox ls -la /root`. On the host: `podman volume ls` | All on the host, in this order (**changes**: clears every tool's cache and state): 1. `podman compose down`, in `<core checkout>/services/containers/bootstrap/podman-compose`, since a volume that a container uses, even a stopped one, can't be removed; 2. `podman volume rm podman-compose_grumpylab-bootstrap-home`; 3. `GRUMPYLAB_CONFIG_HOST_DIR=<configuration checkout> make bootstrap-compose-up` |
| The certificate store (the operator only; agents never open it) | On the host: `ls -la <configuration checkout>/secrets/runtime/certificates`. In the toolbox: `GRUMPYLAB_CONFIG_DIR=<configuration checkout> scripts/toolbox make certificates-store` | On the host: delete an environment's folder (**changes**); the next run requests what is due ([first case](#first-case-the-certificate-store)) |
| Agent host's set | `scripts/toolbox python3 scripts/agent_secrets.py status` (names and dates, never a value) | The agent host's own service; see its runbook |
| The container layer | `scripts/toolbox ls -la /var/lib /opt` | On the host: `GRUMPYLAB_CONFIG_HOST_DIR=<configuration checkout> make bootstrap-recreate` (**changes**) |

## First case: the certificate store

`make certificates-bootstrap` ([core#262](https://github.com/grumpyLab/grumpyLab-core/issues/262)) keeps keys, certificates and the ACME account key in a store, one folder per CA environment (`<store>/staging`, `<store>/production`).

**Decided by the operator: beside the key files.** In the operator's words: "beside the key files is reasonable; final docs/toolbox-structure.md should settle this question". The store is the key folder's `certificates`: on the host `<configuration checkout>/secrets/runtime/certificates`, in the toolbox `/workspace/config/secrets/runtime/certificates`. It is the **configuration's** key folder, not the core's, for two reasons. The keys belong with the private configuration they serve, while the core is public and the same for every installation. And it is where the tooling already looks: `scripts/checkout_paths.py secrets-dir` returns the configuration's main checkout's key folder whenever `GRUMPYLAB_CONFIG_DIR` names a configuration. A worktree of the configuration uses its main checkout's key folder.

- **The setting** is `CERTIFICATES_STORE`, a Make variable whose default is that folder ([settings](#settings-that-move-a-location)). The target **MUST** always pass it to the playbook, which sets the collection's `cert_get_put_state_dir` from it. Without it, the store lands at the collection's default, `/var/lib/cert_get_put`, in the container layer, and a recreate loses it. `put` picks up from there by default.
- **Secrets rules.** The store holds private keys, so everything that applies to the key folder applies to it ([access specification](./access-specification.md#secrets-manager-integration)). Agents **MUST NOT** open, copy or show anything in it. The guard already refuses any command that names a path in a key folder, also as an argument or a search pattern. The store **MUST NOT** be copied to a repository, the secrets manager or another host.
- **The mount refusal.** The store reaches the toolbox through the bind of the checkout that holds it, so a mount above the store is expected. The target **MUST** refuse to run when the store isn't inside the key folder of the configuration in use, or when a mount is at or below the store, since that would put it somewhere this page doesn't list.
- **Out of commits.** The key folder is gitignored, so the store is never staged. `make check`'s secret scan reads the commits (`gitleaks git`), not the ignored folder. A key that got committed anyway is caught there.
- **Portable.** On the host the store is relative to `<configuration checkout>`, so it moves with the checkout to another machine or folder. In the toolbox it is always `/workspace/config/secrets/runtime/certificates`. Certbot writes the absolute path into the store's renewal files, though: a store reached at another path is refused (`cert_get_put`'s check), and its certificates are requested again.
- **A recreate keeps it.** It is a host folder, not part of the container. "Toolbox recreate should not request certs" holds.
- **The decision record.** The installation's decision record for the bootstrap store rejected a host folder. Its revision is a pull request in the configuration, and the operator's merge of it is the acceptance.
- **One read-only target**, `make certificates-store`, run in the toolbox from the core like every target (`GRUMPYLAB_CONFIG_DIR=<configuration checkout> scripts/toolbox make certificates-store`), prints the path, the environments, and each certificate's names and dates, never a key.

Also considered, and not taken: the home volume at `/root/grumpylab/certificates` (keys at rest under `/root`, where `ansible-keys-prepare` refuses key folders); the container layer at `/opt/grumpylab/certificates` (lost after every recreate, inside the CA's limit of 5 per week); and a volume of its own (one more thing to know).

This needs a toolbox created with `GRUMPYLAB_CONFIG_HOST_DIR=<configuration checkout>`, the configuration's main checkout. Its default is the core: a toolbox created without it has the core at `/workspace/config`, and refuses the configuration as outside its mounts. Recreate it on the host: `GRUMPYLAB_CONFIG_HOST_DIR=<configuration checkout> make bootstrap-recreate`. The operator's commands, each with where it runs:

```bash
# On the host
ls -la <configuration checkout>/secrets/runtime/certificates <configuration checkout>/secrets/runtime/certificates/production/live
rm -rf <configuration checkout>/secrets/runtime/certificates/staging        # cleanup: staging can always be requested again

# In the toolbox, run from the core's checkout on the host
scripts/toolbox openssl x509 -in /workspace/config/secrets/runtime/certificates/production/live/<name>/cert.pem \
  -noout -subject -dates
scripts/toolbox find /workspace/config/secrets/runtime/certificates -maxdepth 1 -name 'credentials.*'   # must print nothing
GRUMPYLAB_CONFIG_DIR=<configuration checkout> scripts/toolbox make certificates-store   # names and dates only
```

### What the local runner relies on

`make certificates-bootstrap` runs the `cert_get_put` collection's `get` role with its local runner: certbot runs in the toolbox itself, not in a container of its own. A change to the collection or to the target **MUST** keep these, and a reviewer checks them against the rules above:

| What | Where, in the toolbox | Rule | After the run |
|---|---|---|---|
| certbot and its DNS plugin | `/usr/local/bin/certbot`, from `requirements.txt` (`cert_get_put_certbot_command`, default `certbot`) | 1 | in the image |
| The store's parent | `cert_get_put_state_dir`, always set from `CERTIFICATES_STORE`: `/workspace/config/secrets/runtime/certificates`. The collection has no toolbox path of its own | 4 | kept: a host folder |
| The store | `<state dir>/<staging or production>`, certbot's `--config-dir`; its renewal files name this absolute path | 4 | kept: a host folder |
| The run's credentials folder | `<state dir>/credentials.<random>`, mode 0700, files 0600: the DNS credentials and, for a CA that binds accounts, certbot's account settings. The ACME account key itself is in the store | 5 | removed by the role, also after a failure; a run killed before that leaves it, and the target's first play removes any `credentials.*` |
| certbot's work and logs dirs | `<credentials folder>/work`, `<credentials folder>/logs` (`--work-dir`, `--logs-dir`) | 5 | removed with the credentials folder |
| certbot's default dirs | `/etc/letsencrypt`, `/var/lib/letsencrypt`, `/var/log/letsencrypt` | — | not used: all three are given on the command line |
| The DNS token | `CERT_GET_PUT_DNS_TOKEN`, from `scripts/operator_env.py` for that target only | 5 | in the run's environment and its credentials folder only |
| The timer | — | — | refused with the local runner |

Because the logs go with the credentials, a failed run's certbot log file is not kept. The role prints certbot's output when it fails, with every credential value removed: that is the record to read.

## Follow-ups

These existing things break the rules above. Nothing moves in the change that adds this document.

- **The home refusal for key folders:** `ansible-keys-prepare` refuses a key folder under `$HOME` or `/root`, and no document says why. Rule 5 needs its reason written down, or the refusal changed. It no longer bears on the certificate store.
- **Settings documented in several places:** `.env.example`, Makefile comments and the specifications each describe some of the settings above. They are to link here instead of repeating the defaults.
- **An orphaned home volume:** an older podman-compose named the volume `podmancompose_grumpylab-bootstrap-home`, without the hyphen. Where it is still there, no container uses it. Remove it after checking that it holds nothing wanted (on the host: `podman volume inspect`, then `podman volume rm`).
- **Bootstrap steps outside the toolbox:** the [rule](./technical-specification.md#operator-toolbox-prerequisites) has open exceptions: the host `.venv`, Git in `scripts/certificates-run`, which updates both checkouts itself, and the workstation's Git for the bundle to a new agent host, the sandbox host's command "not in the toolbox", the secrets manager helpers run with `.venv/bin/python`, and keys that a step reads on the host, outside the toolbox, such as the initial key for Ansible's login. Each, with its file and line, is in [core#288](https://github.com/grumpyLab/grumpyLab-core/issues/288). The audit moves nothing here.
- **The configuration's mount:** `make bootstrap-recreate` without `GRUMPYLAB_CONFIG_HOST_DIR` mounts the core at `/workspace/config` (compose's default), even when make has found the configuration in the same run. It is to pass that path, or refuse, never mount the core silently ([core#288](https://github.com/grumpyLab/grumpyLab-core/issues/288)).
- **Links:** the access specification names the toolbox's store, without a path, in its secrets table. It is to link here once its current writer is done. The specifications table in `AGENTS.md` is to list this document.
