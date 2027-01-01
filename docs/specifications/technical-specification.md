# grumpyLab Technical Specification

**Kind:** specification  
**Audience:** Operators, maintainers, contributors  
**Last updated:** 2026-12-31  
**Status:** Accepted implementation baseline  
**Scope:** Concrete implementation choices, workflows, and operational guidance  
**Normative:** Yes: the RFC 2119 and RFC 8174 keywords, in capitals, state what is required

> This document is the canonical technical reference for the current `grumpyLab` implementation.
> Use [`architecture-specification.md`](./architecture-specification.md) for architectural intent, [`data-specification.md`](./data-specification.md) for schema and metadata definitions, and [`access-specification.md`](./access-specification.md) for accounts, access and secrets.
> Names and addresses here are those of the invented [example lab](../example-lab.yaml). An installation keeps its own values in its configuration.

---

## Repository Structure and Ownership

The repository keeps implementation concerns separated so contributors can place changes predictably.

| Path | Primary role |
|---|---|
| `iac/terraform/` | Infrastructure definitions and provider-backed resources |
| `orchestration/ansible/roles/` | Host-focused configuration management |
| `orchestration/ansible/playbooks/` | Ordered workflow orchestration across systems |
| `orchestration/argocd/` | GitOps orchestration for Kubernetes |
| `orchestration/rundeck/` | Day-2 operational workflows and job coordination |
| `services/containers/` | Podman-based services and bootstrap operator tooling |
| `services/kubernetes/` | Kubernetes workloads and overlays |
| `services/dns/` | OctoDNS configuration, rendered outputs, and zone definitions |
| `hosts/`, `metadata/` | Descriptive system intent and execution inputs |

Where each concern lives is in the [repository structure](./repository-structure-specification.md) specification.

### The core and a configuration

The core holds the code and the rules; a configuration holds one installation's facts, in the same paths (`metadata/…`, `hosts/…`) as listed in [`configuration-layout.tsv`](../../metadata/configuration-layout.tsv) ([configuration tree](./data-specification.md#configuration-tree)).

- **Finding the configuration.** `GRUMPYLAB_CONFIG_DIR` holds the absolute path of the configuration tree. `scripts/checkout_paths.py` alone decides whether a path belongs to the core or to the configuration; `make`, scripts and tests ask it, and Ansible reads the inventory from the configuration. A wrong or relative path **MUST** stop `make`; it never falls back to other data. A path of the configuration **MUST** lead to one of the configuration's own files with the same ending, links followed. `make config-check` refuses any other, and so do `scripts/checkout_paths.py`, where the scripts get their paths, and Ansible's lookup `grumpylab_path`. A playbook **MUST** look up the file it reads, never a folder to which it adds the name.
- **Toolbox mounts.** The toolbox mounts the core and the configuration (`/workspace/config`). `scripts/toolbox` translates a host path into the container and **MUST** refuse one outside its mounts. Every path in the toolbox, its owner, what a recreate keeps, and where new things go are in the [toolbox structure](./toolbox-structure-specification.md).
- **Terraform roots and modules.** The roots, their lock files and their state are in the configuration and **MUST NOT** move; the modules are in the core, and the roots find them through `TF_VAR_core_dir` ([below](#terraform-roots-and-modules)).
- <a id="the-core-commit"></a>**The core commit.** A configuration names the core commit it was tested with in `core.ref`; the core names no configuration. Targets that change a live system **MUST** refuse a core at another commit, a newer one too, and a core with changed or new files. `make` asks before anything starts, and the message names both commits and the commands that bring the core there, as they work on the host. A target counts as one that changes something until the `Makefile` lists it as free.
  - **A deliberate run at another commit** names the one that is checked out, in full, for that one command: `CORE_COMMIT=<commit>`. Nothing lets a core with changes run.
  - **Not asked:** reads, validations and the sandbox, where a branch is tried (only `sandbox-host-apply` is asked, because it changes a real node). **Previews** (`ANSIBLE_CHECK=1` where the target takes it, and plans) are warned and go on.
  - **Without `make`:** a script that changes a live system by itself asks the same question (`scripts/octodns`, `scripts/proxmox-patch-apply`, `scripts/push-secrets-manager.py`, `scripts/certificates-run`).
- **Examples refuse live systems.** `grumpylab-config.yaml` marks a configuration `example: true` or `false`. Every target that reaches a live system **MUST** refuse `example: true`.
- **Two checks.** `make check` **MUST** validate the core with its own small test data in `tests/config` and ignore `GRUMPYLAB_CONFIG_DIR`, so that no installation's data reaches a public log. `make config-check` validates a configuration: its layout against `configuration-layout.tsv`, that none of its values are in the core it runs on, its facts, and the tests that check an installation's own values. A configuration's CI checks out the core at `core.ref` and runs `make config-check`.
- **Tests are core code; their values come from the configuration they are given.** A test **MUST NOT** hold an installation's value in its own text: it reads the value from the configuration (`tests/configuration.py`). `tests/config` holds invented data for every file a test reads. A test that checks an installation's own values is marked `real_configuration`: `make config-check` runs exactly those on the configuration it checks and fails if one skips, and they skip only where the configuration given is test data or an example. A value an installation expects that no configuration file states yet gets a file of its own, optional in `configuration-layout.tsv`, never a private test.
- **Order of changes.** A change that needs both sides goes to the core first, then to the configurations.

#### Terraform roots and modules

- **A module** is a reusable unit in the core, under `iac/terraform/modules/<name>` (today `proxmox-vm`). It **MUST NOT** hold an installation's facts: no default for a name, an address, a domain or a login. The root passes every such value.
- **A root** is one Terraform working directory in the configuration, under `iac/terraform/environments/<name>` (for example `private` and `agent-sandbox`). It holds the providers, the installation's values, read from the configuration's files, its `.terraform.lock.hcl` and its state. A root **MUST NOT** be in the core, and its state **MUST NOT** leave the configuration.
- **`core_dir`.** Each root **MUST** declare the variable `core_dir` with `const = true`, and **MUST** reach the core only through it:
  - its modules: `source = "${var.core_dir}/iac/terraform/modules/proxmox-vm"`;
  - the core files it reads, such as `metadata/virtual-machines/size-classes.yaml` (`local.core`).

  Terraform accepts only literals and `const` variables in a `source`, from version 1.17.2, the toolbox's.
- **Relative, never absolute.** `core_dir` is the core checkout relative to the root, for example `../../../../../grumpyLab`. An absolute path would make Terraform copy the module into `.terraform/modules`, and a plan would use a stale copy.
- **Who sets it.** `scripts/checkout_paths.py core-dir-from ROOT` computes it, after resolving links in both folders. `scripts/private-tf`, `scripts/sandbox-host-tf` and the `make tf-*` targets **MUST** set `TF_VAR_core_dir` on every run, replacing any value from the caller's environment.
- **What is refused:**
  - A root refuses a missing `core_dir`, an absolute one, and one that doesn't start with `../`. Its `validation` runs at `init`.
  - A `core_dir` where the module isn't stops `init`.
  - `core-dir-from` refuses a core at the root or inside it, and a root that doesn't exist.
- **One relative position.** `.terraform/modules/modules.json` records the module folder relative to the root. `init`, `plan` and the apply of a saved plan **MUST** see the core at the same relative path. After the module source or the layout of the two checkouts changes, the root **MUST** be initialised again before its next plan.
- **Validation.** `make tf-check` formats and validates every root without a backend, with `core_dir` set. In a core alone it validates the test data's roots (`tests/config`), and `tests/test_terraform_core_dir.py` validates roots copied outside the checkout.

### The GitHub organization

The repositories, the tickets and the agents' identities live in one GitHub organization. An installation records its own setup in its configuration (`metadata/config/private/github.yaml`): what an App can read there, and what it can't, marked as such. `make github-check` compares that record with GitHub, read-only, and lists each difference; what is marked `unread` is not compared. A change on GitHub **MUST** be recorded there, so that the check stays quiet. Changes on GitHub are the operator's; administration rights **MUST NOT** be given to an App or an agent.

- **Repositories:** the core and the example configuration are public, an installation's configuration is private ([repositories](./architecture-specification.md#repositories)). The organization's `.github` repository holds its public profile, and `.github-private` the start page for its members ([naming](../../metadata/naming/standards.md#repository-names)). Each repository's default branch is `main`. Auto-merge **MUST** stay off: only the operator merges ([pull requests](./ai-pdlc-specification.md#pull-requests)).
- **Protection of `main`:** on a public repository, a ruleset on the default branch **MUST** refuse updates other than through a pull request merged by the maintainer, deletion and force pushes, and no App may bypass it. GitHub offers no ruleset or branch protection for a private repository on the Free plan, so there only the agent guard stands in the way; an installation records that as an accepted risk.
- **Checks on a public repository:** secret scanning with push protection, the dependency graph and Dependabot alerts **SHOULD** be on, where the plan has them. Its ruleset **SHOULD** also require the secret scan's check and a review before a merge, and pull requests **SHOULD** have a dependency review. Maintainers and owners **SHOULD** see the code scanning alerts.
- **Labels:** besides GitHub's own, `hold` (a pull request that waits, [holding](./ai-pdlc-specification.md#holding)) on every repository with pull requests, `decision` for a ticket that waits for the operator's choice, and `weakness` for an open weakness, which exists only in the private repository ([where a ticket lives](./ai-pdlc-specification.md#where-a-ticket-lives)).
- **The Project:** one private organization Project holds the tickets of every repository. Its fields are the ones [work priority](./work-priority-specification.md#the-projects-fields) reads (Status, Who, Priority, Deadline, Holder, Blocked), named in the configuration's `work-tracking.yaml`. It has a view of the next ready tickets and one of what waits for the operator, and GitHub's built-in workflows add new items and close finished ones. The options of a single-select field **MUST NOT** be changed through the API, which can empty the field on every ticket: that stays a step by hand.
- **Apps:** one per agent, the coordinator included, with the rights the [access specification](./access-specification.md#github-apps) names; none has administration or workflow rights.

---

## Network Implementation Guidance

An installation **SHOULD** segment its networks to separate management, trusted services, experimental workloads, DMZ exposure, and IoT isolation. The example lab's values illustrate the guidance.

Implementation guidance includes:

- treating the firewall pair's shared addresses on each segment (`192.0.2.1`, `203.0.113.1`, `198.51.100.1`) as the gateways when HA is active
- keeping the FS segment (`198.18.2.0/24`) unrouted for security (storage isolation): hosts that need it are dual-homed. A firewall name and address reserved there (`fw01-fs`, `198.18.2.1`) is a placeholder that is deliberately not implemented: no interface, VIP, or gateway may be configured for it without a new decision
- keeping DMZ-to-trusted access deny-by-default
- limiting storage access to required protocols and flows
- allowing the storage appliance (`nas01`) and similar storage systems to remain dual-homed where operationally justified
- keeping Proxmox hosts multi-homed so management, storage, and workload paths stay separable

See the [data specification](./data-specification.md#network-segment-model) for the segment model.

---

## DNS and Certificate Implementation

### DNS

DNS is a **repo-owned**, Git-reviewed workflow: each zone is an octoDNS YAML file in the configuration's `services/dns/zones/`.

- **The public zone** is served by **Cloudflare**. octoDNS reaches it with `CLOUDFLARE_TOKEN`, a scoped token (Zone Read, DNS Read and DNS Edit on the zone).
- **The private zone** is served by the [private DNS servers](#private-dns-servers) and changed through RFC2136 updates. An installation that still moves from an existing DNS server **MAY** write the zone to local YAML instead: until its cut-over, that server is the reference.
- **Cloudflare options** of a record, such as `proxied`, **MUST** be under `octodns: cloudflare:`. octoDNS silently ignores them under any other key (`tests/test_dns_provider_options.py`).
- **Commands:** the `make` targets, or `./scripts/octodns` with `validate`, `plan`, `apply` or `force`, the only script that is called directly. They run [only in the toolbox](#only-in-the-toolbox).

  | Target | What it does |
  |---|---|
  | `config-validate`, `dns-validate` | Check the configuration and the zone files; `dns-validate` runs both |
  | `dns-plan` | Shows what would change at the providers |
  | `dns-apply` | Applies it (Tier 3) |
  | `dns-force` | Applies it also when octoDNS stops because the plan changes or deletes unusually many records (Tier 3). The plan **MUST** be read first |
  | `dns-migrate` | Writes the public zone's records, as the provider serves them, into the zone files. Changes nothing at the provider |

- **Order:** a change **MUST** be merged first, then planned and applied from `main`. The plan **MUST** show that change and nothing else. It **MUST** be applied only from an approved operator environment. An undo goes the same way, never by editing the provider by hand.

The operator's steps are in the runbook [Change a DNS zone](../runbooks/change-a-dns-zone.md).

### Certificates

Certificate implementation currently assumes:

- **Let’s Encrypt** as the issuing authority
- **DNS-01** validation through Cloudflare
- one certificate per host name, and no wildcard certificates. A certificate **MAY** also carry the service names its host answers to, as the [LDAP certificates](#ldap-servers) do
- automated renewal wherever possible
- vault-backed or otherwise protected secret storage for provider credentials

The [`cert_get_put`](https://github.com/grumpyLab/grumpyLab-ansible-cert_get_put) collection does this for every certificate: it requests and renews them with certbot in a container, and installs them on the hosts. No separate certbot service is used besides it.

**Where it runs.** The configuration names one Podman host in the inventory group `cert_get`: the get host. It holds every key and the provider's token, in the certificate job's folder of the [pod layout](#the-pod-layout), and nothing on it reaches another host. Installing runs from the toolbox, as Ansible does for every other converge, until a scheduler on a Podman host takes it over. Before a get host issues, and as the failsafe when it is lost, the toolbox issues too ([bootstrap from the toolbox](#bootstrap-from-the-toolbox)):

| Job | Where, and how | It does | When it fails |
|---|---|---|---|
| `get` | The get host's own timer (`cert-get-put.timer`, twice a day); by hand, `make certificates-get` | Asks the CA for what is due, through a DNS challenge at the provider. Touches no service | No new certificate; the old one stays in use |
| `put_and_check` | The toolbox: `make certificates-put` | Installs what changed, one host after the other, restarts the services, and checks every certificate | The previous files are put back by the job itself if a service doesn't start or doesn't send the new certificate |

- **The list and its settings** are in the configuration's `metadata/config/private/certificates.yaml`: the collection's variables, `cert_get_put_certificates` among them. Every target in the list **MUST** be a host or group of the inventory; the playbooks refuse any other name.
- **The collection follows `main`** unless the configuration pins it in `metadata/config/private/certificates-collection.yaml` (the core's [`requirements.yml`](../../orchestration/ansible/requirements.yml) is the default). `make certificates-collection` installs it again before every run, and the checks need it, because the playbooks import the collection's own.
- **The Make targets:** `certificates-get` and `certificates-put` take `CERTIFICATES_ONLY=<name>` and `ANSIBLE_CHECK=1`; `certificates-check` only reads. `certificates-put-files CERTIFICATES_ONLY=<name>` installs one certificate's files and touches no service: for the first certificate of a service that isn't set up yet, whose check would otherwise fail and take the files away again. After the service is set up, `certificates-put` applies and checks it. The timer only fetches: a renewed certificate reaches a service at the next `certificates-put`.
- **Nothing is requested for a target that can't take it.** Before a request, `certificates-get` and `certificates-bootstrap` **MUST** try the login and `sudo` on the targets of the certificates that are asked for, in a preview too: a request can't be taken back, counts against the CA's limits, and puts the name into the public logs. With `CERTIFICATES_ONLY`, a target that can't be reached stops the run. A run for the whole list names it and goes on, so that it holds up no renewal; but a first certificate for it is left out. For `certificates-get` a certificate in its store is no first one. For `certificates-bootstrap`, which installs in the same run, a certificate is no first one either when another of its targets can be reached and has it already; a service's temporary certificate doesn't count. The get host's timer asks nobody, because it only renews what is in the store.
- **In the sandbox** (`make sandbox-converge` with `certificates-get.yml`, after `converge-podman-host.yml`), a guest gets the get host's set-up and requests nothing: an empty list outside check mode, a credentials file with a fixed, false token and a timer that never fires. In check mode the configuration's real list is checked, its targets pointed at the guest, because a sandbox run's inventory holds only the guest. No test reaches the CA or the DNS provider.

**Renewal and its time.** A certificate is renewed when fewer than `renew_before_days` (20) are left. The validation of a directory server (`tls_min_days`) and the lab watcher warn when fewer than 14 are left, so a warning means that a renewal didn't happen or wasn't installed, and leaves two weeks. While the get host's timer only fetches, `certificates-put` has to run within the 6 days between. The numbers fit the certificates of 45 days that the CA gives from 2028-02-16 on. `make config-check` refuses a renewal that starts with more than 30 days left, and a warning that comes before the renewal. A renewal that fails once is not urgent: the old certificate stays in use, and the next run tries again.

- **The provider's token:** the DNS challenge needs a Cloudflare token with *Zone: DNS: Edit* on the zone of each name in the certificate. It is stored as `CERT_GET_PUT_DNS_TOKEN` in Secrets Manager, a scoped token of its own, never the global API key. The get host's converge (`make podman-converge`, `make site-converge`) and each `make certificates-get` write it to the credentials file in the certificate job's `secrets/` on the get host (`0600`, root), which the timer's `get` reads; nobody places it by hand, so a rebuilt get host has it from its converge. A run without the token leaves the file as it is and stops if there is none; a preview needs no token. Storing a token is the operator's.
- **On a Proxmox node** the certificate goes to `/etc/pve/local/pveproxy-ssl.pem` and `pveproxy-ssl.key`, beside the node's own, which **MUST NOT** be touched. Owner `root`, group `www-data` and mode `0640` are the only ones that the node's file system takes. `pveproxy` is reloaded, and the entry **MUST** have a check of port 8006: with a broken file `pveproxy` counts as active and takes connections, but never answers. A node in the list needs `api_public_ca: true` before its certificate is installed, or the tools refuse the node ([TLS to a Proxmox node](./access-specification.md#tls-to-a-proxmox-node)). Ansible's login isn't on a node, so every run that has a node among its targets reaches it as the nodes' other playbooks do: as the agents' read-write account through the jump host, with a sudo grant there for the time of the run.
- **Never an empty store beside a full one.** While the get host has a store in an old place and none in the new one, its converge, `certificates-get`, `certificates-put` and `certificates-put-files` **MUST** stop before they change or request anything, and name the command that [moves it](#moving-an-installation-into-the-layout). `certificates-check` only says so. `certificates-bootstrap` has a store of its own, and this **MUST NOT** stop it. On a get host without the job's folder, `certificates-get` **MUST** stop and say that `make podman-converge` comes first.
- **A key that may have been read by someone** is replaced, not renewed.
- **Renewing by hand** (`get` for one certificate) changes live DNS records, through the challenge, and counts against the CA's rate limits: Tier 3. So does the first `make certificates-get`. `make certificates-put` restarts services: Tier 3. Both with `ANSIBLE_CHECK=1`, and `certificates-check`, only read.
- **Restart order.** A service reads its certificate when it starts or reloads, so a new certificate means a restart. The order keeps one copy of each service answering:
  - one server of a pair at a time, each checked to serve the new certificate before the next, which is why the certificate list keeps the two in separate entries;
  - a single server in its quiet hour;
  - servers before the clients that pin their CA or certificate;
  - never both servers of a pair at once by hand: if the automatic install failed on the first, the second still has the old, working certificate.

The steps for a failed renewal are in the runbook [Respond to a failed certificate renewal](../runbooks/certificate-renewal-failure.md).

Supporting services such as this one are typically expected to run as private operator-managed services unless a different placement is documented.

#### Bootstrap from the toolbox

Before a get host issues, and afterwards as the failsafe when it is lost, the operator issues and installs certificates from the toolbox with `make certificates-bootstrap` (`orchestration/ansible/playbooks/certificates-bootstrap.yml`). It needs a `cert_get_put` collection with the local runner, and stops on one without it. The installation's decision records say when its bootstrap ends. The steps are in the runbook [Issue certificates from the toolbox](../runbooks/issue-bootstrap-certificates.md).

- **certbot in the toolbox.** certbot and its Cloudflare plugin are pinned in the toolbox image ([toolbox](../../services/containers/bootstrap/podman-compose/README.md)). The collection's `get` role runs them on `localhost` through its local runner, without Podman; its `put` installs, as on the get host's path.
- **The store** is in the configuration's key folder, never the core's: `CERTIFICATES_STORE`, by default `<configuration checkout>/secrets/runtime/certificates` on the host, which is `/workspace/config/secrets/runtime/certificates` in the toolbox, mode `0700` ([toolbox structure](./toolbox-structure-specification.md#first-case-the-certificate-store)). It holds the keys, the certificates and the ACME account key, under the key folder's rules: gitignored, and never opened by agents. A recreate of the toolbox keeps it. The target **MUST** always pass it as the collection's state folder, and **MUST** refuse to run when it isn't inside the key folder, or when a mount is at or below it. The store **MUST NOT** be copied to a repository, the secrets manager or another host. `make certificates-store` shows its certificates' names and dates, never a key.
- **Only on an explicit call.** Issuing **MUST** run only when the operator calls the target, or `scripts/certificates-run`, which runs it step by step and **MUST** ask for a typed word before each production request. No build, recreate or start of the toolbox issues anything.
- **Only what is due, installed in the same run.** A production run first reads the certificate each target serves, and requests only those that are missing or within `renew_before_days`. A certificate that isn't the list's own, such as the temporary one a service starts with, counts as missing. When an installed certificate can't be read, or the list's own one is valid for less time than its renewal window, the run **MUST** stop before it requests anything, and say which. An empty store, as on a new workstation, is no reason to request. What a run requested, it **MUST** install in the same run with the collection's `put`, one target after the other in the restart order above, and check.
- **The token** is `CERT_GET_PUT_DNS_TOKEN`, from the secrets manager or `.env`, declared for the run except in a preview. The collection gets it as a value with `no_log`, writes it to a temporary `0600` file for certbot, and removes the file after the run, also after a failure. A run killed before that can leave a `credentials.*` folder in the store; the next run removes it first.
- **Agent hosts.** The target **MUST** refuse to run on an agent host, recognized inside the toolbox by the fetched set of agent secrets (`$GRUMPYLAB_AGENT_SECRETS`, by default `/run/grumpylab-agent/secrets`) or its status file. The folder above it is in every toolbox and marks nothing. Agents never hold the store or the token ([access](./access-specification.md#agent-access-requirements)).
- **Staging and production.** `CERTIFICATES_ACME=staging`, the default, or `production`, each with its own store under the store path. A staging run proves the token, the plugin and the challenge: it requests what its own store lacks or has due, and installs nothing, because `put` refuses staging certificates. Production is asked for explicitly. `CERTIFICATES_ONLY=<name>` and `ANSIBLE_CHECK=1` work as for `certificates-get`. Every run but a preview is Tier 3, like `certificates-get` and `certificates-put` together.
- **Renewal while the bootstrap lasts.** This path has no timer. Renewal starts at 20 days left and validation fails below 14, so the operator runs it at least every 5 days; a run with nothing due changes nothing.
- **The failsafe.** Once a get host issues, this path stays for when that host is lost: the same target issues and installs what is due from the toolbox's store until the get host is rebuilt. The two stores are separate, so a rebuilt get host requests every certificate again at its first `get`.

---

<a id="authentication-and-authorization-implementation"></a><a id="secret-leakage-prevention-implementation"></a><a id="proxmox-api-identities"></a><a id="tier-1-proxmox-identity"></a><a id="access-tiers"></a><a id="grants"></a><a id="grants-by-pr-approval"></a><a id="tier-1-catalog"></a><a id="elevated-access"></a><a id="requirements"></a><a id="agent-jump-hosts"></a>
## Accounts, Access and Secrets

The [access specification](./access-specification.md) has these rules: [accounts](./access-specification.md#accounts) and the [Proxmox API identities](./access-specification.md#proxmox-api-identities), [access tiers](./access-specification.md#access-tiers), [grants](./access-specification.md#grants), [agent access](./access-specification.md#agent-access-requirements), [secrets](./access-specification.md#secrets) and [leakage prevention](./access-specification.md#leakage-prevention). Private identity runs on OpenLDAP (ADR-009 in the [architecture specification](./architecture-specification.md#architectural-decision-summary)).

### Secrets Manager integration

The rules for Secrets Manager, secret sourcing and changes to the root `.env` are in the [access specification](./access-specification.md#secrets-manager-integration). The operator's steps are in [Store and change secrets](../runbooks/manage-secrets.md). This section says how the tools find a secret.

<a id="two-projects"></a>
#### Two projects

The catalog (`metadata/config/shared/secrets-manager-catalog.yaml`) says which Bitwarden project each key belongs to. A plain name belongs to the **main** project, `grumpyLab-main`; `{name: KEY, project: agents}` belongs to the **agents** project, `grumpyLab-agents`. The catalog uses the labels `main` and `agents`, not the projects' names. The list of agents keys is decided in the installation's decision records, and a test keeps the catalog equal to it.

| Setting | Project | When it is empty |
|---|---|---|
| `BWS_PROJECT_ID` | main | Error |
| `BWS_PROJECT_ID_AGENTS` | agents | Only the main project is used |

The two IDs must differ. The token must be able to read every project that is set; otherwise the tools stop and name the setting.

| Where the key is | Retrieval | Push |
|---|---|---|
| Its own project | Used | Left alone when equal, updated only with `--force` ([steps](../runbooks/manage-secrets.md#2-push-what-env-holds)) |
| The other project | Used, with a warning | Refused, also with `--force`: move it in Bitwarden first |
| Both projects, or twice in one | Error | Error |
| Neither | Error | Created in its own project |

**While `BWS_PROJECT_ID_AGENTS` is empty,** agents keys are read from the main project without a warning. A push updates an agents key that is already in main, and refuses to create a new one.

**Limit:** Bitwarden shows a token only what it can read. A copy in a project that is not set here goes unnoticed.

#### Which source counts

- **The first source that has a value wins:** the environment, `.env`, on an agent host the fetched set, then Secrets Manager. An empty value or a known placeholder doesn't count as one.
- **`.env` is data.** Make and `scripts/octodns` read its assignments as literal values, one line each: nothing in it is run, and a dollar sign isn't expanded. Values with spaces or special characters are quoted as for a shell.
- **Another file:** `GRUMPYLAB_ENV_FILE` names it.
- **In a worktree** under `.claude/worktrees/`, which has no `.env` of its own, Make recipes read the main checkout's; a worktree's own still wins. The agent key paths (`AGENT_RO_SSH_PRIVATE_KEY_FILE`, `AGENT_RW_SSH_PRIVATE_KEY_FILE`) and the default `GRUMPYLAB_KEY_DIR` (the Ansible key) always use the main checkout's `secrets/runtime`, even when the worktree has a folder of that name, and `make ansible-keys-prepare` writes missing key files there. The code is [`scripts/checkout_paths.py`](../../scripts/checkout_paths.py). `scripts/octodns` called directly, outside Make, reads `./.env` only.

#### Runtime retrieval

Make targets and the Proxmox tools fetch a secret when they need it, so `.env` can hold settings and the read token only. **A value in the environment or in `.env` always wins**; only a catalog key that is in neither is fetched, with `BWS_ACCESS_TOKEN`, from the project the [catalog](#two-projects) names. Values stay in memory: nothing is written to `.env` or to disk. Without a token (or, on an agent host, a set that holds the key), or for a key that is not in the catalog, the command stops and names the key.

- **Proxmox tokens** (`*_TOKEN_SECRET_*`): `proxmox_config.token_secret()` fetches the one token a tool asks for. This covers `pve-read`, the template and sandbox targets, `pve-host-key`, `scripts/private-tf` and `scripts/sandbox-host-tf`. Their targets declare the tokens' names as prefixes (`TEMPLATE_BUILDER_TOKEN_SECRET_*`), which pass what the file holds and are never fetched, and `BWS_ACCESS_TOKEN`, so the tool can fetch the rest. A prefix is a whole family's name up to `_SECRET` or `_SECRET_`, so it can't take in another family's names.
- **Everything else:** each target names what it needs in the `Makefile` (`target: private export GRUMPYLAB_SECRETS = KEY ...`), and [`scripts/operator_env.py`](../../scripts/operator_env.py), which every recipe line runs through, fetches the missing ones first. `KEY@FILEVAR` means only when the file in `FILEVAR` is missing: `ansible-keys-prepare` fetches `ANSIBLE_PRIVATE_KEY_B64` only to write a key file that isn't there.
- **A recipe gets nothing else from the file**: only what its target declares, and the settings that `SETTINGS` in `scripts/operator_env.py` lists (addresses, names, paths, public keys). The read token, too, serves the fetch and is passed on only to a target that declares it. The caller's own environment is passed as it is, and the toolbox container has no value from the file. A caller can't widen what a target gets: the `Makefile` clears `GRUMPYLAB_SECRETS` from the environment and the command line, and only the targets' own declarations set them. A target that stops with a value "not set" that the file holds needs that name declared, or, if it is no secret, added to `SETTINGS`.
- **Each recipe line fetches on its own,** and there is no cache, so a fetched value never outlives the command. A target with several lines logs in to Bitwarden once per line, and only while `.env` lacks the value.
- **On an agent host** the agents project's secrets are already in memory: the `agent_host` role's fetch writes them to `/run/grumpylab-agent/secrets`. A key that neither the environment nor `.env` holds comes from that set before Secrets Manager, so the order is: environment, `.env`, the fetched set, Secrets Manager. The agent SSH tools (`scripts/agent-ssh`, the sandbox tools) take `agent-ro.key` and `agent-rw.key` from the set when the checkout's `secrets/runtime` has neither. The toolbox mounts the set's folder read-only, so each daily replacement shows without a recreate. A set whose token has expired, or that lacks a key a command needs, stops it with the key's name and `python3 scripts/agent_secrets.py status`, which shows the set's state and never a value. The operator's machine has no set, and nothing changes there. The code is [`scripts/agent_secrets.py`](../../scripts/agent_secrets.py).
- **make 3.81,** macOS's own, has no `private`, so no target can declare there. None has to: what needs a secret runs [only in the toolbox](#only-in-the-toolbox). But some targets run on the host with that make, so the `Makefile` **MUST** stay readable by it: `private` together with `:=` on a target's line stops it for every target, and a test refuses that.
- **`scripts/octodns`** declares its own secret, whoever calls it: `CLOUDFLARE_TOKEN`, fetched when missing, as for the `dns-*` targets. The [DNS update key](./access-specification.md#the-dns-update-key) isn't one of them: it is read from the DNS primary.

The code is [`scripts/secrets_runtime.py`](../../scripts/secrets_runtime.py). A new target that needs a secret **MUST** declare it in the `Makefile`; a test checks every declared name against the catalog.

**A command that isn't a target** gets its secrets from `scripts/secrets-manager-env.py --only KEY -- COMMAND`. It looks up exact names in the configured projects, stops on a key that is missing, empty or there twice, and runs the command with the values in its environment. The command inherits the token too, so a command that isn't trusted **MUST NOT** be run this way. Without `--only` every catalog key has to exist, so agent keys, which only agent workflows use, are fetched with `--only`. `bws run` has none of these checks.

#### Checking what `.env` still holds

`make secrets-check`, the operator's, in a terminal. For every key a target declares, it prints the first source that holds it, in the order above (environment, `.env`, the fetched set, Secrets Manager), and the targets that declare it. It then lists the names in `.env` that are neither settings nor the read token.
- It never prints a value, a length or a hash.
- It asks Secrets Manager only which keys exist, from the list of secrets, which holds no values.
- The proof holds when it ends with "every declared secret resolves without .env": then no key comes from `.env`, none is missing, and no other name is left in the file.
- Without a terminal, as when an agent runs it, it refuses and reads nothing, because it reads `.env`.
- The code is [`scripts/secrets_check.py`](../../scripts/secrets_check.py).

---

## Configuration Management vs Orchestration

What configuration management and orchestration are, and where each lives, is in the [repository structure](./repository-structure-specification.md#configuration-management-vs-orchestration). This section is about how hosts are converged.

### Configuration management

A converge rebuilds a [disposable](./architecture-specification.md#disposable-hosts) VM or container from the repositories and the configuration, its secrets included.

#### Converge layers

Ansible configures a host in layers. They are not the platform layers L0-L9 of the [architecture specification](./architecture-specification.md#layered-operating-model), which say what the lab depends on.

| Converge layer | Question it answers | Examples |
|---|---|---|
| **Base** | Is it a managed Linux host? | `converge-base.yml` |
| **Platform** | What kind of host is it? | `converge-proxmox-node.yml`, `converge-podman-host.yml`, `converge-agent-host.yml` |
| **Service** | What does it do? | `converge-dns-server.yml`, `converge-identity-server.yml`, `deploy-podman-services.yml` |
| **Site** | Everything that needs no input of its own, in order, on one host | `site.yml` (`make site-converge`) |

[`layers.yml`](../../orchestration/ansible/layers.yml) lists each role and playbook with its layer, and the exceptions with their reasons. [`tests/test_ansible_layers.py`](../../tests/test_ansible_layers.py) enforces these rules:

1. A role **MUST** belong to exactly one layer. Image builds, day-2 operations and appliances are outside the layers.
2. A playbook **MUST** use only roles of its own layer, and **MUST** import the next lower layer that its hosts have, before its own roles. A playbook for hosts of several platforms imports the base.
3. A limit of a playbook **MUST** also bind the layers it imports.
4. A role **MUST NOT** depend on a higher layer.
5. `site.yml` **MUST** refuse a run whose limit is not the name of one managed Linux host, and **MUST** say what the host gets, and what is left out, before anything changes. It imports only playbooks that take their hosts from an inventory group and need no input of their own, so a host gets nothing there that it doesn't get from those playbooks' own targets. A platform or service playbook **MUST** be in one of the two lists under `site` in `layers.yml`: the ones that run, or the ones left out, each with its reason. [`tests/test_ansible_site.py`](../../tests/test_ansible_site.py) enforces this rule.

A playbook **MUST** name every repository path through `lookup('grumpylab_path', 'metadata/...')`, because the configuration may be in another checkout ([configuration tree](./data-specification.md#configuration-tree)). A role **MUST** get its repository paths passed in, and **MUST NOT** look them up itself. The one exception is `cloud_init_base`, whose default reads Ansible's login from the configuration's `defaults/hosts.yaml`. `tests/test_ansible_config_lookup.py` checks the playbooks, and that neither they nor the roles hold a fixed path; a role's own lookup is unchecked.

A difference between hosts **MUST** be a setting or a condition, never a copied role list (the tests find a base role outside the base playbook; other copies are unchecked). Checks that can refuse a host come before the first role that changes it (unchecked: the order in each playbook).

<a id="ssh-host-keys-in-ansible-runs"></a>
#### SSH host keys in Ansible runs

- `ansible.cfg` checks host keys and refuses a host without a pinned one; it never asks. A run that logs in to a real host **MUST** use the configuration's pinned file: through the Makefile's `PINNED_PLAYBOOK` or `PINNED_ANSIBLE`, or in the connection that its playbook or script sets. A run that names no file finds only the login's own `known_hosts`, so it refuses rather than trusts. The check **MUST NOT** be turned off. One way to do it is left, for a run without `make`: `ANSIBLE_HOST_KEY_CHECKING=False` in the environment, which wins over `ansible.cfg`. It **MUST NOT** be set.
- **When ssh refuses a host,** its words say which case it is. Every key is confirmed out of band before it is pinned ([how](./access-specification.md#agent-access-requirements)):

  | ssh says | It means | Next |
  |---|---|---|
  | "No … host key is known for … and you have requested strict checking" | The host isn't pinned | A VM: `make pve-host-key HOST_KEY_ARGS='<fqdn> --write'`. A Proxmox node or an appliance: compare the fingerprint at its console, then add the line in a pull request |
  | "REMOTE HOST IDENTIFICATION HAS CHANGED" | The host shows another key than the pinned one: it was rebuilt, or something else answers | A rebuilt VM: `make host-key-repin REPIN_HOST=<fqdn>`. A reinstalled node: its console. If nobody rebuilt it, stop and find out why |

  ssh's own advice for a changed key, `ssh-keygen -R`, **MUST NOT** be followed before the new key is confirmed: it removes the pin that has just warned. When the pinned file itself is missing, ssh says the same as for a host that isn't pinned; the `make` targets then stop first and name the file.
- Such a run **MUST NOT** share an SSH connection with another run. A host's key is checked only when a connection is opened, and Ansible keeps one open for a minute for every run of the same login. So the run keeps its connections in a private folder of its own ([`vars/own-connections.yml`](../../orchestration/ansible/playbooks/vars/own-connections.yml)), or uses `-o ControlPath=none`, which opens one for every task. `tests/test_makefile_host_keys.py` looks for both rules.

#### Base configuration

Every Linux host in the configuration's inventory (`metadata/inventory/private/hosts.yml`) **MUST** have the base: it belongs to the group `managed_linux`, and [`converge-base.yml`](../../orchestration/ansible/playbooks/converge-base.yml) applies the base to it, alone (`make base-converge`) or as part of every platform and service converge. Anything added to it needs the operator's approval.

| Part of the base | Role | Exception | Check |
|---|---|---|---|
| cloud-init has finished | `cloud_init_base` | Proxmox nodes, and any host installed without cloud-init (a Raspberry Pi from a plain image, for example): the role reports it and does nothing | The converge stops if cloud-init failed |
| `agent-ro` and `agent-rw`, with the repository's keys; `agent-ro` reads the system logs | `agent_accounts` | Agent VMs: `agent-ro` only | `tests/test_agent_accounts.py`; `scripts/agent-login-check` on the host |
| Common packages, sshguard, the time zone, the `at` scheduler; no snap on Ubuntu, where the configuration's `common_baseline_remove_packages` names `snapd` | `common_baseline` | — | A second run reports no changes |
| Automatic updates | `common_baseline` | Proxmox nodes, which are patched in stages, and the sandbox host (`testbed01`), which the [weekly patch test](#patch-test) updates. | A second run reports no changes |
| The [operators](./access-specification.md#operators) listed for the host: login by key, sudo with their own password. Other extra local accounts: none today, and never one for emergencies ([rule](./access-specification.md#logins-on-hosts)) | `local_users` | Agent VMs | `make config-check`; `tests/test_operators.py`; `test-operators.yml` on a sandbox guest |
| The [extra keys](./access-specification.md#extra-ansible-keys) for Ansible's login, one for each automation host | `ansible_login_keys` | Proxmox nodes, which don't have that login; the sandbox host; the groups named in the configuration's `ansible_login_keys_not_on` | `make config-check`; `tests/test_ansible_login_keys.py`; `test-ansible-login-keys.yml` on a sandbox guest |
| sshd's [settings](./access-specification.md#ssh-settings) and root's listed keys; the jump hosts are exempt from sshd's penalties for failed logins, so that these can't lock every agent out | `sshd` | Agent VMs: only the exemption | `make config-check`; `tests/test_sshd.py`; a second run reports no changes |
| Guest agent, with its [file reads blocked](./access-specification.md#guest-file-reads) | `qemu_guest_agent` | Physical hosts; the block also on sandbox guests | A second run reports no changes. `make pve-host-key` for the VM says that file reads are blocked |
| A boot menu that waits 3 seconds, so the boot line can be changed at the console ([runbook](../runbooks/vm-without-ssh.md#3-the-console-with-a-changed-boot-line)) | `common_baseline` | Physical hosts and containers | A second run reports no changes |

Hosts without the base, each with its reason, are in `agent_access_exceptions` in the configuration's `metadata/config/private/agent-access.yaml`. A described host that is neither in `managed_linux` nor listed fails `tests/test_agent_accounts.py`. The sandbox host is not in the inventory: `converge-sandbox-host.yml` adds it while it runs and applies the base to it. It is disposable; [how long it may live](#sandbox-host-rules) is specified with the sandbox.

A host is **finished** when the base is applied, a second run reports `changed=0`, and `scripts/agent-login-check` prints `PASS`. **Unchecked:** nothing records that this was done; the runbooks ask for it.

Every **MUST** about Ansible in the specifications **MUST** name the check that enforces it, or say that it is unchecked. **Unchecked** itself: reviewers look for it.

#### Our own files on a host

What our own tools have on a host **MUST** lie in these places, on every host. They follow the Filesystem Hierarchy Standard: `/etc` for a host's settings, `/var/lib` for what programs change.

| Path | What belongs there |
|---|---|
| `/etc/grumpylab` | Fixed settings of the host's own tools, written by Ansible, and the keys that those tools need. No program, no file of a container, and nothing that a tool writes while it runs |
| `/usr/local/sbin`, `/usr/local/lib/grumpylab`, `/usr/local/libexec/grumpylab` | Our programs: those that a person may call in `sbin`, with `grumpylab-` or their tool's name in front, and those that only other programs call in the other two |
| `/var/lib/grumpylab`, `/var/lib/grumpylab-<tool>` | What our tools remember. A tool has a folder of its own when others may not read it, or when it holds many files |
| `/var/cache/grumpylab` | Downloads that can be fetched again |
| `/run/grumpylab-<tool>` | Temporary data, gone after a restart |

- **A tool with a role and a name of its own,** such as the playbook runner or the certificates' collection, **MAY** have folders of that name in the same places (`/etc/playbook-runner`, `/var/lib/playbook-runner`).
- **A drop-in for another program** lies in that program's folder, for example `/etc/sudoers.d`.
- **The files of a container** follow the [pod layout](#the-pod-layout).

`tests/test_own_paths.py` refuses another place in the core, and a new file in `/etc/grumpylab` that isn't in its list of settings and keys. That the listed ones are only written by Ansible is unchecked.

#### Agent hosts

The VMs that Claude Code sessions run on (in the [example lab](../example-lab.yaml), `workbench01` and `workbench02`) are configured by the [`agent_host`](../../orchestration/ansible/roles/agent_host/README.md) role from the configuration's `metadata/config/private/agent-hosts.yaml`. The operator's steps are in the runbook [Converge the agent hosts](../runbooks/converge-agent-host.md).

- **Sessions run as `agent`,** which has no sudo. Nothing on the host can change production: Tier 3 commands run from the operator's workstation.
- **Claude Code's settings and guard are locked.** Root owns `/etc/claude-code/managed-settings.json`, `/usr/local/lib/grumpylab/agent-guard`, the hook that names sessions, `/usr/local/lib/grumpylab/session-title`, and the hook that publishes a waiting permission prompt, `/usr/local/lib/grumpylab/pending-prompt`. All four come from `main`, so a change reaches the hosts only with the next converge. Until then the hosts run the old guard, and new settings apply only to sessions started afterwards.
- **Only the public keys in `agent-hosts.yaml` can log in as `agent`.** A session can't add one. The other SSH logins are Ansible's and `agent-ro`, which never has sudo and is accepted only from the jump hosts. A VM whose SSH fails is [reached from its node](../runbooks/vm-without-ssh.md) or rebuilt.
- **The converge refuses** a run without `agent_host_authorized_keys` and the committed managed settings, guardrail files that differ from `origin/main`, an `origin/main` that isn't GitHub's, and a host whose SSH key isn't the one in the configuration's `metadata/config/private/ssh/known_hosts`. The commit that GitHub has on `main` comes in `AGENT_HOST_MAIN`, because the toolbox has no GitHub credential to ask with. Without `LIMIT` the hosts are converged one after the other, and a failure stops the run before the second. Check mode skips the Claude Code installation. Running sessions are not interrupted.
- **The validation** (`make validate SERVICE=agent-host`) changes nothing. It checks:
  - the account, and that it has no sudo;
  - `agent-ro`, and that `agent-rw` is absent;
  - the SSH settings and the swap;
  - that LDAP and NFS are absent;
  - rootless Podman;
  - that `agent` can't change the guardrail files or their directories.

  It also asks the installed guard about a Tier 3 command, which must be refused, and asks the session title hook for a title, which must start with the host's name. Without `LIMIT` it checks both hosts and, with GitHub access configured, compares their access. It fails while a host is not built. Limited to one host, it says that it didn't compare.
- **The session status** (`make agent-host-status`, a [read as `agent-ro`](./access-specification.md#reads-as-agent-ro)) shows what the account's private home hides from `agent-ro`. A user timer of the account writes it every two minutes and at boot. It goes to `/var/lib/grumpylab/agent-host-status.json`, a file in a folder that root owns, and the account owns only that file. The timer only reads: Claude Code's version, the Remote Control and toolbox services, whether Remote Control waits for its first-use question, the guardrails' and the folder's checksums, when the host's secrets were last fetched and when their token expires, the checkouts (Git without optional locks), tmux and the uptime. A status older than three runs is reported as stale.
- **The prompt a session waits on** is in the session status too, as "waiting on", so that the coordinator can tell the operator what an agent asks without seeing its session. The managed hook `pending-prompt` writes it to `/var/lib/grumpylab/agent-host-prompts.json`, beside the status and owned the same way. The hook adds a prompt on `PermissionRequest`, which also fires for a call that is then refused automatically. It takes it off on `PostToolUse` or `PostToolUseFailure` for the same call, on `PostToolBatch` (a call refused automatically, or refused to a subagent), on `Interrupt` (a person's No or Esc), and on `Stop` or `UserPromptSubmit`. Each of these takes off only the prompts of the agent it comes from, since a subagent can wait while the main agent works on or ends its turn. `SessionEnd`, and a `Stop` with nothing left in the background, take off all of the session's. The managed settings **MUST** call it for all eight events, and **MUST** end the command with `|| true`, as for `session-title`: `python3` exits 2 when the script is missing, which would block each message and stop the agent after each batch of calls. The guard's command **MUST NOT** have it. The hook writes the tool, the session and the folder. No pattern recognizes every secret, so the hook keeps only words known to be safe. For a shell command, it keeps the program. After a program with subcommands (`git`, `make`, `gh` and a few more), it also keeps up to two lowercase words, as in `make certificates-put` or `gh pr create`. A wrapper such as `sudo` or `scripts/toolbox` is followed to its program. Every argument, option, value, assignment, quote, pipe and redirect is dropped. For a file tool, the hook writes only the path. For a web fetch, it writes only the scheme and host. For any other tool, it writes only the name. It never writes a file's content, and what it writes is one line with no control characters. The file is `0640`, and its group is the status reader's own group (`agent-ro`). The hook rewrites the file in place under a lock, with `O_NOFOLLOW`, and never creates or replaces it. A short write leaves the file empty, not half written. A file the reader can't parse shows as `waiting on ? (unreadable)`, and the rest of the status still shows. It prints nothing and always exits 0, so it never decides a prompt and never stops a session. The guard is unchanged.
- **What Claude Code trusts.** The converge marks folders as trusted in the account's `~/.claude.json`, as accepting the trust question in a session would: the sessions' folder (`agent_host_remote_control_dir`) and each checkout in `agent_host_github_checkouts`. Claude Code matches the repository that git would use to a trusted folder, and a trusted parent folder doesn't count. So without a checkout's own record, every git read in that checkout or in a worktree an agent made of it asks the operator. A checkout's record covers its worktrees. Trust **MUST** stay inside the account's home: the role refuses any other folder. A checkout's own settings can make git run programs, which is why only the installation's own checkouts are trusted. Their contents come from `main` through review, and the guardrails are root's, not the checkout's.
- **Remote Control sessions start in Auto.** The account's `grumpylab-remote-control.service` runs `claude remote-control --permission-mode auto`, so new sessions it starts run in Auto (grumpyLab-core#189); a resumed session may keep the mode it had. Where Auto is unavailable, a session starts in Manual instead of failing. The mode is fixed in the unit, not a setting, so no configuration can choose a weaker one. The managed settings still disable bypass, and the guard and the managed deny list apply in Auto as in every mode. The converge reloads the account's systemd when a unit changed, so the next restart uses the new command line; it never restarts the service itself.
- **The guard in Claude Code:** the validation can't show that Claude Code calls the guard. On each way of working (Remote Control, the desktop app over SSH, `claude` in tmux), a session asked to run `scripts/toolbox make tf-apply-private` **MUST** be refused by the managed hook. A way of working where the hook doesn't fire is limited to Tier 0. The test is repeated after every guardrail change (unchecked: the runbook asks for it). No Tier 3 credential is on the host, so the test can't apply anything.
- **Session names:** a session names itself `<host> · <agent>`, with the agent's name from the host's Git identity (`user.name` in `/etc/gitconfig`, which the role writes). Without that identity it falls back to `<host> · Ready`, then the first words of the first prompt that says something; a message from another session counts as a prompt. After that the title doesn't change, also not after `/clear`.
  - A name that someone gives is kept, and the hook adds the host in front unless the name already starts or ends with it.
  - The hook never holds up a session: whatever goes wrong, it gives no title.
  - The hook leaves out what looks like a secret, but it can only guess, so a prompt **MUST NOT** hold one: the title goes where the transcript goes.
- **In the sandbox** (Tier 2), the guest's own login is called `agent` and has sudo, so the account is `agent-sbx` there. It accepts the key that the guest accepts. The guard is the checkout's own, and the managed settings are a [stand-in](../../orchestration/ansible/playbooks/files/agent-host-sandbox-settings.json); `-e agent_host_sandbox_settings=<path in the repository>` tries another file. Nobody signs in to Claude on a guest. `--check` on the first converge previews, also on a fresh guest, except trusting the session folder as the account: before the account and `acl` exist it can't become the account, and says `NOT PREVIEWED`.

  ```bash
  scripts/toolbox make sandbox-create SANDBOX_ARGS='agenthost --cores 4 --memory 6144 --disk 40'
  scripts/toolbox make sandbox-ssh-config
  scripts/toolbox make sandbox-converge SANDBOX_ARGS='sbx-agenthost converge-agent-host.yml -e agent_host_size_class=large'
  scripts/toolbox make sandbox-converge SANDBOX_ARGS='sbx-agenthost validate-agent-host.yml -e agent_host_size_class=large'
  scripts/toolbox make sandbox-destroy SANDBOX_ARGS='<VMID>'
  ```

#### Private DNS servers

The private authoritative DNS runs on the foundation VMs (in the example lab, `infra01` primary on `node02` and `infra02` secondary on `node03`). They are listed in the configuration's `hosts/infra/infra-vms.yaml` and configured from its `metadata/config/private/dns-server.yaml` by the [`bind9_server`](../../orchestration/ansible/roles/bind9_server/README.md) role. The DNS change workflow itself is [above](#dns). The operator's steps are in the runbook [Converge the private DNS server](../runbooks/converge-dns-server.md).

- **Roles:** each VM may host several roles, and the `roles` list in `infra-vms.yaml` decides its part. A `dns-primary` VM is primary for each zone in `dns-server.yaml` (in the example lab, `lab.example.net`). A `dns-secondary` VM transfers every zone from the primaries. The `ldap` role has its own playbook ([LDAP servers](#ldap-servers)).
- **A physical host as a secondary:** `hosts/infra/infra-physical.yaml` in the configuration, a file that may be missing, lists each under `infra_physical_hosts` with `name`, `fqdn`, `roles: [dns-secondary]`, `segment`, `address`, `host_type: physical`, `location` and, if it serves one, `service_addresses`. The converge and the validation take it like the secondary VMs: the primary lets it transfer, sends it NOTIFY and lets it through the firewall, and it gets the next `ns` name. It **MUST NOT** be a primary.
  - **It gets the [base](#base-configuration)** like every other host, so it belongs to `managed_linux` in the inventory (`make config-validate` fails otherwise). What needs cloud-init or a hypervisor does nothing there.
  - **What the operator provides before the first converge,** because no template does it: a supported Debian or RedHat system with its fixed address; Ansible's login with its key and `sudo`; SSH by key only, because the base doesn't change that setting; the first round of updates (the base keeps them coming afterwards); a correct clock, kept by a time service, without which signed transfers and the update key are refused; and the pinned SSH host key, compared at the host's own console, because `make pve-host-key` reads only VMs.
  - **`service_addresses` need netplan** on it. The converge refuses the host before the first change when it has none.
  - **The firewall closes everything on it except SSH and DNS.** A host that serves something else as well **MUST NOT** be listed until its other ports have rules.
- **Service names** come from the roles. The DNS servers, primaries first and physical hosts last, are `ns1`, `ns2`, … as A records, because NS records may not point at a CNAME. Such an A record is the VM's first service address when it has one (`service_addresses` in `infra-vms.yaml`, IPv4 in the VM's segment, used by no other VM), else the VM's own address. The DNS converge adds the service addresses to the VM's interface with the [`service_addresses`](../../orchestration/ansible/roles/service_addresses/README.md) role, and stops if another host still answers on one, for example the old server before a cut-over. The `ldap` VMs are `ldap<NN>`, numbered from `01`, as CNAMEs. `python3 scripts/dns_server_config.py --names` prints them. They enter the zone at the cut-over, not before.
- **An installation that moves from existing DNS servers** keeps them authoritative until its cut-over. Converging the new VMs changes nothing they serve.
- **Reverse zones** (`reverse_zones` in `dns-server.yaml`; in the example lab one per segment, such as `192.0.2.0/24`) are built from the forward zone's A records and seeded the same way. A PTR names the host rather than an alias that shares its address; `ptr_names` overrides that per address, for example to give `ns1`–`ns3` for the name-server addresses. Until the cut-over, changed A records reach them only by re-seeding.
- **Who owns the zone file:** the first converge **seeds** it from its octoDNS YAML. From then on named owns the file, and records **MUST** change only through octoDNS RFC2136 updates signed with the primary's [update key](access-specification.md#the-dns-update-key), never by editing the file or re-running the seed. A seed's serial is the higher of today's first (`YYYYMMDD01`) and one above the highest serial a secondary still serves for the zone, so a rebuilt primary, also one rebuilt twice in a day, is always transferred. A secondary that doesn't answer is reported and left out. The primary has one update key, so a rotation takes effect at once.
- **Transfers and NOTIFY:** on a primary, transfers are allowed to localhost, to the update key, and to the secondaries, which are also sent NOTIFY. A secondary accepts NOTIFY only from the primaries, answers their queries so a primary can read its serial before a seed, and takes no updates. Recursion is off unless the profile turns it on.
  - **Signed transfers:** with `transfer_key` in the production profile (name and algorithm), a primary transfers to a secondary only when the request is signed with the [transfer key](access-specification.md#the-dns-transfer-key), and signs its NOTIFY. Without it, the secondaries' addresses decide. It needs exactly one `dns-primary`, which makes the key. A secondary still accepts an unsigned NOTIFY from a primary's address; that only makes it ask, and the transfer itself is signed.
  - **A secondary's converge ends only when it has what its primaries have.** It asks each primary for a newer zone and waits for that serial, and fails if it doesn't come. A running secondary answers with its old copy until the zone expires, so an answer alone doesn't show that transfers work. Equal serials don't either, so with a transfer key it also transfers one zone from each primary, signed. A primary that doesn't answer is left out, and the run says `NOT COMPARED`.
  - **Every converge makes sure that named has read its files:** when one is newer than named's last look at its configuration, for example after a run that stopped halfway, it reloads named.
  - **A primary that can't be reached** doesn't stop a secondary's converge: the secondary keeps the transfer key it has, and the run says `KEY KEPT`. Without a key of its own it stops.
  - **Turning signed transfers on or off,** and a rebuilt primary, **SHOULD** be converged in one run over all DNS VMs: the primary's tasks come first, and all of them reload in the same step ([steps](../runbooks/converge-dns-server.md#7-sign-the-zone-transfers)).
  - **Outside secondaries:** a DNS server that this configuration doesn't manage, such as hardware being replaced that still serves a name-server address, is listed in `dns-server.yaml` under `outside_secondaries` (name, address, reason). Every DNS server here, primary or secondary, answers its queries, allows it to transfer, sends it NOTIFY and lets it through the firewall, and a seed's serial is also above its serial. A primary with a service address notifies it from that address, which is the one it knows as its primary; without that, it would ignore the NOTIFY. The entry is temporary: it goes when a server the configuration manages takes over. An address there **MUST NOT** also be a VM's or a physical DNS host's address or service address.
- **DNSSEC** is off unless a profile sets `dnssec_policy` to one of BIND's built-in policies: `default` signs, and `insecure` takes a signed zone back to unsigned in steps. A zone **MUST** go through `insecure` before `none`, so that validators never see its signatures vanish at once. `none` **MUST** be set only once the zone is served unsigned and every DS record and trust anchor for it is gone, and the keys have been moved out of the key directory. The primary signs inline: its zone file and RFC2136 updates stay unsigned, and secondaries transfer and serve the signed zone. Signing needs exactly one `dns-primary`, because each primary would make keys of its own. The primary's signing keys have one copy, on the first `dns-secondary` ([the signing keys](#dnssec-signing-keys)). The converge refuses `none` while the key directory still holds keys: the zone goes through `insecure` first. Under `insecure` a zone that has been signed for some days stays signed until named is told for its key that no DS record exists (`rndc dnssec -checkds … withdrawn`), also if there never was one; named then takes about a day. After `none` the primary serves the lower serial of its unsigned file, so each secondary **MUST** fetch the zone again (`rndc retransfer`); the converge names each zone whose serial is ahead of its primary's. The operator's steps are in [Stop signing the zones](../runbooks/converge-dns-server.md#8-stop-signing-the-zones).
  - **Publishing trust:** validators trust a zone only through a DS record in its parent or a trust anchor of their own; that choice belongs to the configuration. A DS record or trust anchor **MUST** be published only after the validation has passed on every host in `dns_servers`, primary and secondaries, with the policy in place. That validation also checks that each zone has a whole signing key, and that the copy has the same ones and no others; without a copy, a DS record or trust anchor **MUST NOT** be published. A rebuilt primary signs with the keys it had, so they stay right. If new keys are made all the same, every DS record and trust anchor **MUST** be replaced before any resolver validates against it: until then, resolvers answer SERVFAIL for the whole zone.
  - <a id="dnssec-signing-keys"></a>**The signing keys and their copy.** Each converge of a primary that signs hands its key files to the first `dns-secondary`, over Ansible's login and without showing them. There they lie in `/var/lib/grumpylab-dnssec-keys`, which only root can read; named on the secondary never gets them. They **MUST NOT** be put in a repository, Secrets Manager, a process argument, any output, or a temporary file outside the two key folders.
    - **A rebuilt primary gets them back** before named there first loads a zone.
    - **A secondary that can't be reached** doesn't stop a primary that has its keys: it goes on signing, the run says `SIGNING KEYS NOT COPIED`, and the validation fails until a later converge has copied them. A primary without keys stops and says why, under `default` before named could make new ones, and under `insecure` before the zones would lose their signatures at once.
    - **A copy that is older than the primary's keys** is brought up to them at each converge, as long as the two have a key in common for the zone. If they have none in common, the converge stops, names the zones, and changes the keys on neither side.
    - **A key file that is no good never goes into the copy.** The converge stops and names the file when a key on the primary is empty, cut off or has no private half, or when a file holds another key than the kept one of the same name. A key counts as there only if both its halves are whole. A private half may lack up to three zero bytes at its beginning, because BIND 9.18 leaves them out. A primary without keys also stops when the copy is no good.
    - **The converge never deletes or replaces a whole key on the primary,** and never deletes one in the copy.
    - **New keys on purpose:** when the kept keys are lost or nobody trusts them, `DNS_NEW_SIGNING_KEYS=1` lets one run go on. It **MUST** be given on the command line of that run; set anywhere else, the converge stops. The run names the zones that get new keys. The old ones stay in the copy, and every converge and the validation say `OLD SIGNING KEYS IN THE COPY` until they are moved out, because a rebuilt primary would get both back ([steps](../runbooks/converge-dns-server.md#after-new-signing-keys)).
    - **The weak point:** if both servers are lost at once, so are the keys, unless a backup of one of the machines has them. And whoever is root on that secondary can sign the zones.
- **Resolver settings,** with recursion on. The reasons and measurements are in the [role's README](../../orchestration/ansible/roles/bind9_server/README.md#recursion-without-ipv6).
  - named asks other servers over IPv4 only. `bind9_server_query_ipv6` **MUST** be true only on a host with working IPv6 to the internet, together with `ufw_firewall_ipv6`: otherwise some first lookups fail while the cache is cold.
  - The cache is limited to `bind9_server_max_cache_size` (`512m`), which **SHOULD NOT** be 100 MB or lower.
- **Own addresses between the servers:** transfers and NOTIFY between the DNS VMs use the VMs' own addresses, never a service address, so their access lists and firewall rules name those.
- **The OS family:** a DNS server **MAY** run on a Debian- or a RedHat-family host, and a pair may mix them. What differs is in the [role's README](../../orchestration/ansible/roles/bind9_server/README.md#debian-and-redhat).
- **The firewall** is the family's own: `ufw` on Debian ([`ufw_firewall`](../../orchestration/ansible/roles/ufw_firewall/README.md)), firewalld on RedHat ([`firewalld_firewall`](../../orchestration/ansible/roles/firewalld_firewall/README.md)). Both **MUST** allow the same: SSH, and port 53 (TCP and UDP) only from the profile's `query_sources` and the other servers' addresses. What was allowed for sources or peers that were removed goes on the next converge.
- **The converge** refuses to run in production while a DNS VM's address, the SOA RNAME, or the recursion or forwarders setting is empty (`forwarders: []` is a set value: no forwarders). On the first build, the primary is converged and validated before the secondary, which waits for its first zone transfer. `LIMIT=<name>` limits a run to one VM; `--limit` doesn't work, because it applies before the playbooks add the VMs. Tags narrow a run: `baseline`, `firewall`, `dns`. The primary makes its update key itself, and a run stops when the key it has isn't the one the settings name.
- **Check mode on a fresh VM** previews the baseline only. The firewall and BIND roles end after their package step and print `NOT PREVIEWED` with what is missing, and the run must still end with `failed=0`. A sandbox guest shows the rest.
- **The validation** (`make validate SERVICE=dns`) changes nothing; it uses `become` on the servers to read the key and check the configuration. `make dns-serials` needs no login: it asks every DNS server, the outside secondaries too, for each zone's serial, and fails when one differs or a server doesn't answer. `WAIT=30` gives a change up to 30 seconds to arrive.
  - **On the server:** `named` runs and is enabled, and `named-checkconf -z` passes. Each zone's SOA names the configured primary. A zone transfer to localhost serves every record in the octoDNS source, and recursion is refused when it is off.
  - **From each host in `validate_clients`:** the SOA and the `validate_names` records over UDP and TCP, matching the source, and the same recursion check.
  - **On each secondary:** every zone's SOA serial and records match each primary's. The records are compared by a transfer from the primary, so a primary seeded below the secondary's serial, which the secondary never transfers, fails even when the serials happen to match.
  - **With a DNSSEC policy:** each zone is served with RRSIG records, and `delv`, a validating resolver given the zone's own key-signing keys as trust anchors, reports each zone's SOA as fully validated. In the sandbox, `-e dns_server_dnssec_policy=default` turns signing on for the run. On each sandbox server, a second, validating named, with the primary's key-signing keys as trust anchors, also asks the server for each zone's SOA, and its answer must carry the `ad` flag: on a secondary, that shows the zone it transferred is served signed and validates.
  - **With recursion on, from a source outside `query_sources`:** the server **MUST** refuse recursion, what its cache holds, and its own zones. The validation asks from `127.0.0.2` on the server itself, so no firewall answers in its place.
  - **With recursion on:** each of `validate_outside_names` must resolve at the first try, and `validate_broken_dnssec_name` must be refused by DNSSEC validation. A failure lists the names that resolved later and those that never did. Names that resolve later usually mean that named runs out of queries while its cache is cold ([Recursion without IPv6](../../orchestration/ansible/roles/bind9_server/README.md#recursion-without-ipv6)). Cached names prove less, and a reload keeps the cache, so a test of the resolver settings clears it first with `rndc flush` (Tier 3 in production).
- **In the sandbox** (Tier 2), the same playbooks run through `make sandbox-converge` with the `sandbox` profile: query sources from the nested NAT subnet, and an update key that the primary guest makes, as in production.
  - Each run names the infra VM that the guest stands in for, whose `roles` it takes, and its peers' NAT addresses: `-e infra_vm=… -e dns_server_peers=…`. Without them a guest is a lone primary. `-e dns_server_sandbox_forwarders=<resolver>` turns recursion on for both playbooks, through a resolver that the sandbox's firewall lets out; full recursion can't be rehearsed there.
  - Guests are named `sbx-dns-*` and destroyed after the test. From a worktree of the core, these run in the toolbox. Make finds the operator `.env` and the agent keys in the configuration's main checkout, which `GRUMPYLAB_CONFIG_DIR` names, or the keys in an agent host's fetched set.
  - `--check` on a fresh guest previews the baseline only. After the first converge it must report `changed=0`.
  - On the sandbox primary, validation also applies and removes a TSIG-signed RFC2136 update, and checks that an unsigned one is refused. Those checks write to the zone, so they never run against production. The secondary's serial check runs after them, so it also shows that NOTIFY carried the update.

  ```bash
  make sandbox-create SANDBOX_ARGS='dns-p --ttl 4'
  make sandbox-create SANDBOX_ARGS='dns-s --ttl 4'
  make sandbox-ssh-config                                                         # note both NAT addresses
  P='-e infra_vm=infra01 -e dns_server_peers=<sbx-dns-s address>'
  S='-e infra_vm=infra02 -e dns_server_peers=<sbx-dns-p address>'
  make sandbox-converge SANDBOX_ARGS="sbx-dns-p converge-dns-server.yml --group dns_servers $P"
  make sandbox-converge SANDBOX_ARGS="sbx-dns-s converge-dns-server.yml --group dns_servers $S"      # waits for the first transfer
  make sandbox-converge SANDBOX_ARGS="sbx-dns-p converge-dns-server.yml --group dns_servers $P"      # changed=0
  make sandbox-converge SANDBOX_ARGS="sbx-dns-s converge-dns-server.yml --group dns_servers $S"      # changed=0
  make sandbox-converge SANDBOX_ARGS="sbx-dns-p validate-dns-server.yml --group dns_servers $P"
  make sandbox-converge SANDBOX_ARGS="sbx-dns-s validate-dns-server.yml --group dns_servers $S"
  make sandbox-converge SANDBOX_ARGS='sbx-dns-s validate-dns-server.yml --group dns_clients -e dns_server_validate_address=<sbx-dns-p address>'
  make sandbox-list
  make sandbox-destroy SANDBOX_ARGS='<VMID>'                                     # each guest
  ```

#### LDAP servers

OpenLDAP runs on the VMs with the `ldap` role in the configuration's `hosts/infra/infra-vms.yaml` (in the example lab, `infra01` and `infra02`), configured from its `metadata/config/private/ldap/directory.yaml` by the [`openldap_server`](../../orchestration/ansible/roles/openldap_server/README.md) role. Moving a directory from older servers is an installation's own migration plan. The operator's steps are in the runbooks [Converge the LDAP servers](../runbooks/converge-identity-server.md) and [Respond to an identity server outage](../runbooks/identity-outage-response.md).

- **Both servers hold the same directory and accept changes.** Each copies from the other over LDAPS. Clients list both, with the first service name (`ldap<NN>` from `01`) first, so that changes go to one server while it is up.
- **Ansible owns the configuration, not the directory.** A converge never creates, changes or deletes an entry. People and groups change through LDAP.
- **Clients** use LDAPS on 636, or StartTLS on 389 while old clients need it. They share one bind account (`cn=service-bind` in the example lab; [rules](./access-specification.md#the-directory-ldap)). The DMZ is refused. Anonymous access is refused, and so is a password sent without encryption.
- **No login on the servers uses the directory.** They stay reachable with local accounts when LDAP is down, and the validation checks this.
- **BIND on the same VM is left alone.** The playbook applies the same baseline as the DNS servers' and adds only its own firewall rules.
- **The converge** refuses to run in production until the `DECIDE` and `DISCOVER` values in `directory.yaml` are set. It also stops if `LDAP_READER_DN` differs from `reader_dn` there.
  - `LIMIT` limits a run to one server; `--limit` doesn't work. Without it, the servers are converged one after the other, and a failure stops the run before the second.
  - The converge applies the base too. Tags narrow a run: `baseline` (or one base role's name), `firewall`, `ldap`.
  - A converge that changes slapd's configuration restarts slapd, for about a second, and up to 7 during a first converge. BIND is not restarted. If slapd doesn't start, the previous configuration is put back and the run fails.
  - On a VM without OpenLDAP, check mode ends that role after its package step and prints `NOT PREVIEWED` with what is missing. The same goes for the firewall if `ufw` is missing. The run must still end with `failed=0`.
- **A new server** starts with a temporary certificate that nothing trusts, so the servers don't replicate until the real one is installed. It also has no entries. An empty directory isn't backed up, so the daily backup fails until the directory is loaded (`grumpylab-ldap-load`) on one server, which the other copies.
- **The validation** (`make validate SERVICE=identity`) changes nothing. On each server it checks:
  - slapd runs;
  - the certificate that slapd sends is trusted by the system's CAs, covers the VM's name and every service name, and lasts at least `tls_min_days` more;
  - LDAPS and StartTLS work;
  - anonymous access and passwords without encryption are refused;
  - both servers have the same `contextCSN` (the last change each has seen);
  - the last backup is under 26 hours old;
  - the host's own logins don't use the directory;
  - `named`, if present, still answers.

  An empty directory fails it.
- **A new directory** comes from one command, `make identity-bring-up`: the converge of every server, their certificates, the base with `ou=People`, `ou=Groups` and the three service accounts on the first server, the copies, the first backups and the validation. It **MUST** run only from a terminal of the operator's toolbox, and asks for a typed word before the first change and before each certificate.
  - It **MUST** refuse, and change nothing, when any server holds entries, doesn't answer or can't be read. The one exception is its own unfinished run, and then it neither converges nor loads any more: it waits for the copies, backs up and validates.
  - It knows its own run by a note that the loading leaves before slapd starts, with the directory's `contextCSN`. Every change moves that mark. So once a person was added or a password was changed, the directory is one in use, and the command refuses. The note goes when the validation has passed.
  - A server is empty only when it has no slapd, or when slapd's configuration and every database that this names were read and have no entry. A database that can't be read or that slapd's account can't open is never "empty", nor is one in slapd's usual folder that no configuration names.
  - A server that was lost isn't replaced this way: the command refuses, and names the steps.
- **The load program** (`grumpylab-ldap-load`) **MUST** read the directory before it replaces it, once more after slapd has stopped, and stop without a change when it can't. Without `--replace` it refuses a directory with entries. When it is stopped or fails, it puts back what was there.
- **Restoring:** restoring one server alone does nothing, because the other one still has the newer entries and sends them back. Going back to a backup is done on both servers: the first from the backup, the second emptied so that it copies the first. Every change since that backup is lost. A lost server is rebuilt and copies the directory from the other, about 200 entries a second in the sandbox. Backups live on the servers, so an installation **MUST** keep a copy off both servers before it relies on them. A replaced database is kept on the server until the result is confirmed; it holds password hashes.
- **When neither server answers**, only the directory is missing:

  | Stops | Keeps working |
  |---|---|
  | Logins with personal directory accounts, on hosts that use them | Every local account: Ansible's login, `agent-ro`, `agent-rw`, and `agent` on the agent VMs ([rules](./access-specification.md)) |
  | Admin logins with a directory account in the web interfaces of Proxmox and the firewalls, once those use the directory | The built-in administrator of physical devices and the firewalls, and Proxmox's own `pam` logins |
  | Services that look people up through the shared bind account | The directory servers' own logins, which never use the directory |
  | Changes to people and groups | The agent VMs, which **MUST** work while LDAP is down |

  The server with the newest data comes back first, and the other copies what it missed. The second is never restored from its own backup while the first runs.
- **Certificates:** each server has its own certificate and key, from [`cert_get_put`](#certificates). The names in it are the VM's own name plus `tls_service_names` in `directory.yaml`, and they are public, in the certificate logs. `renew_before_days` is earlier than `tls_min_days`, so the validation fails only when a renewal did. slapd reads its certificate only at start, so an install restarts it. LDAP needs neither the internet nor the host that runs `cert_get_put`; only getting a certificate does, and that can be a one-off run from any Podman host.
- **In the sandbox** (Tier 2), the same playbooks run through `make sandbox-converge` with the `sandbox` profile. It brings a throwaway CA (a root and an intermediate, like a public one) and passwords, kept in a private temporary directory in the toolbox, and an invented directory of 600 people. `identity_server_seed=true` loads that directory on one guest, and the other copies it. `make sandbox-identity-bring-up SANDBOX_ARGS='sbx-ldap-a sbx-ldap-b'` runs the row of `make identity-bring-up` on two guests instead, without the typed words and without Let's Encrypt. To test next to BIND, the guests are first converged as [DNS servers](#private-dns-servers). Validation in the sandbox does more:
  - it makes a backup;
  - it adds and deletes an entry on each server, to see the change reach the other;
  - from the client guest, it shows that the bind account finds a person, gets no password hash, and can't change anything, its own password included.

  ```bash
  make sandbox-create SANDBOX_ARGS='ldap-a --memory 2048 --ttl 4'
  make sandbox-create SANDBOX_ARGS='ldap-b --memory 2048 --ttl 4'
  make sandbox-ssh-config                                                # note both NAT addresses
  A=sbx-ldap-a:<address of a>; B=sbx-ldap-b:<address of b>
  G='--group identity_servers'
  make sandbox-converge SANDBOX_ARGS="sbx-ldap-a converge-identity-server.yml $G -e identity_server_peer=$B -e identity_server_seed=true"
  make sandbox-converge SANDBOX_ARGS="sbx-ldap-b converge-identity-server.yml $G -e identity_server_peer=$A"
  make sandbox-converge SANDBOX_ARGS="sbx-ldap-a validate-identity-server.yml $G -e identity_server_peer=$B"
  make sandbox-converge SANDBOX_ARGS="sbx-ldap-b validate-identity-server.yml --group identity_clients -e identity_server_peer=$A"
  make sandbox-destroy SANDBOX_ARGS='<VMID>'                            # each guest
  ```

#### Lab watcher

One host, the only one in the inventory group `lab_watcher`, shows on a page which hosts and services fail. It is converged by the [`lab_watcher`](../../orchestration/ansible/roles/lab_watcher/README.md) role (`make watcher-converge`, Tier 3) from `metadata/config/private/watcher.yaml`, and checked by `make validate SERVICE=watcher`, which changes nothing.

- **Its files** are in the [pod layout](#the-pod-layout), so its host is one of the Podman hosts and has the entry `lab-watcher`: `config/` and `data/` on the host's own disk, because the watcher runs while the network storage is down. `make podman-converge` comes first and makes the folders. The account's number is the entry's.
- **Its database has a copy** in `export/`, made every hour once there is a share. A copy that wasn't made is a failure of its service, and root gets a mail. The validation refuses one that is older than two hours.
- **Every host is watched or left out with a reason.** Each host of the inventory groups in `watched.groups` gets a check, and so do each DNS server and each directory server. `make config-validate` refuses a host that is neither in those groups nor under `not_watched`. Other checks are listed in `checks`.
- **DNS is checked by its answer.** Each DNS server **MUST** give the right address for a host of our own zone (`dns.inside`), which **MUST** have a single A record, because Gatus compares only one. With `dns.outside` it is also asked for a name outside the lab each minute, so that query leaves the lab; without it, none does.
- **A check's key is fixed.** It is `<group>_<name>`, and dashboards and alarms depend on it, so the way the names are made from the configuration **MUST NOT** change. A name follows the configuration: when a host or server is renamed, its check starts again without its history, and the same pull request **MUST** change what names the old key.
- **Certificates count.** A check over TLS verifies the certificate and fails 14 days before it expires (`days` for another number). No setting turns this off. A redirect isn't followed, so the certificate is always that of the server in the check.
- **The page has no login**, and shows which hosts and services exist. Only the networks in `page_from` reach it, over TLS. nginx refuses everyone else, and every request that isn't a read. So does the host's firewall, where it is on: the playbook adds its own rules, and **MUST NOT** turn a firewall on or change other rules. Where it is off, the playbook says so. Gatus itself listens on the host's own `127.0.0.1` only. The page **MUST NOT** show an address or an error text, and a check **MUST NOT** hold a secret.
- **Metrics** (`metrics`) are off by default. Switched on, only the single addresses in `metrics.from` read them, over the same TLS.
- **E-mail** (`email`, with `from` and `to`) is off by default. The watcher hands an alert, and its end, to its own host's [mail relay](#mail) at `127.0.0.1`, without a login, and so needs no secret. Its host **MUST** be in `mail_relays` and `to` in the hub's `recipients`. From the host to the hub the mail isn't encrypted. While the watcher's host, its relay or the hub is down, no alert about that goes out.
- **Nothing outside the lab is needed.** The watcher **MUST NOT** report to an outside service, and only `dns.outside` makes it ask for anything outside. It can't report the failure of its own host.

#### Package cache

One host, the only one in the inventory group `package_cache`, runs a cache for the packages of every distribution ([its image](https://github.com/grumpyLab/grumpyLab-container-apt-cacher-ng)). The settings are in `metadata/config/private/package-cache.yaml`: `make package-cache-converge` (Tier 3) sets the cache up, and `make validate SERVICE=package-cache` checks it and shows how full it is.

- **Every maintained distribution.** The file **MUST** list each distribution of the [image catalog](../../metadata/virtual-machines/images/cloud-images.yaml), and Proxmox VE where the inventory has its nodes, or name it in `without` with the reason; `make config-check` refuses a gap. The framework knows where Debian, Ubuntu, Rocky Linux and Proxmox VE come from ([list](../../orchestration/ansible/playbooks/filter_plugins/package_cache.py)). Any other source is an entry in `sources`, without a new image.
- **What no list names goes past it.** The cache refuses such a server or folder, so a host **MUST** ask for it directly.
- **A host never depends on it.** When the cache doesn't answer, or answers with an error, a host **MUST** fetch directly, without anybody's help, and a bootstrap **MUST NOT** need the cache. For apt, a small program on the host asks the cache for the first address that apt wants from a server, and answers which way to take for that run; dnf has the distribution's server as the second address. A run that is under way when the cache fails can break off on Debian and Ubuntu; the next one goes directly.
- **The switch is per distribution.** `used_by` names those whose hosts ask the cache, and the base sets it on the hosts. A distribution that is taken out again goes back to direct fetching at the next converge, which takes away only what the role wrote.
- **The packages stay signed.** A host checks its distribution's signature as before, so the cache can't slip in a package.
- **Its files** are in `config/` and `cache/` of the [pod layout](#the-pod-layout), both on network storage, and no setting names a folder. Its host is one of the Podman hosts and has the entry `package-cache`, and `make podman-converge` comes first. Without the storage it doesn't run, and an emptied `cache/` is a normal start.
- **It is removed with one command,** `make package-cache-remove` (Tier 3): the container, its definition and its rules in the host's firewall. Its folders **MUST** stay unless `FOLDERS=1` asks for them too.
- **Who may use it** is `clients`, for the cache itself, and the same networks in `podman/services.yaml` for the host's firewall; `make config-check` compares the two.
- **How large it gets** is `cache_max_gb` of its entry. Beyond that the packages go that nobody has fetched for the longest time. The validation shows how often that happened, and how recently those packages had been fetched: if that is only some days, it is too small.

#### Mail

The lab only sends mail: alerts and reports of its hosts and containers. Each host of the inventory group `mail_relays` hands its mail to the hub ([`mail_relay`](../../orchestration/ansible/roles/mail_relay/README.md), `make mail-relay-converge`), and the hub, on the one host of the group `mail_hub`, hands it to an outside provider ([`mail_hub`](../../orchestration/ansible/roles/mail_hub/README.md), `make mail-hub-converge`). Both are Tier 3, with their settings in `metadata/config/private/mail.yaml`. `make validate SERVICE=mail-hub` changes nothing.

- **Every host sends mail or is left out with a reason** (`left_out`); `make config-validate` refuses any other. Sandbox guests **MUST NOT** get the real hub or provider.
- **The hub's files** are in the [pod layout](#the-pod-layout), all on the host's own disk, because a message that the network storage is down has to get out: `config/`, `secrets/` with the provider's login, which the hub can read and not change, and `data/` with the waiting mail. Its host is one of the Podman hosts and has the entry `mail-hub`, and `make podman-converge` comes first. An old copy of the waiting mail **MUST NOT** be started again.
- **The hub sends only over verified TLS,** to the server that `provider` names, and logged in. Otherwise the mail **MUST** wait.
- **The hub takes mail only from the hosts in `mail_relays`,** and only for the single addresses in `recipients`. That list has no default: without it, nothing goes out.
- **Inside the lab the mail isn't encrypted,** from the host to the hub, and there is no login: the hub knows a host by its address only. So every program and container on such a host can send to `recipients`.
- **The firewall:** both playbooks add only their own rules, and **MUST NOT** turn a firewall on or change other rules. Where it is off, they say so; the hub's own list still holds.
- **A failed mail comes back** to `return_address`, which is also the sender that the provider sees. It needn't be in `recipients`. The visible sender stays the host's own. A returned mail that is refused too **MUST NOT** make another one; the hub keeps it for two weeks, and the validation fails while there is one.
- **The login** comes from the secrets that `provider.user_env` and `provider.password_env` name. Both **MUST** be in the secrets catalog, and only the hub can read the files.
- **A host's relay** serves only the host itself and the container network that `containers` names. While the hub is down, the mail waits on the host.
- **Root's mail** goes to `root_to`, and with it that of cron, at and the package updates.
- **A service of ours that a timer starts** **SHOULD** tell root when it fails, once for each outage, and once when it works again (role [`service_messages`](../../orchestration/ansible/roles/service_messages/README.md)). After these two mails it stays quiet for twelve hours: it only counts further failures, and the first one after the pause sends a mail that names their number. The mail names the host and the service, and **MUST NOT** hold what the service said. The weekly rebuild of the automation hosts' image does so.

#### Ansible on the automation hosts

The hosts in the inventory group `automation_hosts` run playbooks with one command, `run-playbook`, which the [`playbook_runner`](../../orchestration/ansible/roles/playbook_runner/README.md) role sets up (`make playbook-runner-converge`, Tier 3) from `metadata/config/private/playbook-runner.yaml`. Who may use the key, and how it is made, is in the [access specification](./access-specification.md#ansibles-login-and-rundeck).

- **The toolbox's Ansible.** The container **MUST** have the same Ansible, collections and Python packages as the toolbox. Both images install them from one list with exact versions, [`ansible-requirements.txt`](../../services/containers/bootstrap/podman-compose/ansible-requirements.txt), and nowhere else. The certificates' collection is in it too, at the full commit in the configuration's `certificates-collection.yaml`; the image **MUST NOT** be built with a branch or a tag. It has nothing more: no Terraform, no secrets manager client.
- **Security updates.** Each host **MUST** build the image again every week, with the newest base image and Debian packages and the same Ansible. A build that fails leaves the old image in use, and the runs say so once it is 14 days old.
- **A preview unless told otherwise.** Without `--apply` a run only shows what would change.
- **The right core.** A run **MUST** use the core at the configuration's `core.ref`, and refuses another commit and an edited checkout.
- **Pinned host keys only.** The [rules for host keys](#ssh-host-keys-in-ansible-runs) hold here too, and no option of the command changes them.
- **Read-only, and no secret.** The container sees the key and both checkouts read-only and gets no secret for playbooks. Each one that a job needs is a decision of its own.
- **Where its files lie.** What the container gets follows the paths of the [pod layout](#the-pod-layout): the key in `/local/pods/playbook-runner/secrets/`, both checkouts in `/local/pods/playbook-runner/config/`. Nothing else of the layout holds here, because the command runs on several hosts: no entry, no note, and the runner's own role sets the folders' owners and modes. The deploy key, Git's `known_hosts`, the locks and the kept output belong to `run-playbook`, a program of the host, and stay outside.
- **No new key by accident.** With a key in an old place and none in the new one, the converge **MUST NOT** make one, because every host would refuse it. It stops and names the command that [moves it](#moving-an-installation-into-the-layout).
- **One run at a time** on each host. A converge of the host stops while a run is going on, and no run starts until the converge has ended well. A container left over from a power cut is removed by the next run, one that still runs never.
- **The output is kept** on the host for 90 days, for root only, because a preview can show what a file holds. Without a terminal, as from a schedule, the command **MUST NOT** print it anywhere else. The command ends with Ansible's exit code.

#### LDAP clients

Hosts with personal directory logins are in the inventory group `ldap_clients`. They are converged by the [`ldap_client`](../../orchestration/ansible/roles/ldap_client/README.md) role (`make ldap-client-converge`, Tier 3) and checked by `make validate SERVICE=ldap-client`, which changes nothing.

- **Never on a directory server or an agent host.** The role refuses a host in `identity_servers` or `agent_hosts`, and a host that has slapd or the agent host's status settings: those hosts **MUST** keep working while the directory is down.
- **sssd over LDAPS only**, to every URI in `directory.yaml`, with the server's certificate checked against the system's CAs (`ldap_tls_reqcert = demand`). It looks people up with the shared bind account, whose password comes from the environment variable that `identity_client.bind_password_env` names. Its configuration holds that password, so it is root's alone (`root:root`, `0640`: Debian's sssd unit adds group read at every start, and group root holds no one else).
- **Local accounts first.** Each account database reads `files` first and `sss` last, and PAM checks a local password before the directory's, so a local login never waits for the directory and no directory entry can shadow a local account. Only IDs `65536-99999` come from the directory ([allocation](./access-specification.md#account-uid-and-gid-allocation)). An installation whose people have older numbers **MAY** lower the first one with `identity_client.min_id`, to 1001 at the lowest.
- **While the directory is down,** local accounts log in as before, and a person who logged in on the host before can log in again (cached credentials). A login by key keeps no password: sudo works then only for somebody who has used their password on this host before.
- **Homes on a share:** where the directory puts them on network storage, `identity_client.homes` names the share (`source`) and where it is mounted (`mountpoint`). autofs mounts it when somebody needs it and unmounts it after a minute without use. The mount **MUST** wait for a silent storage server (`hard`), because one that gives up loses writes. File locks in a home hold on that host only (`nolock`): two logins of one person on two hosts can't lock each other out. For POSIX locks, which SQLite uses, that is so with `local_lock=posix` too. Locks over NFS would need three programs that listen on the host for the storage server. So while the storage is down, a login takes about ten seconds and starts in `/`, without the home; it waits for the storage only where the share was in use when that went silent, or up to about a minute before. Logins without a home there, Ansible's and the agents' among them, don't touch the share. A home **MUST NOT** be made on the host's own disk instead.
- **While sssd itself is down,** stopped or crashed, local accounts still log in, by password and over SSH by key, Ansible's own login included. pam_sss refuses any account it cannot check (`default=bad`), so `account sufficient pam_localuser.so` **MUST** come before it in `common-account`. Debian's `sss` profile puts it there; the converge and the validation both stop without it.
- **Who may log in** is decided per host, by directory group. `identity_client.login_groups` maps inventory groups and host names to lists of directory groups. A host admits the members of every entry that names it or one of its inventory groups (sssd's `access_provider = simple` with `simple_allow_groups`).
  - The rule is deny by default: a host with no group gets `access_provider = deny`, so no directory person can log in there. `permit` **MUST NOT** be used.
  - Production refuses to converge while `login_groups` is undecided (`null`, `DECIDE`), or names no group for the host. Which groups go on which hosts is the operator's decision.
  - **A key is an inventory group or an inventory host name without dots,** such as `app01`. A host whose inventory name is a full name (`app01.lab.example.net`) can only be covered through one of its groups. `make config-validate` refuses a key with a dot, and warns about one that names nothing in the inventory, because it would let nobody in.
  - **Membership is direct only.** The directory's groups are `posixGroup` entries with `memberUid` (`ldap_schema = rfc2307`), so a group can't contain another group: each person **MUST** be listed in a group that `login_groups` names. The same goes for `admin_group`.
  - The rule applies to directory accounts only: local accounts log in as before, also while sssd is down.
  - The admin group's sudo rule doesn't admit anyone by itself: an admin must also be allowed to log in on the host.
- **Admin rights** come from one directory group, `identity_client.admin_group`: its members get sudo with their own password. `""` gives nobody sudo. Until it is decided (`null`, `DECIDE`), the production converge refuses to run.
- **SSH** is not changed. A person's key comes from their entry in `operators.yaml` ([operators](./access-specification.md#operators)); whether SSH takes a password from others is the base's setting.
- **In the sandbox,** a client guest uses a sandbox LDAP server, its throwaway CA and bind password, and the invented group `sbx1` as the admin group. The sandbox allows only the group `sbx1` (`-e ldap_client_sandbox_login_groups=` with no value tests deny-all). The validation checks the rendered access rule. It then logs the allowed person in, refuses a wrong password, denies the person outside the group, and logs a local account in, checks sudo for the admin group's member and another person, and puts the directory out of reach to show that a local account still logs in, and that the earlier person still logs in if allowed, from the cache. Then it stops sssd, and later kills it with SIGKILL, leaving its sockets behind; each time the local account must log in by password and over SSH by key. It puts the guest back afterwards.

  ```bash
  make sandbox-create SANDBOX_ARGS='ldap-a --memory 2048 --ttl 3'
  make sandbox-create SANDBOX_ARGS='client --ttl 3'
  make sandbox-ssh-config                                                # note the server's NAT address
  A=sbx-ldap-a:<address of a>
  make sandbox-converge SANDBOX_ARGS="sbx-ldap-a converge-identity-server.yml --group identity_servers -e identity_server_seed=true"
  make sandbox-converge SANDBOX_ARGS="sbx-client converge-ldap-client.yml --group ldap_clients -e identity_server_peer=$A"
  make sandbox-converge SANDBOX_ARGS="sbx-client validate-ldap-client.yml --group ldap_clients -e identity_server_peer=$A"
  make sandbox-destroy SANDBOX_ARGS='<VMID>'                            # each guest
  ```

#### Proxmox VE nodes

A standalone Proxmox VE hypervisor has no platform role yet, so [`converge-proxmox-node.yml`](../../orchestration/ansible/playbooks/converge-proxmox-node.yml) is the [base](#base-configuration) with its exceptions for hypervisors, followed by the read-only validation. The operator's steps are in the runbook [Converge a Proxmox VE node](../runbooks/converge-proxmox-node.md); patching is in [Test Proxmox VE updates](../runbooks/test-proxmox-patches.md).

- **[`converge-base.yml`](../../orchestration/ansible/playbooks/converge-base.yml) with `base_hosts: proxmox`:**
  - `agent_accounts`: `agent-ro` and `agent-rw`, with keys accepted only from the jump hosts;
  - `common_baseline`: the baseline packages (Debian 13 without `software-properties-common`), sshguard with its whitelist, the jump hosts exempt from sshd's per-source penalties, and the time zone;
  - `local_users`;
  - `qemu_guest_agent`, which does nothing on bare metal.
- **On a hypervisor,** `cloud_init_base` is skipped, unattended upgrades stay off because nodes are patched in stages, and the play first checks that `pveversion` runs.
- **[`validate-proxmox.yml`](../../orchestration/ansible/playbooks/validate-proxmox.yml)** (`make ansible-validate-proxmox`) checks the node against `hosts/hypervisors/proxmox-standalone-nodes.yaml` and changes nothing. It checks:
  - the management address;
  - each bridge and its address;
  - each storage, active, with the shared NFS datastore mounted;
  - the Proxmox VE major version.

  It uses `become` on the node to read `pvesm`. A failure means that the metadata or the node is wrong.
- **The connection:** `make proxmox-converge` and `make ansible-validate-proxmox` connect as `agent-rw` through the jump host, with the node's pinned host key. `agent-rw` has root on a node only while an [elevated-access grant](./access-specification.md#elevated-access) is open there, and each converge stays Tier 3. A converge **MUST** name one node with `LIMIT`, and `make` refuses it otherwise; the validation without it covers every node. Every task is safe to repeat. Tags narrow a run: `baseline`, and each role's name.
- <a id="directory-logins-on-proxmox"></a>**Directory logins** are off unless a node's section in `proxmox-access.yaml` has an `ldap_realm` (name, group, directory group, role). `make proxmox-ldap-realm LIMIT=<node>` (Tier 3, with a grant, for the preview too) then sets them with the [`proxmox_access`](../../orchestration/ansible/roles/proxmox_access/README.md#directory-logins) role:
  - an LDAP realm with the first two servers of `directory.yaml`, over LDAPS with the certificate checked, and with the shared bind account;
  - a group on the node with the role on `/`, its only one there: another role of the group on `/` is taken away. And a login `<name>@<realm>` for each member of the directory group. The role reads the members itself, because the directory's groups are `posixGroup` entries, which Proxmox's own realm sync can't follow. Nobody else has a login in the realm, so nobody else gets in.
  - Who has left the directory group is taken out of the node's group and switched off. **A change of the group reaches a node only with the next run,** so a run **MUST** follow at once when somebody leaves.
  - If the directory gives no answer, or the group is empty or missing, nothing is changed.
  - `root@pam` and every login of another realm **MUST** stay as they are: a node **MUST NOT** depend on the directory, whose servers run on the nodes. The realm is never made the default one.
- **In the sandbox** (Tier 2), a nested Proxmox VE guest needs about 4 GiB of memory from the sandbox's guest quota. Its disk is the template's, enough for the system alone; a test that puts VMs, templates or backups on the node asks for more with `--disk`. It keeps the connection that `make sandbox-converge` gives it. It has no entry in the node metadata, so the validation checks only its `local` storage and the major version. Bridges, addresses and the NFS datastore are checked on real nodes only.

  ```bash
  make template-refresh TEMPLATE_TARGET=sandbox TEMPLATE_IMAGE=pve-9
  make sandbox-create SANDBOX_ARGS='vm-pve --image pve-9 --memory 4096 --ttl 4'
  make sandbox-ssh-config
  make sandbox-converge SANDBOX_ARGS='sbx-vm-pve validate-proxmox.yml'
  make sandbox-converge SANDBOX_ARGS='sbx-vm-pve converge-proxmox-node.yml --check'
  make sandbox-converge SANDBOX_ARGS='sbx-vm-pve converge-proxmox-node.yml'
  make sandbox-converge SANDBOX_ARGS='sbx-vm-pve converge-proxmox-node.yml'    # expect changed=0
  make sandbox-destroy SANDBOX_ARGS='<vmid>'
  ```

#### Foundation converge

`make foundation-converge` converges the foundational services that a configuration lists in `metadata/config/private/foundation.yaml` (`foundation_services: [dns, dhcp, identity]`), in that order.
- **Each service** runs through its own target (`dns-server-converge`, `dhcp-server-converge`, `identity-server-converge`), with its own pinned playbook, hosts from its inventory group, and secrets. `ANSIBLE_CHECK=1` previews all of them.
- **The run MUST stop** at the first service that fails.
- **What runs:** a service the configuration doesn't list doesn't run, and a name the core doesn't know is refused before anything runs.
- **Tier:** Tier 3 on live hosts, as each service's own converge. The agent guard asks for it by its name.

---

## Deployment Workflows

### VMID allocation policy

VMIDs are readable at a glance and paired with tags: the VMID tells an operator what a VM is, and tags are the only thing tooling selects on.

| VMID | Purpose | Rule |
|---|---|---|
| `1` + last octet | Online or frequently used VMs on the primary segment | `1` followed by the last octet of the primary address, for example `infra01` (`192.0.2.53`) is `1053` and `testbed01` (`192.0.2.70`) is `1070` |
| `2` + last octet | Online VMs on the private segment (Terraform-managed) | For example `app01` (`203.0.113.42`) is `2042` |
| `6000-6999` | Agent sandbox guests, only inside the nested sandbox host ([Agent sandbox](#agent-sandbox)) | Allocated lowest free; reaped when their expiry tag passes |
| `7000-7999` | Restore and drill copies | Allocated lowest free; tagged `src-<vmid>` and with an expiry tag; removed after use |
| `8NIG` | Template test clones | Mirrors the template under test (`9101` is tested as `8101`); destroyed after the test |
| `9NIG` | Cloud image templates ([Cloud template lifecycle](#cloud-template-lifecycle)) | `N` = node digit (`1`-`3` for `node01`-`03`, `0` inside the sandbox host); `I` = the image's `vmid_slot` in [`cloud-images.yaml`](../../metadata/virtual-machines/images/cloud-images.yaml); `G` = generation slot `0`-`9`, reused round-robin |

Policy guardrails:

1. Online VMs **MUST** use the address-derived VMID; an exception (for example a VM without a static address) **MUST** be documented with the VM.
2. Template VMIDs **MUST** follow `9NIG` inside the target's `vmid_block` (`9N00-9N99`) in the configuration's `metadata/config/private/proxmox-templates.yaml`, with the test block mirroring it in `8xxx`; image slots are unique in the catalog.
3. The nodes are standalone, so a VMID only has to be free on the node a VM runs on, but the NFS dump store is shared: a VM restored onto another node (migration) **MUST** get a VMID that is free there. Address-derived IDs and the node digit in template IDs keep that true by construction.
4. Lifecycle state (`candidate`, `tested`, `current`, `retired`, `failed`, expiry) lives in tags, never in the VMID, so promotion never renumbers a template. Consumers **MUST** select templates by tags, never by VMID.

Account UIDs and GIDs follow the same idea, a reserved block per purpose: see [Account UID and GID allocation](./access-specification.md#account-uid-and-gid-allocation).

#### VM size classes

VMs are sized by class, not one by one. The classes and their figures (vCPU, maximum and minimum RAM, root disk, guest swap) are in [`size-classes.yaml`](../../metadata/virtual-machines/size-classes.yaml), their only home; the host data fields are in the [data specification](./data-specification.md#vm-size-fields).

1. Every VM of the private Terraform root **MUST** name a class in its host data. The agent sandbox host, its guests, and template build and test VMs are sized by their own configuration.
2. A VM **MAY** depart from its class only through an override in its host data that records the reason; `make config-validate` rejects one without it.
3. Root disks hold the operating system, packages, logs, and container images. Non-ephemeral data **SHOULD** live on NFS; for containers the [pod layout](#the-pod-layout) says which.
4. Memory balloons between the class's minimum and maximum. A VM starts at its minimum, so the minimum **MUST** be enough to run its workload. Turning ballooning on or off restarts a running VM.
5. A VM's sizes, its class with its overrides, **MUST** fit its node: no more vCPUs than the node has CPU threads (Proxmox refuses to start such a VM) and no more maximum memory than the node has. The node's capacity is in its host data ([fields](./data-specification.md#vm-size-fields)). `make config-validate` refuses a VM that doesn't fit unless its overrides bring it within, and lists an unknown capacity as pending, unchecked until it is read.
6. A VM's processor type **MUST** be its node's own (`host`), the default of the module `proxmox-vm`. VMs aren't moved between running nodes, so nothing needs a common, older type. The generic one hides features of the real processor and makes Linux guard against faults that the real one may not have, which slows it down. An exception stands in the VM's host data (`cpu_type`) with its reason; a VM that is to move between running nodes would be one. `make config-validate` rejects one without a reason. **A change takes effect when the VM is stopped and started, and Terraform's provider does that by itself during the apply.** So two VMs that stand in for each other **MUST** be changed one after the other, each in an apply of its own.

#### Snapshot names

Snapshots are named, not numbered:

| Name | Use | Retention |
|---|---|---|
| `pre-<change>-<YYYYMMDD>` | Manual snapshot before a change, for example `pre-pve-upgrade-20261208` | Removed once the change is confirmed |
| `auto-<schedule>-<YYYYMMDD>t<HHMM>` | Scheduled snapshots (the `auto` prefix used by common tools such as `cv4pve-autosnap`) | Pruned by count per schedule |
| Fixed name, for example `clean-baseline` | Reset points that tooling restores (the agent sandbox host) | Kept; retaken deliberately |

Every snapshot's description **SHOULD** say who took it and why. Snapshot names use lowercase letters, digits, and dashes (Proxmox allows letters, digits, `_`, and `-`, starting with a letter).

See [`docs/runbooks/vm-template-workflow.md`](../runbooks/vm-template-workflow.md) for the operator flow that uses these ranges.

#### Backup jobs

For all permanent VMs, not only new ones:

1. Every permanent VM **MUST** be in a Proxmox backup job on the node it runs on, also when it can be rebuilt from the repository.
2. Building, moving or removing a permanent VM **MUST** include its backup job ([steps](../runbooks/vm-template-workflow.md#phase-5-add-the-vm-to-its-nodes-backup-job)). The nodes are standalone and the jobs list VMs by number, so a new or moved VM is in no job until the configuration lists it and the node's jobs are set.
3. Sandbox guests, the sandbox host, templates, test VMs, and the stopped copy that a move leaves behind are excluded.

4. The jobs **MUST** be changed in the configuration's `metadata/config/private/proxmox/backup-jobs.yaml` and set from there, not by hand on a node (the check below finds a job that differs).

**Setting them:** `make proxmox-backup-jobs LIMIT=<node>` gives one node the jobs that the configuration lists for it (Tier 3, with an [elevated-access grant](./access-specification.md#elevated-access) there, for the preview too; `ANSIBLE_CHECK=1` first, which only reads). It stops unless the run covers exactly one node.

- **It never removes a job.** One that only the node has is named and left alone. A job for every VM or for a pool counts with the VMs it covers.
- **It names every permanent VM that is in no job,** also one that never was in any.
- **It checks everything before the first change,** and then changes nothing when a job names a VM or a storage that the node doesn't have, a storage that can't take backups, or a setting or schedule that Proxmox doesn't know. The same goes for a permanent VM that is backed up today and would be in no job afterwards.
- **VMs are added first and taken out last,** and nothing is taken out after an addition that failed. So a run that stops halfway leaves a VM in two jobs, never in none.
- After a change it reads the jobs again and fails if they still differ.

In the sandbox (Tier 2) it runs on a nested Proxmox VE guest with a job file of its own, `-e proxmox_backup_jobs_file=<path in the repository>`, whose node is the guest's name.

**Check:** `scripts/pve-backup-check`, as the Tier 1 identity, compares each node's jobs with the configuration's `metadata/config/private/proxmox/backup-jobs.yaml`, and reports a VM whose newest finished backup is too old, a permanent VM in no job, and a job that differs. A VM that is not permanent is listed there with its node and the reason. Nothing runs it on a schedule yet.

#### Host names in operator commands

Commands and procedures written for the operator (runbooks, backlogs, scripts, agent hand-offs) **MUST** address hosts by FQDN (in the example lab `<host>.lab.example.net`) or IP address. Short host names **MUST NOT** be assumed to resolve; only hosts configured with the lab DNS search domain resolve them. Configuration and inventory **MAY** keep short names where the tooling supplies the domain.

### Cloud template lifecycle

Templates are built from the image catalog [`cloud-images.yaml`](../../metadata/virtual-machines/images/cloud-images.yaml) onto the targets in the configuration's `metadata/config/private/proxmox-templates.yaml` by [`scripts/pve-template`](../../scripts/pve-template). The catalog holds no placement; placement holds no image details; neither is repeated in code. A VMID, URL, storage name or bridge **MUST NOT** be written in code. The operator's steps are in the runbook [VM template workflow](../runbooks/vm-template-workflow.md).

- **Linux versions.** Which versions are kept as templates stands in one place, `linux_versions` in `proxmox-templates.yaml` ([below](#linux-versions)).
- **Supply chain.** The vendor checksum file **MUST** be verified against a pinned signing key when the catalog declares a signature; an unsigned source **MUST** state `unsigned_reason`. Proxmox downloads the image itself and **MUST** check it against the trusted digest. Vendor keys are reviewed changes in [`keys/`](../../metadata/virtual-machines/images/keys/README.md).
- **Name.** `tmpl-<image-id>-<YYYYMMDD build date>-<first 8 hex of digest>`.
- **Tags.** `template`, `img-<image-id>`, `rel-<release>`, `ver-<upstream version>`, `built-<YYYYMMDD>`, `sha-<first 12 hex of digest>`, `base-<base template VMID>` on derived images, `from-<node>-<vmid>` on replicated templates (the node and VMID they were copied from, for example `from-node01-9101`; distinct from `src-<vmid>`, which is reserved for `7xxx` restore copies), `login-<name>` for the login baked in (below), and exactly one lifecycle tag. The description records source URL, checksum URL, full digest, signature status or signer, and test results.
- **Login.** Each building target names a `login_user` in `proxmox-templates.yaml`; a replicated target carries its source's. The build writes it to `/etc/cloud/cloud.cfg.d/90-grumpylab-login.cfg` as cloud-init's `system_info.default_user` (locked password, sudo without password), so every clone's cloud-init creates that login with the clone's SSH keys. Clones therefore **MUST NOT** get `ciuser`: Proxmox renders it as the `user:` string that cloud-init 22.2+ reports as deprecated. The `system_info` key belongs in the image's configuration; in user-data or vendor-data it is deprecated too (cloud-init 24.2). The login **MUST** differ from the image's own default user, which the build logs in as (with `ciuser`, also on a base that already has the login) and then removes. On a hypervisor target it is Ansible's login (`ansible_user` in `defaults/hosts.yaml`); on the sandbox target it is the guests' login (`agent-sandbox.yaml` `inner.guest.user`). `Config.validate` and `tests/test_ansible_login.py` check both.
  - Consumers: the smoke test logs in as the `login-` name and requires `cloud-init status` to finish with 0 (no deprecation). A sandbox guest gets no `ciuser` when its template has the tag, and is refused when the tag names another login. A Terraform VM gets none with `cloud_init_login_from_template = true` (the `proxmox-vm` module), which then clones only a `current` template tagged `login-<cloud_init_user>`, and fails the plan without one or with an explicit `template_vm_id`. Templates without the tag, built before core#176, still need `ciuser`, and the smoke test refuses them.
- **Lifecycle.** `candidate` (built) → `tested` (a full clone booted and passed the smoke test) → `current` (at most one per image and target) → `retired` (kept up to the target's `retention`, then pruned). A template whose smoke test fails, or that a rollback replaces, becomes `failed` and is never selected again. Templates are full-cloned, so pruning never affects running VMs, and consumers **MUST NOT** replace running VMs when `current` moves; rebuilding from a newer template is an explicit replace.
- **Derived images** (for example `pve-9`) are cloned from their base image's newest `tested` or `current` template and tagged with its VMID; their digest covers the base and the build playbook and role. A derived template **MUST NOT** become `current` unless the base it was built from is `current` or is promoted in the same batch.
- **Disk size.** The catalog's `disk_gib` is the root disk of a template, and so the least that a VM cloned from it can have: a disk grows and never shrinks. The digest doesn't cover the size, so a template whose disk differs from the catalog's is built again without `--force`. A copy on a replicated target counts as the same only if its disk also has the size of the source's template; otherwise it is copied again, and an unfinished copy of another size isn't resumed. `template-list` shows each template's size. A derived image is blocked while its base's disk is larger than its own `disk_gib`, and a build fails when the vendor's image is. A sandbox guest gets the catalog's size, or its template's when that is larger, unless `--disk` asks for more. Running VMs keep their disks.
- **A build,** in this order: find the newest release in the vendor's index, or the pinned one; check the checksum file's signature; skip the image if a template with the same digest and the catalog's disk size exists that isn't retired (`TEMPLATE_ARGS=--force` builds anyway); have Proxmox download the image into the cache storage; create the VM from it with a static build address and a throwaway SSH key; provision it with Ansible ([`template_provision`](../../orchestration/ansible/roles/template_provision/README.md)), cleanup included, so that each clone is unique, and with an initramfs that doesn't start the network ([below](#linux-versions)); remove the build network and key; turn it into a template. A failed build is destroyed, unless `TEMPLATE_ARGS=--keep-failed`.
- **The smoke test** clones the newest candidate in full as its mirrored test VMID and starts it. It checks cloud-init, the OS family, the services, name resolution, unique SSH host keys, and that the network interface has the name that cloud-init's settings give to its MAC address. Then it restarts the clone, which has to come back under the same address and with the same name, and destroys it. What it read about the interface is printed, also when the test passes.
- **Refresh and promotion.** `refresh` builds what changed, tests it, and promotes each template that passes its smoke test, base images first, and continues past a failed image. The template it replaces becomes `retired` and is the rollback option: targets keep one (`retention: 1`), and `rollback` makes it `current` again. A manual `promote` moves templates left `tested` (`refresh --no-promote`) as one batch; `template-pending` shows that batch first.
- **One run per image and target.** `refresh`, `build` and `replicate` **MUST** leave an image alone while a build VM or a test clone of it is there, and say whose it probably is: another run's, or, once it is older than `stale_vm_hours`, a leftover that `prune` removes. They look by VMID, before they change anything. Two runs that look in the same moment choose the same VMID, and Proxmox refuses the second VM. A refresh tests and promotes the template it built itself, never another run's. A VM left on purpose (`--keep`, `--keep-failed`) has the tag `kept` and stops no run.
  - **Whose a VM is:** a build VM is one with the name that a build gives it (`tmpl-…`, as above) and the tag `building` or none yet; a test clone has the tag `template-test`. Any other VM with such a number is somebody else's, and nothing here **MUST** ever remove it. A build or copy passes its number over, says so, and takes the next free one.
  - **A copy that is no template yet** has its source's name, tags and creation time, and so has a clone that a person made of a template. Its age says nothing, so it **MUST NOT** be called a leftover or pruned. A VM that Proxmox has locked counts as at work.
  - **A restored copy that isn't finished** has its source's tags, `current` too, until it gets its own. So `replicate` **MUST** give it a name with the restore that says so and since when (`unfinished-<date>-<time>-…`, in UTC). No command and no Terraform root **MUST** ever take such a VM for a template, and it is a leftover once it is older than `stale_vm_hours`.
- **Replication.** A target with `source` in `proxmox-templates.yaml` never builds; it carries `source` and `transfer_storage` in place of build settings. `replicate` (and `refresh` on such a target) copies only the source's `current` template: it dumps it onto the transfer storage with the source's identity, restores it into the target's block as `candidate`, and **MUST** fail and destroy the copy unless its `sha-` tag and recorded digest match the source. The copy keeps the source's provenance tags, gets `from-<node>-<vmid>`, and a derived image's `base-<VMID>` names the target's own base, which **MUST** be the copy of the source template's base. On the target the copy gets a quick boot check, not the full smoke test, which runs only on the source: a full clone in the test block with cloud-init `ip=dhcp` passes when the guest agent answers; its address is reported, not required. A copy that passes is promoted like a built template; one that fails becomes `failed`. The dump is deleted whether or not the restore worked. Ctrl-C, a closed terminal or a plain kill ends only the program, not the node's task: the program waits for that task and then removes the dump and an unfinished copy. A run that is killed hard, or stopped a second time while it waits, leaves them; `prune` then removes the copy by its [name](#cloud-template-lifecycle), once it is old enough. Each dump carries a note with its source and target, and the next copy of that image to that target removes what has exactly this note and nothing more in it, a template number of that image, no protection, and an age beyond `stale_vm_hours`, and never below 3 hours, by the source node's own clock. It **MUST NOT** remove any other backup, nor one of which it can't read all this. A dump from before the notes is removed by hand. Native builds on a replicated target remain a fallback that needs a configuration change, not a mode of `replicate`; `build` refuses such a target.
  - **Rehearsal.** `replicate --rehearse` on the sandbox target copies one image to a second target on the same host, boot-checks the copy, never promotes it, and removes it again. Every other command in the sandbox passes over the rehearsal's numbers. What a killed rehearsal leaves goes with `--rehearse --remove-left`. A change to the copying **SHOULD** pass it before it runs between real nodes. It doesn't show the rights between two nodes.
  - **What it skips:** a copy that is `current` already, with the source's digest and [disk size](#cloud-template-lifecycle). A `candidate` or `tested` copy from an interrupted run gets its boot check and promotion without a new dump. A `failed` copy blocks its image until `prune` removes it or `--force` makes a new one.
- **Which images and targets.** Without `TEMPLATE_IMAGE` a command covers every image enabled on the target; `rollback` and `test` need exactly one. Without `TEMPLATE_TARGET` it takes the first target. `TEMPLATE_ARGS=--all-targets` covers all targets, for `refresh`, `promote` (and its preview `template-pending`), `prune` and `list` only. `TEMPLATE_IMAGE=<id> TEMPLATE_ARGS='--vmid N'` promotes one specific template.
- **Tiers.** The `templates` pool is a Tier 2 class on every node ([Access tiers](./access-specification.md#access-tiers)). `refresh` and `replicate` on any target are Tier 2, including the promotion inside them of templates that passed their smoke test or copies that passed the boot check. `plan`, `build`, `test`, `list`, and the promotion preview (`pending`) are Tier 2. `prune` is Tier 2: inside the target's VMID blocks it removes `retired` templates beyond the target's `retention`, `failed` templates, `candidate` and `tested` templates older than `current`, and [build or test VMs](#cloud-template-lifecycle) older than the target's `stale_vm_hours`, but never one with the tag `kept`, which it only names. `prune --not-kept` also removes the `current` template of a version that is [no longer kept](#linux-versions), so it is the operator's: it asks at the terminal. `rollback` is Tier 2, because it moves back to a tested and approved state. A standalone `promote` is Tier 3: the agent runs it only after the operator approves the exact command. Inside the nested sandbox host, which is wholly a Tier 2 class, `promote` stays Tier 2.
- **Access.** Builds use the target's `template-builder` token; SSH to build VMs goes through an [agent jump host](./access-specification.md#agent-jump-hosts) with the VM's host key read through the guest agent, never trusted on first use. Each replicated target has its own `template-builder@pve!grumpylab` token (the nodes are standalone, so each is a separate identity with its own secret), scoped by pool to restore, boot-check, retag, promote, and prune in that node's `templates` pool; the source's token also holds `VM.Backup` on its `templates` pool to write and delete the dump.

#### Linux versions

```yaml
# proxmox-templates.yaml, above the targets
linux_versions:
  debian: [LTS]
  ubuntu: ["24.04", LTS]   # a version and LTS can stand side by side
  rocky: ["9"]
```

- **Every target keeps these versions.** A target **MAY** have a `linux_versions` of its own that names fewer, never more. Its `images` then lists only what is no plain Linux, such as `pve-9`. Without `linux_versions` a target's `images` names every image itself.
- **`LTS`** is the newest long-term release that the image catalog offers: for Ubuntu the newest LTS release, for Debian the newest stable one, for Rocky the newest major version. It never comes straight from the vendor, because each release has its own address, signing key and CPU needs, which somebody **MUST** check before it enters the catalog.
- **A template carries the real version** in its name and tags. `make template-plan` shows what `LTS` stands for before anything is built.
- **A VM MUST name a real version,** also the sandbox's `outer.image` and `default_image`. With `LTS` a VM that is built again later would get another major version, and its host data wouldn't say what it runs.
- **CPU.** The catalog gives the CPU level that each version needs (`cpu_level`), and `hosts/hypervisors/proxmox-standalone-nodes.yaml` the level of each node ([field](./data-specification.md#vm-size-fields)). A version that a node can't run, also one that `LTS` stands for, is an error that names the node and the line to write instead. Nothing falls back to an older version by itself. For the sandbox the level of its outer node counts.
- **The base of a derived image** is kept as long as a target has the derived image, whatever `LTS` says, and the preview says so.
- **When a version is no longer kept,** its templates are no longer refreshed, and `template-plan`, `template-refresh` and `template-replicate` name them. They stay until the operator removes them with `make template-prune TEMPLATE_IMAGE=<id> TEMPLATE_ARGS=--not-kept`, which asks at the terminal and refuses while a VM on that node names the version. No VM that exists changes.
- **`make config-validate`** refuses an unknown version. It warns when a vendor's support for a kept version has ended (`supported_until`), and when a VM names a version that its node no longer keeps.
- **`make linux-releases`** asks the vendors whether there is a newer long-term release than the catalog has. It also names the releases that are left out on purpose (`not_offered`), with the reason. It isn't part of a check, because it depends on their sites.
- **The initramfs MUST NOT start the network,** where the distribution's own does (Ubuntu 26.04, with dracut). Otherwise the interface is up before cloud-init can name it, and the clone's settings never apply. The build turns that off for every later kernel too, and fails when an initramfs still has a network service or its files can't be listed.
- **Adding a version to the catalog:** check the signing key ([`keys/`](../../metadata/virtual-machines/images/keys/README.md)), take the CPU level and the end of support from the vendor, give it a free `vmid_slot`, which no image and no entry of `reserved_slots` has (the check refuses one that is taken), and build and test it in the sandbox. A slot is free only when no target has a template of its former image any more.

### Agent sandbox

The Tier 2 sandbox is a nested Proxmox VE host (ADR-008) where agents create, change and destroy VMs under standing approval ([what that covers](./access-specification.md#the-sandbox-host)). Its values are in the configuration's `metadata/config/private/agent-sandbox.yaml`. The operator's steps (bring-up, the rebuild's operator steps, token rotation) are in the runbook [Agent sandbox](../runbooks/agent-sandbox.md).

- the sandbox host **MUST** sit behind an operator-owned VM firewall that admits management only from the [agent jump hosts](./access-specification.md#agent-jump-hosts) and allows outbound traffic only to the configured resolvers and listed internet services, never to other private ranges
- the outer node grants agents nothing beyond the `sandbox-operator` identity (power, snapshot, rollback, and host-key reads on the sandbox pool)
- inside the nested host, the `agent@pve` token **MAY** manage VMs, templates, storage, and networks but **MUST NOT** hold user, realm, or node system rights
- every sandbox guest **MUST** carry an expiry tag within the configured maximum TTL and stay within the configured VMID range and quotas; `sandbox gc` destroys guests whose expiry has passed or is missing

```
outer node (outer.target)
  pool agent-sandbox (operator-owned)
    sandbox host VM (outer.name, outer.vmid), cloned from the current pve-9 template
      static address on outer.network.bridge, VM firewall:
        in:  outer.firewall.inbound_tcp_ports from the agent jump hosts only
        out: DNS to the configured resolvers; NTP/HTTP(S) to the internet; private ranges dropped
      nested Proxmox VE (agent-owned)
        NAT bridge inner.nat.bridge (inner.nat.cidr) with dnsmasq DHCP/DNS
        isolated test network on inner.test_bridge (where set)
        pool templates: debian-13, rocky-9, ubuntu-24.04, pve-9 (built by pve-template, target `sandbox`)
        pool sandbox: guests in inner.vmid_range, each with an expiry tag
```

- <a id="sandbox-test-network"></a>**The isolated test network** is for test setups that need a network of their own. Where `inner.test_bridge` is set, the host's converge **MUST** keep a bridge of that name with no physical port and no address, DHCP or NAT on the host, with IPv4 forwarding and IPv6 off on it and incoming packets from it dropped, so that a guest on it reaches neither the host nor another network through it. A guest with a second NIC elsewhere can still route between the two. The bridge **MUST** be there after a reboot. The converge removes it when the setting is gone, and **MUST** refuse the NAT bridge and the host's own as its name. A reload of the network **MUST NOT** add the drop rule a second time. The sandbox's `agent` token needs no new right to put a NIC on it: it has `PVESDNUser` on the local network zone.
- **Reach.** Agents reach the sandbox host through an agent jump host as `agent-ro` or `agent-rw`, and guests through the sandbox host with the targets below. Guest host keys are read through the guest agent, never trusted on first use.
- **Capacity.** The host's memory and the guest quotas are sized for its node.

<a id="sandbox-daily-use"></a>
#### Daily use of the sandbox

A sandbox test runs from start to end through these targets, without a confirmation. From the host, put `scripts/toolbox` in front of each. Each **SHOULD** be its own command, not chained with others in a shell wrapper.

```bash
make sandbox-up SANDBOX_ARGS='web --ttl 4'          # creates sbx-web, ready to use; optional --image/--cores/--memory/--disk
make sandbox-converge SANDBOX_ARGS='sbx-web converge-base.yml'          # with --check first
make sandbox-exec SANDBOX_ARGS='sbx-web -- sudo ss -ltnp | head'                     # the guest's shell reads all of it
make sandbox-exec SANDBOX_ARGS='sbx-web --script .sandbox/probe.sh -- one two'       # a script file, with arguments
make sandbox-copy SANDBOX_ARGS='sbx-web push tests/data.ldif /tmp/data.ldif'
make sandbox-copy SANDBOX_ARGS='sbx-web pull /etc/os-release'                        # into .sandbox/sbx-web/
make sandbox-down SANDBOX_ARGS='web'
```

- **`sandbox-up`** removes expired guests, creates the guest, waits until SSH works with the pinned host key and cloud-init is done, and writes the SSH config. A guest that does not become ready stays, so that it can be looked at; remove it with `sandbox-down`.
- **`sandbox-down`** destroys the guest only if this worktree created it. Guests carry an `owner-<worktree>` tag, and `sandbox-list` shows it.
- **`sandbox-converge`** runs one playbook from `orchestration/ansible/playbooks/` against one guest. The guest joins the groups in the playbook's `hosts:` patterns (`--group` overrides), and host keys stay strictly checked. It refuses other playbook paths, and extra variables that name `ansible_*` or load a file.
- **`sandbox-exec`** runs one command or one script file. Anything longer than a simple command **SHOULD** be a script file, and so should any text that contains `ssh`, `scp` or `ansible` followed by a space: confirmation rules match the command's text, wherever those words are.
  - Scratch scripts go in `.sandbox/` (gitignored). The toolbox sees only the repository, so a file in a system temp folder does not work.
  - `scripts/sandbox exec` returns the guest's exit code. Make turns every failure into exit code 2 and prints the guest's (`exit 7`). 124 means a timeout (`--timeout`, 900 seconds by default) and 255 usually a failed connection.

**What the tools refuse:**

- creating a guest with a VMID outside `inner.vmid_range`, a TTL above `ttl.max_hours`, or anything over the quotas;
- for `exec`, `copy` and `converge`: names other than `sbx-*`, guests missing from the generated SSH config, and addresses outside `inner.nat.cidr` or equal to its gateway;
- for `exec` and `copy`: any option for SSH. Every SSH setting comes from the repository configuration, host keys stay pinned, and forwarding is off;
- for `copy`: sending anything but files of this checkout, and always `.env`, `secrets/`, keys, Terraform state and Git data. Files from a guest are untrusted and land only in `.sandbox/<guest>/`.

The single steps remain for guests that need them. `sandbox-destroy` takes any sandbox guest by its VMID, so its owner **MUST** be checked first:

```bash
make sandbox-list
make sandbox-create SANDBOX_ARGS='web --ttl 8'      # create without waiting
make sandbox-ssh-config                             # rewrite the SSH config for every running guest
make sandbox-extend SANDBOX_ARGS='6000 --hours 24'
make sandbox-destroy SANDBOX_ARGS='6000'
make sandbox-gc                                     # destroys expired or untagged guests
```

<a id="sandbox-firewall"></a>
#### The sandbox's test firewall

OPNsense publishes no cloud-init image, so the [template pipeline](../runbooks/vm-template-workflow.md) can't build it. `make sandbox-firewall` makes it from the project's pre-installed nano image, whose version and SHA-256 are pinned in `metadata/virtual-machines/images/opnsense-image.yaml`. It is Tier 2.

```bash
make sandbox-firewall SANDBOX_ARGS=build              # --replace builds the template again
make sandbox-firewall SANDBOX_ARGS=test
```

- **Networks.** The firewall's first NIC, its LAN, is on the [isolated test network](#sandbox-test-network). Its second, the WAN, is on the NAT bridge. The network is isolated, the LAN of a running firewall is not: by default it routes its LAN to the NAT network, so a guest on the LAN reaches what that network reaches. The commands stop unless the bridge exists, and the `clean-baseline` snapshot **MUST** hold it, or a reset removes it.
- **Image.** The sandbox host downloads it and compares it with the pinned digest at every use. It **MUST** also check the project's signature of the unpacked image, with the release's public key in the repository ([vendor signing keys](../../metadata/virtual-machines/images/keys/README.md)). Nothing is downloaded to the controller.
- **The build** runs the firewall as a sandbox guest, which counts against the quotas and expires after three hours, so `sandbox gc` removes one that a killed run left. There is one LAN with fixed addresses, so there **MUST** be one firewall run at a time on the sandbox host, `build` or `test`. The client's fixed name is the lock: a run first removes expired guests, stops when a guest of that name exists, and looks again once its own does. The client expires after three hours, as the other firewall guests do. A run **MUST** end before its lock expires: it takes its end from the client's expiry, less the time for its cleanup, and before each step that changes something it checks that, and that its client and firewall guest are still its own. A build removes only the templates it replaces. A run records the number and name of its firewall guest before creating it, and the name ends in a mark of that run. It **MUST** remove a guest only when both match and no other session owns it, and in doubt leaves it and names it. A run killed before the guest got its tags leaves a stopped, untagged one that `gc` does not see: the next run of that command in the same checkout removes it. Its WAN stays unplugged until the new login is confirmed and the factory login refused. The guest is then copied into the template slot; an older template is removed only after that.
- **Seeding.** A client guest on the LAN logs in once with the image's factory login, takes the configuration, and restores it through the web interface with a new random root password, API key and throwaway CA. The factory login **MUST NOT** be used anywhere but on that isolated bridge, and a firewall that still has it **MUST NOT** get a NIC on any other LAN.
- **Credentials** of a build are throwaway. They are kept only in `.sandbox/opnsense/` of the checkout that built the template (ignored by Git), so `test` runs from that checkout.
- **Test.** As for the other templates: a guest from it starts without an operator, answers one API request over TLS verified against the throwaway CA, and is removed again. With `test --script FILE`, a script of the checkout runs in between on the client guest beside it, for a trial that needs a real firewall. It gets the firewall's URL and the name of the credentials' file as its arguments.

<a id="sandbox-host-rules"></a>
#### The sandbox host's lifetime

The sandbox host itself is [disposable](./architecture-specification.md#disposable-hosts), with a maximum lifetime before it is rebuilt. The numbers are in `outer.lifetime` and `outer.idle`:

| Rule | Check |
|---|---|
| **Lifetime.** The host **MUST** be rebuilt 30 days after it was built at the latest. Age counts from the creation of its VM, also while it is off; a reset to the snapshot does not change it. | Unchecked: nothing starts the rebuild. `sandbox-list` shows the age and warns from day 25. |
| From day 30 it **MUST NOT** take new guests. Guests that exist may finish, up to the longest guest lifetime (72 hours) after day 30. | `scripts/sandbox` refuses `create`, `up` and a longer `extend` (`tests/test_sandbox_host.py`) |
| It **SHOULD** be rebuilt earlier after a new `pve-9` template, or when it no longer converges cleanly. | Unchecked |
| **Nothing unique.** Results, keys or data **MUST NOT** exist only there. | Unchecked |
| **Firewall first.** No guest may be created unless the live outer firewall is exactly the configured one. | `scripts/sandbox` compares them before each `create` and `up` (`tests/test_sandbox_host.py`) |
| **Idle shutdown.** The host **MUST** shut itself down after 60 minutes without use, and **MUST NOT** start with its node. | A timer on the host (`tests/test_sandbox_idle.py`); `on_boot` in the Terraform root |
| It **MUST NOT** shut down while a guest has time left, a task or template job runs, or someone is logged in or connected. If a check fails, it stays up. | The same |
| Commands that need the host **MUST** start it and wait until it answers. | `scripts/sandbox`, `scripts/pve-template` (`tests/test_sandbox_host.py`) |

These checks keep agents to the rules. The security boundary stays the outer firewall and the outer node's permissions.

- **Starting it.** The next command that needs the host starts it, which takes a minute or two. `sandbox-list` never does, and neither do `sandbox-exec`, `sandbox-copy` and `sandbox-converge`: no guest runs on a host that is off, because every guest's time was over.
- **Before the idle shutdown** expired guests are removed. The check then closes the SSH and API ports to new connections, waits a moment, and looks again. A command that got in before is seen, and the host stays up. One that comes later is refused, waits until the host is off, and starts it again.
- **Why it is still up:** as `agent-ro`, `journalctl -u grumpylab-sandbox-idle -n 5` on the host shows the reasons.

<a id="sandbox-reset"></a>
#### The sandbox host's reset

`make sandbox-reset` rolls the host back to the snapshot `clean-baseline` and starts it. It is Tier 2, with standing approval. All guests are lost, and everything done on the host since the snapshot, also the updates that a [patch test](#patch-test) installed. It **MUST NOT** run while another session's guest has time left ([rule](./access-specification.md#the-sandbox-host)), and refuses then, naming the guest and its owner. It also refuses when a running host can't be asked. If the host is broken, whoever resets it **MUST** first make sure that nobody has a guest there, and then adds `SANDBOX_ARGS=--host-broken`. A reset does not change the host's age.

<a id="sandbox-rebuild"></a>
#### The sandbox host's rebuild

`make sandbox-host-rebuild` replaces the VM with a new clone of the `current` `pve-9` template and runs every step below in order. All guests, inner templates and snapshots are lost. It takes about an hour, runs in the main checkout with the keys and the Terraform state, outside the toolbox, and approves no command. Before it starts, the agent key in use **MUST** be listed in the configuration's `metadata/config/private/agent-access.yaml`.

| Step | What it does | Who |
|---|---|---|
| `check` | No guest has time left; the firewall is as configured | Agent |
| `plan` | Shows the plan. It **MUST** replace the VM and its four firewall resources, and nothing else | Agent |
| `apply` | Terraform shows the plan again, waits for `yes`, and replaces them | **Operator** |
| `firewall` | Compares the new VM's firewall with the configuration | Agent |
| `host-key` | Pins the new SSH host key, read through the outer node's API and not from the network | Agent |
| `converge` | Forgets the old inner CA, then converges as the first login and pins the new one. `agent-rw` gets [standing sudo](./access-specification.md#standing-sudo). The new host's token gets the stored `SANDBOX_TOKEN_SECRET`, so no new token file is written | Agent |
| `token` | Only if the converge wrote a new token file, because `SANDBOX_TOKEN_SECRET` wasn't set: puts the new token in `.env` and Secrets Manager, then deletes its file. Otherwise skipped. A file left from an earlier run stops the rebuild before the converge | **Operator** |
| `boundary` | Tries from the new host: the internet answers; the hypervisors, jump hosts and gateway don't | Agent |
| `templates` | Builds, tests and promotes the inner templates | Agent |
| `baseline` | Takes the `clean-baseline` snapshot, which a reset goes back to | Agent |
| `guest` | Creates a guest, runs a command on it, and removes it | Agent |

- **Run by an agent** it stops at each operator step, prints the commands, and says how to go on. After a failure it prints how to go on from that step, for example `make sandbox-host-rebuild SANDBOX_REBUILD_FROM=converge`.
- **If the old host is too broken for `check`,** the rebuild starts with `SANDBOX_REBUILD_FROM=plan`. That skips the check for guests, so whoever starts it **MUST** first make sure that nobody has a guest there.
- **The four firewall resources** are replaced together with the VM because Proxmox VE deletes a VM's firewall rules with the VM. For a moment there are no rules, as at the first bring-up. No guest can be created until they are back.
- **The two pinned files** (`metadata/config/private/ssh/known_hosts` and `metadata/config/private/proxmox/ca/sandbox.pem`) **MUST** then reach the configuration through a pull request. Until it is merged, other worktrees refuse the new host.

<a id="patch-test"></a>
#### The weekly patch test

The sandbox host gets Proxmox VE updates before the real nodes do. Updating the nodes is the operator's work ([runbook](../runbooks/test-proxmox-patches.md)).

| Rule | Check |
|---|---|
| The test **MUST** run every 7 days, and at once for an urgent security fix. | Unchecked: nothing starts it. `sandbox-list` shows when it is due. |
| It updates the host in place and reboots it, and only while nobody uses the host. | `make sandbox-host-patch-test` refuses otherwise (`tests/test_patch_sets.py`) |
| It records the exact version of every package, and a failure too. | The same |
| Nothing else **MAY** update the host. | `tests/test_patch_sets.py` |
| A real node **MUST** only get versions that passed at least 7 days ago, or 24 hours for an urgent security fix. | `scripts/proxmox-patch-apply` takes no other set (`tests/test_proxmox_patch_apply.py`). Unchecked for updates by hand. |

`make sandbox-host-patch-test` runs it; an urgent security fix adds `PATCH_TEST_ARGS=--urgent`. It is Tier 2, needs no confirmation, and starts the host if that is off. It takes longer than a foreground command may run, so an agent starts it in the background. From the update until the reboot the host takes no new commands: `sandbox-up` in another session waits up to 10 minutes.

| Step | What it proves |
|---|---|
| `check` | Nobody uses the host, and its outer firewall is as configured. Otherwise nothing starts |
| `update` | Every package updates, the host reboots, and Proxmox VE answers again |
| `converge` | The configuration still applies, and a second run changes nothing |
| `template` | A template can be built, tested and promoted |
| `validate` | The [checks of a real node](../../orchestration/ansible/playbooks/validate-proxmox.yml) pass, the services run, the newest kernel is the running one, and a template survives a dump and a restore, as in replication |
| `guest` | A guest can be created, used and removed |

**The record.** The test writes one file per day to the configuration's `metadata/config/private/proxmox/patch-sets/`. It **MUST** be committed in a pull request, also after a failure.

| Field | Meaning |
|---|---|
| `result`, `failed_step` | `passed`, or `failed` and where |
| `production_from` | When real nodes may get this set |
| `pveversion` | Proxmox VE and the running kernel |
| `changed` | What is different from the last set that passed |
| `packages` | Every installed package with its exact version |

**After a failure:**

- If the cause was something else, such as a download that failed, run the test again. It replaces the day's record.
- If the update broke the host, commit the record and have the host [rebuilt](#sandbox-rebuild). It **MUST NOT** be repaired by hand.
- Real nodes stay on the last set that passed.
- A [reset](#sandbox-reset) of the host also brings the old packages back, so the test **MUST** run again after one.

**What a real node takes from it.** `scripts/proxmox-patch-apply` installs the newest set with `result: passed` whose `production_from` is over, never a newer version than in that set.

- For each package that the node has, it installs the version from `packages`, with `--no-remove` and no downgrade. A package that the set doesn't have is reported, not updated. One that is already newer on the node is reported and left alone.
- On a real node it asks for the node's name at the terminal before it installs (Tier 3), so it runs only with a person there. `--check`, which changes nothing but the package lists, and `--sandbox` (Tier 2) don't ask.
- Afterwards it reads the node again. Any package that differs from the set, a new dependency included, fails the run. It doesn't reboot.
- Proxmox's package source keeps old versions. Debian's keeps only the newest of each release, so an exact Debian version may be gone after 7 days. Until a mirror or snapshot source is chosen, such a package waits for the next set: the command lists it as waiting.

**What the test can't show:** the sandbox host is a VM. Problems with real hardware, drivers, network cards and disks appear only on the real nodes, so the first node is a test too.

### Proxmox pools

Proxmox pools are trust and lifecycle boundaries: `templates` (cloud templates), `agent-sandbox` (the sandbox host), `production` (workload VMs of the private Terraform root), `foundation` (foundational infrastructure VMs, such as the multi-role DNS/LDAP VMs: operator-applied only, and future unattended identities get no write rights there), and `agent-hosts` (the VMs that agent sessions run on, [below](#agent-hosts-pool)), defined per endpoint in the configuration's `metadata/config/private/proxmox-access.yaml`.

- framework identities **MUST** get VM write rights only through ACLs on a pool, never on `/vms` or `/`
- VMs not built by the framework **MUST NOT** be in any pool a framework identity can write to
- every standalone node uses the same standard pool names; a node carries a pool only when it hosts that lifecycle

<a id="agent-hosts-pool"></a>**`agent-hosts`** is for the agent VMs (`workbench01` and `workbench02`). An agent that could write to its own host's pool could roll back, stop or clone that host and the credentials on it, so:

- the pool is operator-applied only, like `foundation`: `terraform@pve` is its only writer
- no agent or unattended identity **MAY** hold write, power, snapshot or console rights on it
- agent VMs **MUST NOT** be placed in any other pool. They stay out of `foundation` so that a later repair grant on that pool never reaches the agents' own hosts

The configuration defines the pool in `proxmox-access.yaml` and the VMs in `hosts/agents/agent-vms.yaml`. Creating them is Tier 3.

### Infrastructure workflow

1. update metadata and infrastructure definitions
2. review Terraform formatting, initialization, validation, and plan output
3. apply approved infrastructure changes
4. converge hosts with Ansible
5. deliver workloads through Podman or Argo CD
6. validate DNS, TLS, auth, and observability outcomes

**A VM from a template.** The [`proxmox-vm`](../../iac/terraform/modules/proxmox-vm/) module clones the one `current` template of the VM's `template_image` on its node, and the plan fails if there is none or more than one. It **MUST** make a full clone, never a linked one: then removing a template never affects a VM made from it. It ignores later changes of the template, so a promotion never replaces a VM. One VM is replaced with `make tf-plan-private REPLACE_VM=NAME`, which leaves a saved plan only when that replaces this VM and changes nothing else ([steps](../runbooks/vm-template-workflow.md#replace-one-vm)). `cloud_init_login_from_template = true` **MUST** be set only once every image the root uses has a `current` template with a `login-` tag ([login](#cloud-template-lifecycle)).

### Podman workflow

1. define the service under `services/containers/`
2. prepare the host through configuration management
3. deploy or restart the service
4. validate health, logs, metrics, and certificate behavior

A service is a quadlet in `services/containers/podman/quadlets/`, an entry in `metadata/config/shared/services.yaml`, and an installation's settings in `metadata/config/private/podman/services.yaml`. A rollback restores the image's earlier tag or digest in the quadlet and deploys again.

**The version of an image.** An image in a role or a configuration **MUST** be pinned by its digest, with its version in a comment behind it (`# v5.38.0`), so that people and `make pinned-images` can read it. That command lists every image that has a newer version or a newer build of the same one, and changes nothing. A new version comes as a pull request, after its release notes were read. An image that is kept at an older version says why in the line above it: `# stays: <why>`; the command is then silent about every newer version, also about 3.13.5 for 3.13.4, but not about a newer build of the version it is kept at. Not pinned by digest yet: the test service `whoami`, and the common base of the toolbox image and the [automation hosts' image](../../services/containers/playbook-runner/Containerfile), which each build takes as it is that day.

**A host's firewall rules** come from the playbook of each service, with that service's own settings, and **MUST NOT** be in a file that several kinds of hosts share: `make config-check` refuses `ufw_firewall_rules` and `ufw_firewall_application_rules` in `legacy-baseline.yaml`. A playbook **MUST** turn a firewall on only where every service's port is named, and the role refuses to do it without a rule for SSH. So only container hosts, DNS and LDAP servers and the automation hosts get one, not Proxmox or Kubernetes nodes.

**Turning a container host's firewall on** is `make podman-firewall-converge LIMIT=<host>`, one host at a time (Tier 3).

- It **MUST** refuse, before the firewall comes on, a service that other machines reach and that no rule names. The watcher's rule comes with it; another service's playbook runs first.
- **A way back that starts by itself:** before the first change, a timer on the host is armed that turns the firewall off again after 15 minutes. It lies on the disk, so it also works when the run breaks off or the host restarts. Only a check that passed takes it away, and that check **MUST** have logged in after the firewall came on.
- **The check** (`make validate SERVICE=podman-firewall`) also asks whether containers get out, whether the watcher still reaches what it reached before, and whether its page answers where it should and not elsewhere.

**The firewall and the containers.** On a host with [`ufw_firewall`](../../orchestration/ansible/roles/ufw_firewall/README.md#hosts-with-containers), a container with a network of its own is cut off unless the configuration names it, in `podman/services.yaml`:

- `podman_container_networks` lists each container network, and `podman_container_ports` each published port with the networks that may use it (`from`). A published port that isn't named **MUST** stay closed.
- **Out:** the containers of a named network may ask everything that their host reaches, in all its networks and outside, but another container network only through a published port that names them.
- **In:** others reach a container only through a published port, never by its own address.
- The firewall role **MUST** refuse a host that has a container, running or stopped, whose network or published port isn't named, before it changes the firewall. A playbook that names no containers **MUST NOT** delete the rules for them.
- The host **MUST NOT** forward packets between its own networks, only for its named containers.
- `make validate SERVICE=podman` notices a container that runs but is cut off: it asks from inside the container's network, because the service itself still looks healthy.

**Secrets of a service** are looked up where Ansible runs: `podman_bitwarden_secrets_enabled: true` turns that on, and `podman_bitwarden_secrets_entries` names each key, its service and the file's name in that service's [`secrets/`](#the-pod-layout). Only the values reach the host, never the access token ([role](../../orchestration/ansible/roles/podman_bitwarden_secrets/README.md)). The operator's steps are in the runbook [Podman VM workflow](../runbooks/podman-vm-workflow.md).

#### The pod layout

Where the files of a container lie, on every Podman host in the same way, so that a host holds nothing that belongs to a service alone and a service can move to another host. It holds for every container on a Podman host, whether a timer, a playbook or a person starts it; the toolbox and test containers are none. The container of the [playbook runner](#ansible-on-the-automation-hosts) follows its paths, and the three commands that [move an installation](#moving-an-installation-into-the-layout) hold for it (`SERVICE=playbook-runner`), on every automation host one after the other. The role [`pod_layout`](../../orchestration/ansible/roles/pod_layout/README.md) (`make podman-converge`) mounts the shares, makes the folders and has each container ask before it starts. `make config-check` refuses an entry that breaks these rules, `make check` a quadlet or a start of a container in the core, and `make validate SERVICE=podman` a container of root's Podman on the host, whoever started it; a link counts where it leads. What is missing has its ticket: the command that moves a service ([#466](https://github.com/grumpyLab/grumpyLab-core/issues/466)).

| Path | What |
|---|---|
| `/vol/pods/<service>` | Everything of a container that has to be kept, on network storage. This is the rule |
| `/vol/scratch/<service>` | What can be fetched or made again, such as a package cache or thumbnails, on network storage without a backup |
| `/local/pods/<service>` | Only what has to be local, on a disk of the host. This is the exception |
| `/etc/containers`, `/etc/systemd/system` | Podman's own settings and the quadlets; systemd's units, timers and mounts. No secret, and no other file of a service |
| `/etc/grumpylab/pod-layout.json`, `/usr/local/sbin/pod-layout`, `/var/lib/grumpylab-pods`, `/run/grumpylab-pods` | The layout's own settings, program and memory: the [host's own files](#our-own-files-on-a-host), because it decides before a container starts |
| `/var/lib/containers` | Podman's images and the containers themselves. No file of a service |

**The base folders are settings.** `/vol/pods`, `/vol/scratch` and `/local/pods` are the defaults. An installation that has its storage elsewhere names its own in `podman_pod_folders`, beside the shares, and this section then means those.

- They are the same on every Podman host, because a service moves between them. `make config-check` **MUST** refuse one for a single host or group.
- Each is a full path of at least two folders, none lies in another one, and none in a place of the system's own, such as `/etc`, `/usr`, `/home` or `/var`. None is in, on or above a folder of homes that a setting names, such as `agent_access_home_base`.
- **A host remembers its base folders.** While files of a service, or of the playbook runner, are in the old one, a converge **MUST** refuse another one before it changes anything, and name both. Otherwise the service would start without its data, and the runner with a new key. Nothing moves them yet ([#547](https://github.com/grumpyLab/grumpyLab-core/issues/547)).
- **Local is what the file system says, not what the path says.** The converge and each start **MUST** follow the links of every local part, `tmp/` among them, and refuse one that isn't on a disk of the host.
- The defaults are written out in the role's rules alone. The role, its programs, the checks and the validation read them there, or from the host's own settings.

**A container takes its places from the configuration,** so that it can be used on any host, also by others:

- An image, a role and an example **MUST NOT** name a folder of a host as fixed. Which folder or volume goes to which place in the container is an entry of the configuration.
- Each image of the project **MUST** say in its README which places in the container it uses, what each is for, whether it may be read-only, and whether it can be lost. All of its settings **MUST** be able to come from its mounted settings folder.
- Such an image **MUST** also work with a volume in place of a folder. On a host of the pod layout a volume of Podman's own stays refused.

**What lies where:**

- A container's files **MUST NOT** lie anywhere else on the host. The host's own web server is no container; its settings and certificates stay in `/etc`. The previous files that the installation of a certificate keeps on each target, in `/var/lib/cert_get_put/installed`, belong to no container either.
- **No volume of Podman's own,** named or unnamed: it lies in `/var/lib/containers`. A quadlet **MUST NOT** use one, and each folder that an image declares as a volume **MUST** be covered by a part or by memory.
- **A file of the host** **MAY** be in a container, read-only, if the service's entry names it with the reason, as the host's CA certificates for a program that checks others. It gets the whole folder, so that an update reaches it. A folder with private keys **MUST NOT** be used so.
- **A folder has only the parts that the service needs:** `config/`, `secrets/`, `data/`, `cache/`, and `export/` for finished copies of a database. **The part's name says where it is:** `cache/` is the folder in `/vol/scratch`, `secrets/` is in `/local/pods`, and the others in `/vol/pods` unless there is a reason below. `tmp/`, in `/local/pods`, is for temporary files of any service and needs no reason. A container gets the parts that it needs, **MUST NOT** get the service's whole folder, and gets `config/` and `secrets/` read-only.
- **One exception: `secrets/store/`.** A service that makes secrets itself **MAY** write there, and only there, if its entry says so with the reason. Today that is the certificate job alone, which makes the private keys. What Ansible places, the job's token among it, stays read-only.
- **Who owns each part:**

  | Part | On network storage | In `/local/pods` |
  |---|---|---|
  | `config/` | the service's account | root |
  | `secrets/` | never there | root; only the service may read it, and what Podman itself reads is root's alone ([modes](./access-specification.md#classes-of-secret)) |
  | `data/`, `cache/`, `export/` | the service's account | the service's account |
  | `tmp/` | never there | the service's account |

- **One owner for each mode.** Only the layout's role sets the owner and mode of a service's folder and its parts. What writes into a part **MUST** leave them alone, and sets only what it makes below.
- **Environment files,** with a secret in them or without, are in `secrets/`, root's alone (`0600`), and **MUST NOT** be mounted: Podman reads them as root, and root can't read `config/` on network storage. The values of an installation come from its configuration and **MUST NOT** be in a quadlet of the core.
- **Modes on network storage:** the service's folder **MUST** let others pass through but not list it (`0711`), and its parts **MUST** be closed to them (`0700`). Root starts the container and has no rights there, so Podman can't reach a part in a closed folder, and the container doesn't start. For the same reason everybody **MUST** be able to read the note `holder` below, which names a host and nothing else; only the service's account **MAY** change it, and a container **MUST NOT** see it.
- **`secrets/` MUST be in `/local/pods`,** private keys among them.
- **Only root starts containers on a Podman host.** Another account **MUST NOT** have one there, running or stopped, the toolbox among them: its files would lie outside this layout, and root's Podman doesn't show it. `make validate SERVICE=podman` fails for each and names the account and the container. It starts nothing as that account, and reads only the names in the account's own lists. It looks in the homes of the accounts that the host knows, and in every home that is directly in `/home`, in a folder where one of those accounts has its home, or in a folder of `podman_home_folders`. So an account of the directory that isn't logged in is looked at too. An installation whose directory accounts have their homes in another folder **MUST** name that folder there. Where a home or a named folder isn't there, doesn't answer or can't be read, it says so, because that isn't "none". It doesn't see a container that was started and deleted between two validations, nor a stopped one whose list is in another folder than Podman's usual one, in a home one folder deeper, or in a home that is there only during a login. Nothing on the host prevents such a start.
- **A container that runs as root** has an entry that says so with the reason (`runs_as_root`), in place of an account number. That is the reason for all its parts too, which **MUST** all be local. It **MUST** run without capabilities. A service that nobody asks for by name, such as the certificate job, needs no DNS name.
- **Any other part is in `/local/pods` only for one of two reasons,** which the service's entry in the configuration **MUST** name:
  - `cannot-run-from-nas`: the program can't reliably run from network storage. The entry names the proof, the program's own documentation or a test of ours. That it is a database, or needs file locks, is not enough. SQLite is such a case, unless a test of ours shows otherwise: its write-ahead log [does not work over a network file system](https://www.sqlite.org/wal.html), and without it that is [at your own risk](https://www.sqlite.org/useovernet.html).
  - `runs-without-nas`: the service has to run while the network storage is down.
- **Shared drives with the operator's own large files,** such as films or photos, stay where they are, and the service's entry names each one that it uses.
- **A local part that may grow past 10 GB SHOULD** have a disk of its own, so that it can't fill the host's.
- **The copy in `export/`:** each database that has to be kept **MUST** have one, whether it is local or on network storage. It is made every hour with the database's own tool, so that at most one hour is lost. A copy of the files of a running database is no backup.
- **A missing `export/` doesn't stop a start.** So the service's own container doesn't mount it; the job that writes the copy does. That job **MUST** first check that the share is mounted, and refuse without it, so that it never fills the host's own disk. A copy that wasn't made **MUST** be reported.
- **SQLite files on network storage** (`-wal` and `-shm` under `/vol/pods`) are reported by the validation: a database that nobody has tested there.
- **An image that keeps everything in one folder** gets that whole folder from one place. When a part of it can't run from network storage, all of it is local, and single folders that can be made again **MAY** be mounted into it from `/vol/scratch`. A single database file **MUST NOT** be mounted, because its log files belong beside it.

**What can be lost.** `/vol/scratch` **MUST NOT** hold the only copy of anything, or a secret.
- A service's folder there **MAY** be emptied only while its service is stopped: its content, never the folder itself. The service **MUST** start with an empty one. While it runs, only the service itself takes files away.
- Each service with a `cache/` **MUST** have a limit of its own for it. All of these limits together **MUST** fit into the size of the share (`max_gb`), because one could otherwise fill it for the others.
- Without the mount of its `cache/` a service **MUST NOT** start. No local folder takes its place.
- What is written all the time and gone after an hour, such as a film that is being converted, belongs into memory or into `/local/pods/<service>/tmp`, and not here. That folder may be lost at any time, isn't moved with the service and needs no backup, and it **MUST** have a limit.

**The shares.** Two for all Podman hosts, `/vol/pods` and `/vol/scratch`, because two mounts of one share have the options of the first. No host's name is in a path; they are open to exactly the hosts in `podman_hosts`, each by its `storage_address`, with root squashed, and confirm a write only when it is stored. The first **MUST** be in the storage's own backup before the first data that can't be made again lies on it. The second has no snapshots, no backup, and a size that the configuration names (`max_gb`). Where its volume can have a quota, that **MUST** be the quota. Where it can't, the entry says why, and only the services' own limits hold the size. **Room:** a check **SHOULD** warn before the volume of a share is full, because a database that can't write stops, or is damaged. **The top folder** of each share has the mode of `/tmp` (`1777`), so that each service's account makes its own folder there and changes no other. That **MUST** be tried on the storage server first; where it doesn't allow it, the operator makes each service's folder once. **On a Synology NAS** `make storage-shares` makes both shares as the configuration describes them, with a preview ([role](../../orchestration/ansible/roles/synology/README.md#making-shares)). It also keeps the clients of these two in line with `podman_hosts`: it **MUST** run before a new Podman host's first converge with the layout, and after one is gone. It **MUST** refuse to close them to a host that `hosts/podman/hosts.yaml` still describes. It **MUST NOT** change or delete a share, a file, or a rule of another share. Before a converge changes anything of the layout, it and its preview **MUST** look whether each share that isn't mounted can be mounted. The converge **MUST** also try, before that first change, whether the account of each service that is new to a share can write there, with a small file that it deletes at once; the preview writes nothing and says that this isn't tried. They **MUST** refuse to give a part another place while its files are in the old one, and to unmount a share that a running unit needs. Each host mounts each of them once, with a systemd unit, as a mount that waits for the storage (`hard`), and with file locks kept on the host. That is enough, because a service runs on one host at a time. Because root has no rights there, Ansible writes as the service's account, with the layout's own program, and only while the note names this host. Each service with files there, and each that can move, **MUST** have a fixed account number, the same on every host ([allocation](./access-specification.md#account-uid-and-gid-allocation)); a container that runs as root has none. All Podman hosts trust each other: NFS version 3 believes the number that a host sends.

**SELinux.** The option `:Z` **MUST NOT** be used under `/vol/pods` and `/vol/scratch`, because NFS version 3 carries no labels.

**Health checks.** While network storage is silent, a program that asks it waits until it is back. Only a kill from the host ends it sooner.

1. A health check of a container with a folder on network storage **MUST NOT** wait for that storage itself. It asks in the background and fails when no answer comes within its limit.
2. It **MUST NOT** count on `timeout`, or on Podman's `HealthTimeout=`, to end it.
3. Whoever calls such a check from outside, a validation or a monitor, sets a limit of its own on the host, where a kill works.
4. A container whose image can't do that has no health check on its storage. Its service is asked over the network instead, as the lab watcher does.

**One host at a time.** A service **MUST NOT** run on two hosts at once. Its entry names its host, and the note `/vol/pods/<service>/holder` names the one that may run it now. Before each start of a container the note **MUST** be read, and that **MUST NOT** wait for a silent storage server. Where a name leads is asked of the DNS servers themselves: `/etc/hosts` and a loopback address prove nothing, and no answer means that the name doesn't lead here. The first server with a whole answer decides, also when it knows no address, because the next one may still have an old one. The first row that fits decides:

| It finds | It does |
|---|---|
| its files [have moved](#moving-an-installation-into-the-layout) and its unit still names the old place; or they are being moved now, or a way back was cut off | refuses, and names the command that comes next |
| a part with the reason `cannot-run-from-nas` that isn't on a local file system | refuses, always |
| the service [never has a note](#a-service-without-a-note), and its entry names this host | starts |
| the service never has a note, and its entry names another host | refuses |
| the service has a `cache/`, and `/vol/scratch` isn't mounted or doesn't answer | refuses, tries again |
| the note names this host | starts |
| the note names another host | refuses |
| the storage answers, the note is missing or can't be read, and the service has a part there, `cache/` among them; an `export/` doesn't count | refuses, tries again |
| the storage answers, the note is missing or can't be read, and the service has local parts only besides `export/` | decides as without network storage, by the rows below, and reports the note each time |
| no network storage, and the service has a part there, `cache/` among them; an `export/` doesn't count | refuses, tries again |
| no network storage, local parts only besides `export/`, and the entry says that running twice does no harm | starts, whatever the name says |
| no network storage, local parts only besides `export/`, this host held it last, and its name still points here | starts |
| no network storage, any other case: the name points elsewhere, or can't be looked up | refuses, tries again |

**A missing note.** The role writes a service's folder and its note in one step, the first time only. So a folder without a note is one that lost it, and it **MUST NOT** be written again by a converge, because another host may be running the service. Somebody looks there first; then `pod-layout take SERVICE` writes it on the host that shall run the service. An empty note counts as a missing one. `take` **MUST NOT** write over a note that names a host, nor into a folder that the share had already when this host ran the service without it. The same holds for a service's folder that is gone from a host that had it: a converge **MUST NOT** make it anew, because a wrong or an empty share looks the same. The refusals say so.

**Trying again.** A timer on the host does it, for the mounts too, because systemd doesn't start again what failed by a mount: one minute after a start of the host, and from then on every ten minutes. An installation sets another interval for all its Podman hosts with `podman_pod_try_again_seconds`, from 60 to 3600. **After a failure of the storage** a share is therefore mounted again, and a container that was refused starts, up to that much later. A changed interval counts from the converge on, and no container restarts for it. A container that somebody stopped **MUST** stay stopped, and one that a timer starts, as its entry says, **MUST** be left to its timer.

**Starting a job once.** `make pod-run-job SERVICE=NAME` starts a job that a timer starts, waits for its end and shows the log of that run. It is Tier 3, because the job does its real work. It **MUST NOT** start a job that runs already, nor one that would start [from the wrong place](#moving-an-installation-into-the-layout) during or after a move. With the job's timer off it stops and says so, because somebody may have stopped it on purpose.

**Names and addresses.** A service's name is a CNAME to its host with a lifetime of 300 seconds. It gets an address of its own only for a reason that its entry names: something points to a number, a firewall rule is for this service alone, or two services need the same port. Web pages share the host's web server on port 443, each with its own name and certificate. What a service asks for comes from its host's address, so a list or a firewall rule that names one Podman host **MUST** name all of them.

**A move** is one command ([#466](https://github.com/grumpyLab/grumpyLab-core/issues/466)). It leaves the old files, which are deleted only by a later command of its own.

##### A service without a note

A container that runs as root never has a note, because root has no rights on the share. No service has one while the configuration names no shares. There, only services **MAY** run whose parts are all local, `export/` not counted.

- **The entry's `host` alone decides** who runs it. When it changes, the old host's converge **MUST** stop the service and its timer and remove the quadlet; the files stay. The new host's converge **MUST** refuse while another Podman host still has the service, or doesn't answer.
- **When the old host is dead,** a person confirms that the machine is off, with an option that names the service and that host. If the machine comes back, it **MUST** be converged before anything else.
- **When the shares come,** the first converge makes the folder and the note of a service that this host held without shares. If the share already has something of that service, it refuses before it changes anything, and so does its preview; the host goes on knowing that until a converge has settled it. A service that had its folder there before is a case of the missing note above.
- **Until then a database has no copy in `export/`.** The validation **MUST** name each one. Whether its loss is acceptable is the operator's decision, in a decision record.

##### Moving an installation into the layout

A converge **MUST NOT** move a service's files. When it finds them in an old place and not in the new one, it changes nothing for that service and stops with the name of the command. Three commands, each Tier 3 with a preview:

1. **Move in.** It refuses while the certificate job, a container of `make certificates-get` or a playbook of the runner runs, and **MUST NOT** stop one; other services it stops. It copies beside the new place under another name, compares every file, and **gives the folder its real name last,** so that a copy that broke off never looks like a whole one. The old folder stays, closed to all but root, with a note of its former owners, modes, quadlet, and the account's home and number: the account gets the number of its entry with the move, and its old one with the way back. No file passes through Ansible's machine, and no output shows what a file holds. When the new place is gone or empty later, nothing of the service starts, and the same command takes the old files once more, as long as they are there, and says that they are from the day of the move. What gets used up, a mail queue, **MUST NOT** be taken a second time: it is only made anew, and only it may be empty.
2. **Move back.** It brings today's data to the old place, takes the settings that a converge writes as they were, because they belong to the old quadlet and account, restores what was noted, and puts aside under other names both what lay there before (`….before-<date>`) and the new folder (`….back-<date>`), so that nothing old is started and no later converge takes the new one up. An old mail queue **MUST NOT** be started again, because it would send mail twice.
3. **Remove the old folder.** It never runs by itself. It refuses while a unit, a container or a setting names the old place, or while the validation isn't clean, and while the new place is gone, empty or not the folder that the move made, or lacks a file that the move brought, because the old files may be the last copy then. A person names what the service has deleted rightly, by exactly the name that the refusal gives it (`WITHOUT=`); a folder around it doesn't do, and there is no way to skip the question. It isn't asked for a folder in `config/` that is declared `fetched`: its content can be fetched again from its source at any time. It leaves every file that it doesn't know. It also lists the folders that a move put aside or left behind, `….incoming`, `….before-<date>` and `….back-<date>`, and deletes them with the old ones.

**The certificate job:** after its move, a preview of `make certificates-get` **MUST** find nothing due before the real one runs, which writes the units and starts the timer. Then the job is started once with `make pod-run-job SERVICE=cert-get-put` and **MUST** say the same of every certificate. The timer alone can't request into an empty store, because it only renews what is there. The old store stays until the first real renewal from the new place is in use on every target. Only the renewal of a certificate that was moved counts, not the first one for a new name. A `make certificates-put` for all certificates that ends without an error notes that on the get host and says so in its last line. `make pod-remove-old` refuses before.

##### What isn't there yet

Until its move a service goes on in its old place, a renewed certificate among it. But that place **MUST NOT** get a file of another service, or a kind of file that it doesn't hold already. No container of the core has an old place without a move any more.

**The folder where all containers' secrets lay together,** `/etc/grumpylab/podman`, is cleared by the converge and the deploy. A file **MUST** be deleted only when an entry has written it to its new place and no unit of the system names the old folder any more, enabled or not, in any folder where Podman or systemd reads such units and through any link; a unit that can't be read counts as one that does. Any other file **MUST** stay, and is named by its path, never by its content, in the preview too. The folder goes once it is empty.

### Kubernetes workflow

1. define workload manifests under `services/kubernetes/`
2. commit and review the change
3. let Argo CD reconcile desired state
4. validate sync health, ingress behavior, metrics, and rollback posture

### Bootstrap and recovery order

Bootstrap ordering has one home: the dependency layers (L0 toolbox through L9 day-2) and the build-from-scratch, failure-recovery, and AI-PDLC enablement paths in [`bootstrap-order-specification.md`](./bootstrap-order-specification.md).

### Operator toolbox prerequisites

**Bootstrap runs from the toolbox.** In the operator's words: "all bootstrap must run from toolbox to ensure portability". Every command of a bootstrap step **MUST** run in the toolbox, and a bootstrap step **MUST NOT** depend on a tool or a file outside it, except Podman (below), the checkouts it mounts, and Git for their **first clone**: the toolbox comes from that clone, so the workstation makes it. Everything else on GitHub runs in the toolbox ([how it gets its token](./access-specification.md#github-from-the-toolbox)). What only a person can do (accounts at a provider, hardware, a console) runs no command and is outside the rule. The steps that still run outside it each have a ticket until they move: [core#156](https://github.com/grumpyLab/grumpyLab-core/issues/156), [core#309](https://github.com/grumpyLab/grumpyLab-core/issues/309) and [core#475](https://github.com/grumpyLab/grumpyLab-core/issues/475). A step that is found later **MUST** get one too, and its number here. Where each thing lives in the toolbox is in the [toolbox structure](./toolbox-structure-specification.md).

<a id="only-in-the-toolbox"></a>
**What reaches the lab or handles a secret runs only in the toolbox.** On the host `make` refuses such a target before it does anything, and names the command that works: `scripts/toolbox make <target>`. So where a document says `make <target>`, that is what it means. `HOST_TARGETS` in the `Makefile` lists what also runs on the host: what makes the toolbox, the tickets, the offline checks, what asks GitHub or a registry and not the lab, and the few commands that choose their place themselves (`agent-access-sudo-*`, `sandbox-host-rebuild`, `host-key-repin`). A new target is refused on the host until it is listed there, and a target with a secret or a login by Ansible **MUST NOT** be listed (`tests/test_toolbox_only.py`). `scripts/octodns` and `scripts/dns-migrate.sh` refuse in the same way. It prevents mistakes and is no security barrier: whoever runs `make` can say that it is the toolbox.

<a id="stopping-a-check"></a>
**A check that is stopped ends with all that it has started.** Podman itself ends only the outer side of a command in the toolbox. So `scripts/toolbox` starts the checks through [`scripts/whole_tree.py`](../../scripts/whole_tree.py): `make check`, `check-fast`, `test`, `test-changed`, `config-check`, `publication-check`, and `tests/run.py` itself.

- **It ends them** at Ctrl-C (`SIGINT`), at a request to end (`SIGTERM`), when the terminal closes (`SIGHUP`), and when the outer command is gone in any other way, also after `SIGKILL`.
- **How it learns that the outer command is gone:** on Linux from a lock that the outer command holds on a file in `.sandbox/`. The container on macOS doesn't see that lock. There, and where the host has no `flock`, the outer command writes a new number into the file every 2 seconds, and the check ends when it has seen the same number 30 times, one look a second. It counts looks and not the time, so a computer that sleeps loses no check on waking. An outer command that is paused for longer than that (Ctrl-Z) counts as gone there.
- **Only checks.** A command that changes something outside the checkout **MUST NOT** be started this way: a change on a live system must not be cut off in the middle because a terminal is lost. Such a command goes on, as before.
- **`tests/run.py`** ends its workers and what the tests have started also without the toolbox, and names what an earlier check has left behind. It ends nothing of an earlier one by itself.

**It is made for macOS, Windows, and Linux or another Unix.** A step **MUST NOT** need one of them. What a workstation needs, and what was tried:

| Workstation | Needs | Tried |
|---|---|---|
| macOS | Podman with a Podman machine, a compose provider, Git | Yes, in daily use, on Apple silicon |
| Linux | Rootless Podman, a compose provider, Git, bash | Yes, Debian 13 (the agent hosts). Other distributions: not tried |
| Windows | WSL 2 with a Linux distribution, and in it the same as on Linux. The checkouts **MUST** lie in WSL's own file system, not on a Windows drive: there a key file doesn't show by default who may read it, and the tools refuse it | **No, by nobody yet.** Expected to work, because it is Linux inside |
| Another Unix | Podman that runs Linux containers, a compose provider, Git, bash | No |

Some code is for one system only, and does nothing on the others: `scripts/toolbox` sets the clock of the Podman machine on macOS, and `make bootstrap-preflight` looks for a Podman machine there.

The bootstrap toolbox **MUST** stay workstation-agnostic. A workstation needs Podman with a compose provider, a shell, and Git for the first clone. [`scripts/toolbox-up`](../../scripts/toolbox-up) builds, starts and recreates the toolbox with a POSIX shell and Podman alone (`tests/test_toolbox_up.py`); `scripts/toolbox`, which runs a command in it, needs bash. The `make bootstrap-…` targets call `toolbox-up`, for a workstation that has `make` and `python3`. For Podman:

1. Podman must be installed and running (on macOS, an initialized and started `podman machine`).
2. `podman compose` must have a discoverable compose provider on `PATH` (for example `podman-compose` or a Docker Compose plugin).
3. Operators should run preflight verification before bootstrap execution (`scripts/toolbox-up preflight`).
4. Once AI-PDLC enablement completes, the toolbox also runs on a platform VM for scheduled and agent work; the workstation toolbox remains the break-glass entry point ([`bootstrap-order-specification.md`](./bootstrap-order-specification.md#operator-toolbox)).

Operator environment bias:

- The repository root `.env` is the canonical local operator environment file.
- Toolbox-local `.env` files are not supported for bootstrap workflows.
- The toolbox container is created without `.env`: the compose file passes no `env_file`, and neither it nor `.devcontainer/devcontainer.json` reads a `.env` name, so no value from `.env` is stored in the container's configuration. Inside the toolbox, a Make recipe reads from the root `.env` only the settings and secrets its target declares ([`scripts/operator_env.py`](../../scripts/operator_env.py)); outside it, macOS's make 3.81 gives every recipe the whole file ([not covered](#runtime-retrieval)).

Preparing a machine, creating the toolbox and fixing it are in the runbook [Set up the toolbox](../runbooks/set-up-the-toolbox.md).

---

## Agent Execution and Access

AI agents (GitHub Copilot and Claude Code) follow the shared instructions in [`../AGENTS.md`](../../AGENTS.md) and the same toolchain and validation gates as human operators.

The lifecycle agents work through, from design to approval, is specified in [`ai-pdlc-specification.md`](./ai-pdlc-specification.md).

### Execution environment

- Agents **MUST** run Terraform, Ansible, OctoDNS, and secret tooling from the bootstrap toolbox image, either inside the container (Dev Containers) or from the host through `scripts/toolbox` / `make tb CMD='...'`. DNS reads with `dig` run there too: the agent hosts don't have it.
- `make check` is the core's validation gate, on its own test data: unit tests, Terraform format and validation without a backend, Ansible syntax-check, `ansible-lint`, `yamllint`, and a gitleaks history scan. With its test data it can't look for an installation's values: the [publication check](data-specification.md#publication-check) runs on its own for that. CI runs the same target in the toolbox image ([`.github/workflows/validate.yml`](../../.github/workflows/validate.yml)). `make config-check` validates a configuration ([above](#the-core-and-a-configuration)).
- `make check-fast` is not a gate. It gives an agent a quick answer while it works ([validation gates](#validation-gates)).
- The hosted Copilot coding agent ([`.github/workflows/copilot-setup-steps.yml`](../../.github/workflows/copilot-setup-steps.yml)) cannot reach the private network and is limited to Tier 0.

### Validation gates

<a id="validation-gates"></a>Two Make targets check the core. Which one is used when is in the [AI-PDLC specification](./ai-pdlc-specification.md#checks).

**`make check`** is the gate, before every push and in CI. It runs every part:
1. `tf-check` first, alone, because some tests use the same Terraform roots.
2. The other parts side by side (`make -j --output-sync`), each part's output printed whole when it ends.
3. Every part even when one fails, so one run shows every failure.

| Part | What it checks | Time alone |
|---|---|---|
| `test` | every module in `tests/`, one for each CPU at a time, and the longest first (`tests/run.py`) | 250 s |
| `ansible-lint` | playbooks and roles | 58 s |
| `ansible-syntax` | every playbook in one Ansible start | 7 s |
| `publication-check` | that no file of a configuration is in the core; an installation's values only when run [with its configuration](./data-specification.md#publication-check) | 7 s with one |
| `yaml-lint` | every YAML file | 3 s |
| `tf-check` | Terraform format, and validation without a backend | 3 s |
| `secret-scan` | gitleaks over the whole history | 2 s |
| `identity-check` | the [identity](./ai-pdlc-specification.md#identity) of the branch's own commits against `origin/main`, with Git alone | under 1 s |
| `example-names-check` | the example's names against its list | 1 s |

Times measured on 2026-12-17 on an agent host with four CPUs. Run one after another they took about 330 s. Side by side the whole check takes about 270 s, since the tests and `ansible-lint` share the CPUs. `tests/run.py --slowest N` lists the slowest modules.

**`make check-fast`** gives a quick answer while working, in under a minute (about 25 s with a broad change). It runs the parts that take seconds, side by side: `tf-check`, `ansible-syntax`, `yaml-lint`, `secret-scan`, `identity-check`, `publication-check` and `example-names-check`. For tests it runs only the modules related to what changed since the branch left `origin/main`, committed or not (`tests/run.py --changed --skip-slow`). A module is related when it changed, or names a changed file: by its path, by its file name when that is unique, by a script's module name, or by a role's name.

It leaves out:
- **`ansible-lint`** (58 s);
- **every module marked slow:** a module that takes more than a minute on an agent host with four CPUs says so in its first line, with those seconds (`# check-fast: slow (105 s)`; `tests/run.py --slowest 30` measures them), and `check-fast` lists the slow modules it left out;
- **modules unrelated to the change.**

So a change can pass `check-fast` and still fail `check`.

---

## Observability and Operations

The platform baseline should include:

- Prometheus
- Grafana
- Alertmanager
- Loki or equivalent log aggregation
- blackbox checks
- optional tracing as the platform matures

Operational expectations:

- observability components should remain useful during partial failures
- every service should have a health model, logging destination, and metrics or telemetry path
- day-2 procedures such as patching, backups, and recovery drills should be automatable through repo-owned workflows

---

## Validation and Runbooks

### Minimum validation gates

| Area | Expected validation |
|---|---|
| Terraform | formatting, validation, and reviewed plan output |
| Ansible | linting and convergence or check-mode validation |
| DNS | OctoDNS validation, plan review, and resolution checks |
| Certificates | issuance and renewal path verification |
| Podman | container health and dependency checks |
| Kubernetes | manifest validity and Argo CD sync health |
| Secrets | pre-commit secret scan pass, CI secret scan pass, SARIF report available (artifact, or code scanning when enabled) |
| Observability | metrics, logs, and alerts visibly working |
| Recovery | backup and restore approach documented |

### Required runbook themes

The repository should maintain runbooks for:

- provisioning new VMs
- onboarding standalone hosts
- converging Proxmox nodes
- building Podman hosts
- deploying private Kubernetes
- DNS change and rollback
- certificate renewal failure response
- identity outage response
- secret leakage triage, rotation, and history-remediation response
- observability stack recovery

These runbooks do not need to live in one file, but they should stay consistent with this technical baseline.
