# grumpyLab Access Specification

**Kind:** specification  
**Audience:** Operators, agents  
**Last updated:** 2027-01-01  
**Status:** Canonical source  
**Scope:** Accounts, access and secrets: who and what can log in, what each may do, who approves it, and where secrets come from  
**Normative:** Yes: the RFC 2119 and RFC 8174 keywords, in capitals, state what is required

> This document is normative. The keywords **MUST**, **SHOULD**, **MAY**, and **MUST NOT** are to be interpreted in RFC 2119-style usage.

Security intent stays in the [architecture specification](./architecture-specification.md#security-and-trust-boundaries), agent delivery rules in the [AI-PDLC specification](./ai-pdlc-specification.md), and procedures in the READMEs and runbooks linked here.

Names and addresses here are those of the invented [example lab](../example-lab.yaml). An installation keeps its own in its configuration, and its state, its open weaknesses and where its rules conflict in its private records. Where a rule and an installation's state disagree, the rule as written here stays in force until the operator decides.

---

<a id="accounts"></a>
## 1. Accounts

<a id="authentication"></a>
### Principles

Private infrastructure uses **LDAP-backed** identity patterns, implemented with `OpenLDAP` on the foundation VMs (ADR-009 in the [architecture specification](./architecture-specification.md#architectural-decision-summary)). Public services instead use provider-native identity, service accounts, API keys, or scoped tokens.

The implementation:

- **MUST** keep public authentication flows independent from private LDAP availability;
- **MUST** apply least privilege to both human and machine identities;
- **MUST** enable MFA where the provider or service supports it;
- **MUST** document break-glass access and keep it tightly controlled.

### Logins on hosts

Rules for logins on hosts:

- on ordinary hosts, people log in with their personal LDAP account, and an LDAP group gives admin rights. It becomes a requirement once an LDAP client role exists
- the directory servers and the agent VMs **MUST NOT** use LDAP for logins: the directory servers serve it, and the agent VMs must work while it is down
- a VM **MUST NOT** have an account for emergencies or any password that works, and `root` stays locked. The one exception is an [operator's](#operators) own sudo password, which SSH never takes. Without SSH it is reached [from its Proxmox node](../runbooks/vm-without-ssh.md), or rebuilt. `make check` fails if a build would add such an account or the configuration holds a password hash; `root`'s lock comes with the cloud image and is unchecked
- <a id="homes"></a>every local account that Ansible makes **MUST** have its home below one base folder, which `agent_access_home_base` in the configuration's `defaults/agent-access.yaml` names. Homes from a directory come over the network and have a folder of their own. Two exceptions, each until its host is rebuilt or converged for it: Ansible's login on a host from an older template, and `agent` on the agent VMs (unchecked)
- physical devices and the firewalls keep their built-in administrator, for emergencies. It **MUST** work while LDAP is down (unchecked)
- in the web interfaces of Proxmox and the firewalls, people use their personal LDAP account with admin rights, once LDAP runs on the directory servers
- where LDAP is not used or is down, work goes through the local accounts: the [operators'](#operators) own, Ansible's login (`deploy`) for Ansible, `agent-ro` and `agent-rw`, and `agent` on the agent VMs. Every playbook that converges a host **MUST** create `agent-ro`, and `agent-rw` except on the agent VMs, through the [`agent_accounts`](../../orchestration/ansible/roles/agent_accounts/README.md) role; `make check` fails if one does not, or if a host is covered by none

### Operators

An operator is a person with their own local login on managed hosts. It doesn't depend on LDAP, so it also works on the directory servers and while LDAP is down. The configuration lists the operators in `metadata/config/private/operators.yaml`, and the [base](./technical-specification.md#base-configuration) installs them, so a new host has them from its first converge.

- Each entry gives `name`, `uid`, `gid`, `shell`, `groups`, `public_keys`, `state` (`present` or `absent`) and `hosts` (inventory hosts or groups). `make config-check` refuses a wrong entry, and warns about each managed host where no person can log in.
- An operator **MUST** log in with a public key. SSH **MUST NOT** take a password for them; the role sets that for each of them, whatever the host's own setting.
- Admin rights come through the `sudo` group and the person's own password. The operator sets it with `make operator-password`, at a hidden prompt, on hosts that already have the account. It **MUST NOT** be stored anywhere else: no repository, `.env` or secrets manager holds it or its hash. It **SHOULD** be long, because root on the host can read the hash. **After a rebuild it has to be set again**; until then the key still logs in, without sudo.
- An operator **MUST NOT** be in a group that gives root another way, such as `docker` or `lxd` (`make config-check` refuses the known ones).
- There **MUST NOT** be an operator on an agent host.
- **Removing one:** set `state: absent`, or take the entry or the host out of the list. The next converge removes the key, the groups and the password, and expires the account. The home and the account stay, so that files keep an owner. It doesn't end a session that is already open. A refused entry stops the whole run, its removals too: when somebody has to go while the directory is down, take a new operator out of the list first.
- **An entry never takes over another account.** `make config-check` refuses Ansible's login, at any level of the inventory, and the agents'. The converge stops before it changes anything when the name is the login it uses, or exists on the host with another UID or GID, or comes from the directory there: a local account would hide the directory's entry. The same goes for a UID or GID that is somebody else's there, and for a group of that name with another GID.
- **A new operator on a host with a directory client needs the directory to answer.** While it is down, the converge stops before it changes anything, because nobody can say whether it knows the name or the IDs. Operators who are there already are converged, and log in, without it. Where the client isn't `sssd`, the role can't ask, and a new operator is refused.
- **On a host in the inventory group `ldap_clients` an entry gives only the key.** The account, its groups, its home and the password for sudo come from the [directory](./technical-specification.md#ldap-clients). A person **MUST NOT** have a local account there too, because it would hide the directory's: the converge refuses such a host before it changes anything. The key's file is root's, so the person can log in while the directory is down, if the host knows them already. On such a host sshd **MUST** take a key from root's folder alone for everybody but the local accounts, whether they are in the list or not; an account made by hand counts as local from the next converge of the base on. The rule is about Linux logins only: in the web interfaces of Proxmox and the firewalls, people from the directory are admins with their directory account.
- **When sshd doesn't take the change,** the [SSH settings](#ssh-settings)' rule holds: the old file goes back and the converge stops. Who could log in still can. Who left the list in that run can't: the key is gone and the account has expired. A new operator, or one who comes back, can't log in until a later run has worked: an account that comes back is opened last.
- Only `operators: []` says that there are none. With nothing after `operators:` the converge stops. It also stops when the file is missing and the host has operators.
- `make operators-converge` applies only the operators' accounts to running hosts.

### SSH settings

The configuration's `metadata/config/private/sshd.yaml` says what sshd does on every managed host. `grumpylab-config.yaml` [names it](./data-specification.md#named-files). The [base](./technical-specification.md#base-configuration) writes it into one file that sshd reads first, and changes nothing else of sshd's.

- **The order:** `all`, then the host's groups, then the host; the later one wins, and `null` leaves an option to the host. `make config-check` refuses an option that isn't one of the settings.
- **SSH takes no password,** for `root` neither. The exception today is a Proxmox node, for `root`'s password.
- **Root's listed keys** (`root_keys`): each has a name, the public key, the one or two addresses that it is accepted from, and its hosts or groups. The base writes them to a file of their own, so a key that left the list is gone after the host's next converge; until then the host accepts it. Root's own `authorized_keys` **MUST NOT** be changed.
- **The agents' keys on a host are root's to change.** sshd **MUST** read the keys of `agent-ro` and `agent-rw` only from root's folder, `/etc/ssh/authorized_keys.d`, so that neither account can add one or drop its restrictions.
- **Agent hosts are stricter,** and take nothing from the file: `root` doesn't log in there at all, with a listed key neither; only the accounts in `agent_host_ssh_users` (`agent-hosts.yaml`) do, Ansible's own among them (`make config-check` and the converge refuse a list without it); and nobody's SSH agent is forwarded. The keys of the account that sessions run as are root's to change too.
- **A host MUST NOT lose its last way in.** When sshd doesn't do what the file says, because a line of the host's own comes first for example, the old files go back and the converge stops; a person decides. From before the change until a new login has worked, a timer on the host stands ready to put the old files back.

### Ansible's login and Rundeck

Ansible's login has one name on every host (`deploy` in the example lab; the inventory's `ansible_user`). These rules apply to it under any older name a host still has.

- Ansible's login **MUST** be used only by Ansible, whoever starts the run: the operator, an agent with a Tier 3 [grant](#grants), or Rundeck. People and agents **MUST NOT** log in with it to work (unchecked)
- Rundeck **MUST NOT** have a login of its own on managed hosts, and **MUST NOT** use anyone's personal credentials. Its jobs run Ansible playbooks from this repository, and Ansible logs in with Ansible's login (unchecked)

- each place that runs Ansible **MUST** have its own key for Ansible's login, so that one can be revoked without the others. Rundeck's key differs from the operator workstation's. How the keys are made, stored and installed changes how a secret is sourced, so it needs [its own decision](#secrets-manager-integration) first (unchecked)
- the first key for Ansible's login, the bootstrap key, **MUST** be made in the toolbox (`make env-set ENV_SET_ARGS=ansible-key`), and only when neither half of a key exists: not in the key folder, the environment, `.env` or any project of the secrets manager that the token can read. A person **MUST** confirm it after seeing where was looked, and no new key is used before it is stored. When that can't be told, or when two keys differ, nothing is made or stored, and a person finds out which key the hosts accept. Its private half is stored in the secrets manager (`ANSIBLE_PRIVATE_KEY_B64`). Its public half can always be derived from it, and reaches each new VM through cloud-init (`TF_VAR_ssh_public_key`), with no step by hand. The toolbox runs Ansible with this key, also once the automation hosts have their own
- <a id="exchange-ansible-key"></a>**the first key is replaced** in two steps, and in no other way. After a leak it **MUST** be replaced on every host that has the login
  - **Here:** `make env-set ENV_SET_ARGS='ansible-key new'` makes the next key beside the one in use, and `ansible-key switch` stores it and then puts it in use. It **MUST** be stored before it is in use. The old key **MUST** stay in the key folder, as `*.key.old`, until every host refuses it, and **MUST NOT** be written over. `ansible-key back` undoes the switch. All of them stop when a key that isn't in the key folder is found anywhere
  - **On the hosts:** `make ansible-key-converge` (Tier 3, with a preview) logs in with the old key, with the host's own SSH key pinned, and puts the new one in its place. Only the key in its line changes. It takes one host at a time and stops at the first error. Before it changes a host it **MUST** refuse anything but whole public keys
  - **The way back:** a timer on the host puts the old file back by itself, unless a login with the new key has worked. A kept copy **MUST NOT** be written over while the host may still need it. A run that finds the timer of an earlier one, which broke off, **MUST** confirm a login and stop the timer before anything else, and **MUST NOT** end well while it is there
  - **Afterwards** it proves that the new key gets in and the old one is refused. It looks for the old key in `~/.ssh/authorized_keys*` of every local account and in `/etc/ssh/authorized_keys.d/`, and names each file that has it. It looks nowhere else. It also names every login that was open before: after a leak one of them may be somebody else's. A host where the old key isn't in a file that sshd reads is named as not exchanged
  - **It can be run again at any time,** and **MUST** be after a VM came back from a backup that is older than the exchange: that VM accepts the old key again. So the old private half is kept as long as such a backup is
  - Terraform leaves the public half in the settings of a VM that exists as it was. That one opens nothing once the host has the new key, unless cloud-init sets the VM up anew: then the exchange **MUST** be run there again. New VMs get the new one
- people **MUST** sign in to Rundeck with their own LDAP account. Rundeck has one local emergency account, for when LDAP is down
- Proxmox, OPNsense and other services with an API **MUST** get their own scoped tokens; Ansible's login is not used for them
- the automation hosts (`runner01` in the example lab), which run Rundeck and Ansible's scheduled runs, **MUST** be protected like the directory servers, and **MUST NOT** be the general-purpose Podman VM. There are at least two, on different nodes, so that one can fail. They are not needed at bootstrap: until they are up, the toolbox runs Ansible ([bootstrap order](./bootstrap-order-specification.md#services))
- an automation host's key for Ansible's login **MUST** be made on that host and **MUST NOT** leave it, nor be stored in the secrets manager; a rebuilt host makes a new one. The host's converge makes it when there is none, and **MUST NOT** replace one that is there. Hosts **MUST** accept it only from that host's address (`from=` in `authorized_keys`). Its public half reaches the configuration through a pull request: `make automation-host-key` reads it as `agent-ro`, with the host's own SSH key pinned, and puts it in the place of the host's older entry, so that the merge revokes the old key too. The reviewer compares the fingerprint with the host's console (unchecked)
- an automation host reads the configuration's repository with the [GitHub App of the automation hosts](#the-app-of-the-automation-hosts), and **MUST NOT** have a deploy key. Its converge removes one that an earlier version made
- <a id="extra-ansible-keys"></a>**the list of these keys** is `ansible_login_keys` in the configuration's `metadata/config/private/ansible-login-keys.yaml`, empty at first. Each entry has a `name`, the `public_key`, and the one IPv4 `address` it is accepted from; `make config-check` refuses anything else, a key listed twice, and a private key. A connection over IPv6 comes from another address and is refused
  - **Where they go:** to every host with the base, except Proxmox nodes and the sandbox host, which **MUST NOT** get them. `ansible_login_keys_not_on` in the same file names inventory groups that don't get them either; it is empty by default. A host that joins such a group loses them at its next converge
  - The [base](./technical-specification.md#base-configuration) writes them beside the first key, for the login's name that the inventory gives for the host. It **MUST NOT** change or remove the first key: only its [exchange](#exchange-ansible-key) does. Before any change it looks at every file that sshd reads for the login, `authorized_keys2` included, and refuses when an entry has anything but one IPv4 address, when its own block is damaged or has a line that it can't have written itself, when no key would be left outside the block, or when a listed key also stands where another address may use it
  - **Revoking one:** take its entry out and converge every host. Until its next converge a host still accepts the key. Taking the whole file away revokes nothing: `ansible_login_keys: []` does
  - **Behind address translation** a host sees the gateway's address as the sender and refuses the key. The way from the automation host **MUST** then be exempt from the translation. The gateway's address **MUST NOT** be listed instead: every machine behind it could then use the key (unchecked)

### First login on a node

A freshly installed Proxmox node has only `root`, with the password that a person chose in the installer. `make node-first-login NODE=node01` ([`scripts/node-first-login`](../../scripts/node-first-login)) is the one way in, from the toolbox, with no jump host and no key on the node.

- The operator **MUST** compare the SSH host key's fingerprint with the one at the node's own console before the password is typed. The key is pinned only after the login worked, and a wrong fingerprint or password changes nothing on either side.
- `ssh` itself asks for the password, once. No script, variable, file or repository **MAY** hold it, and the node's `root` password **MUST NOT** be the same as another host's (the second half is unchecked).
- That one connection creates the agent accounts, with [time-limited sudo](#elevated-access) for `agent-rw`, applies the node's [access model](#proxmox-api-identities) and pins its API CA. It is closed at the end, also after a failure.
- Only a person runs it, in a terminal. It is Tier 3, and an agent **MUST NOT** be given the password.
- `root` on a node is for this first login, for sudo grants and for repair, not for daily work (unchecked). Ansible's login **MUST NOT** be on a node (unchecked); Ansible reaches it as `agent-rw`.
- After a reinstall the same command replaces the old pins: every older key goes that is pinned under the node's full name, its short name or its address, of any type. The operator types another word for that, because another key is pinned. When the right key is pinned already, keys of other types stay.

### The directory (LDAP)

For the directory servers (`infra01` and `infra02`). Who may connect is in the configuration's `metadata/config/private/ldap/directory.yaml`, its only home.

- The DMZ **MUST NOT** reach LDAP (`make check` fails if `allowed_subnets` overlaps the `dmz` network of the configuration's `metadata/networks/segments.yaml`).
- LDAPS on port 636 is the standard (`make check` fails if `uris` in `directory.yaml` names anything else; the settings of the clients themselves are unchecked). Port 389 **MAY** serve StartTLS only while clients move to `ldaps://`, and **MUST** then be closed (unchecked).
- Clients **MUST** look people up with one shared bind account (`cn=service-bind`; unchecked). It **MUST NOT** be able to read password hashes or change anything ([`validate-identity-server.yml`](../../orchestration/ansible/playbooks/validate-identity-server.yml)).
- The replication account (`cn=directory-reader`) can read the hashes. It **MUST** be used only for replication and `make ldap-ids-plan`, and **MUST NOT** be set on a client (`make check` fails if `directory.yaml` gives clients this account; the clients themselves are unchecked).
- Passwords **MUST NOT** be stored under a weak hash scheme such as `{MD5}`; a directory brought in from elsewhere **MUST** have such passwords replaced (unchecked).

### Account list

The kinds of account an installation has, with the example lab's names. An installation lists its own, with their state, in its private records. "Owner" is who controls the account's credential: the operator for all of them, except that each person holds their own LDAP password.

**People and emergencies**

| Account | Purpose | Where | UID | Admin rights | How it logs in |
|---|---|---|---|---|---|
| Personal LDAP accounts | People's own logins | The directory; hosts that use it | `65536-99999` by rule | An LDAP group | Password, checked by LDAP |
| The operator's own account | Operator work, and granting `agent-rw` sudo | The jump hosts | — | sudo | SSH |
| `root` on the Proxmox nodes | Operator administration; granting `agent-rw` sudo | `node01`-`node03` | `0` | Full | SSH as the operator; a temporary key for agents only through [elevated access](#elevated-access) |
| `root` on systems outside the framework | Their administration | For example the storage appliance `nas01` | `0` | Full | As each system allows |
| `root` on the firewalls | Their built-in administrator | `fw01a`, `fw01b` | `0` | Full | Password, at the console and in the web interface |

**Automation and agents on hosts**

| Account | Purpose | Where | UID | Admin rights | How it logs in |
|---|---|---|---|---|---|
| Ansible's login (`deploy`) | Ansible only ([rules](#ansibles-login-and-rundeck)) | Every VM that Terraform builds; cloud-init creates it | Given by cloud-init | sudo without a password | SSH with the Ansible key |
| `agent-ro` | Tier 1 reads, system logs included | The jump hosts, the Proxmox nodes, the sandbox host, and every VM from its first converge | `70002` | Never | SSH with its own key, from a [jump host](#agent-jump-hosts) |
| `agent-rw` | Tier 2, and Tier 3 under a grant | As `agent-ro`, except the agent VMs | `70004` | Time-limited sudo ([elevated access](#elevated-access)) | SSH with its own key, from a jump host |
| `agent` on the agent VMs | Agent sessions | `workbench01`, `workbench02` | `70006` | Never | SSH with the operator's key; sessions use it only for [copies](#copies-to-the-agent-vms) |
| `agent` on sandbox guests | Tier 2 work on disposable guests | Sandbox guests only | Set by cloud-init | sudo | SSH with the `agent-rw` key |
| `debian` on the sandbox host | First converge only, then its key is removed | `testbed01` | `1000` | sudo | SSH with the `agent-rw` key |

Three different accounts are called `agent`: the two above, and `agent@pve` below.

**Proxmox API identities.** Rights are in the configuration's `metadata/config/private/proxmox-access.yaml`, their only home; the rules are [below](#proxmox-api-identities).

| Identity | Purpose | Nodes | Tier |
|---|---|---|---|
| `agent-ro@pam` | Read-only state | Every node | 1 |
| `template-builder@pve` | Build templates; copy them to the other nodes | Every node | 2 |
| `sandbox-operator@pve` | Power, snapshots and host key of the sandbox host | The sandbox host's node | 2 |
| `host-key-reader@pve` | Read SSH host keys from guests | Every node | Held like Tier 2 |
| `agent@pve` | Manage guests and templates inside the sandbox | The sandbox host | 2 |
| `terraform@pve` | Build and change VMs | Every node | 3 |

**Other services**

| Account | Purpose |
|---|---|
| Directory administrator, `cn=admin` | Changes to the directory |
| Directory reader, `cn=directory-reader` | `make ldap-ids-plan`; replication between the directory servers; [never on a client](#the-directory-ldap) |
| Directory bind account, `cn=service-bind` | Lookups by every client ([rules](#the-directory-ldap)); no write access, no password hashes |
| Bitwarden machine accounts | Adding and reading secrets, each limited to the projects it needs: `grumpylab-bootstrap` (the operator's workstation, read and write on `grumpyLab-main` and `grumpyLab-agents`) and `grumpylab-agents-read` (the agent hosts, read-only on `grumpyLab-agents`) |
| Cloudflare token | Public DNS and certificates |
| OPNsense API user, read-only | Firewall checks |
| GitHub Apps, one per agent | Repository work of each agent, the coordinator included, each with its own App and key: tokens of at most one hour, no workflow files, no administration ([rules](#github-apps)) |
| One more GitHub App, for the automation hosts | Reading the configuration's repository, and nothing else ([rules](#the-app-of-the-automation-hosts)) |
| Agent login, one per agent VM | The agent sessions |
| Argo CD and Rundeck tokens | Deployment and jobs |

### Account UID and GID Allocation

Local accounts that grumpyLab manages on hosts (agent accounts, and any other account mirroring an LDAP placeholder) take their IDs from a block that no distribution or tool allocates, so they never collide with accounts created on the host itself. The ranges follow Debian Policy 9.2.2, systemd, and shadow's subordinate IDs:

| Range | Owner | Use in grumpyLab |
|---|---|---|
| `0-999` | System accounts (distribution) | Never assigned |
| `1000-59999` | Dynamic user accounts (`adduser`, cloud-init's login user takes `1000`) | Never assigned to managed accounts, except an operator's existing ID (rule 1) |
| `60000-64999` | Reserved by the Debian project (for example `ceph` `64045`) | Never assigned |
| `61184-65519` | systemd `DynamicUser=` | Never assigned |
| `65536-99999` | Directory (LDAP) accounts | **Managed accounts and their LDAP placeholders** |
| `100000+` | Subordinate IDs (`/etc/subuid`, for example `root:100000:65536` on PVE) | Never assigned |

Rules:

1. A managed account's UID **MUST** be in `65536-99999` and match its LDAP placeholder entry; its primary GID **MUST** equal its UID. The accounts of containers have no entry there (rule 4). An [operator](#operators) is an exception too: they keep the UID and GID they already have, because their files on shared storage belong to those. `1000`, which cloud-init's login takes, and the reserved ranges are refused.
2. Assignments: `agent-ro` `70002` and `agent-rw` `70004`, in the configuration's `metadata/config/shared/defaults/agent-access.yaml`, and `agent` on the agent VMs `70006`, as `agent_host_uid` in its `metadata/config/private/agent-hosts.yaml`. A UID that a removed account had stays reserved and **MUST NOT** be used again.
3. Roles that create managed accounts **MUST** refuse to take over a UID or GID that belongs to another account or group. The roles check it on each run (`local_users`, `agent_access`).
4. `70500-70999` is for the accounts of containers ([pod layout](./technical-specification.md#the-pod-layout)). Each number **MUST** be written in the configuration and **MUST NOT** be used twice, also not after its service is gone. A container that runs as root has none. These accounts can't log in and have no LDAP placeholder, so the directory **MUST NOT** use the range.
5. An installation's other LDAP users may still sit outside this block; moving them is disruptive and may wait. A host ignores them until `identity_client.min_id` is as low as their number ([LDAP clients](./technical-specification.md#ldap-clients)).

### Proxmox API identities

The configuration's `metadata/config/private/proxmox-access.yaml` is the single source for pools, custom roles, users, tokens, and ACLs on each Proxmox endpoint; [`bootstrap-proxmox-access.yml`](../../orchestration/ansible/playbooks/bootstrap-proxmox-access.yml) applies it additively (Tier 3).

- each automated job **MUST** use its own `name@pve` user with one privilege-separated token, granted the same ACLs on the user and the token
- token secrets **MUST** come only from the environment variable named by `secret_env`, which is also the Secrets Manager key; new secrets **MUST** be written once to `secrets/runtime/proxmox-tokens/` in the configuration's main checkout, where `make env-set` and the sandbox host's rebuild take them from, and **MUST NOT** be printed
- the Tier 1 Proxmox identity <a id="tier-1-proxmox-identity"></a> is a read-only token per node: the `agent-ro` identity with `PVEAuditor` on `/` and a privilege-separated token `grumpylab`, ID and secret in `AGENT_RO_TOKEN_ID_<NODE>` and `AGENT_RO_TOKEN_SECRET_<NODE>`. It reuses the existing `agent-ro` account as `agent-ro@pam` where the node allows it, an exception to the `name@pve` rule above; otherwise it is `agent-ro@pve`. It holds no guest file, console, or write privileges (`proxmox_config.py` rejects any other role for it), and is verified per node through `/access/permissions`. It is defined in `proxmox-access.yaml` as `agent-ro@pam` on every node; the `proxmox_access` role refuses a `@pam` user whose Linux account is missing. Agents use it through `make pve-read` (`scripts/pve-read`), a GET-only client. On a node where it is not yet applied and its secret stored, Proxmox state reads (`pvesm`, `qm list`, `/etc/pve`) remain operator-only
- the per-node `host-key-reader` identity holds `VM.GuestAgent.FileRead` on `/vms` for `scripts/pve-host-key`; because that privilege cannot be limited to a path, its token can read any file in any guest with an agent and **MUST** be held like a Tier 2 credential
- <a id="guest-file-reads"></a>**Guest file reads end with the first converge.** A new or rebuilt VM's key has to be read before it can be pinned, and Ansible refuses a VM whose key isn't pinned. So the base **MUST** block the guest agent's file reads in every VM that it converges, sandbox guests excepted (`qemu_guest_agent` role). From then on the `host-key-reader` token reads no file there, until the VM is rebuilt from its template. This limits the token, not `root` on the node, who also reaches a VM's disk
- API clients **MUST** verify TLS against the pinned node CA in the configuration's `metadata/config/private/proxmox/ca/`, never disable verification. `make proxmox-access-bootstrap` writes a node's pin on its first run, and again after a rebuild, when the node has made a new CA. It reads the CA over SSH with the host key checked, never from the API itself, and shows both fingerprints. The new pin **MUST** reach the configuration through a pull request (unchecked). It leaves the pin alone on a node whose API has a certificate of its own. The sandbox host's pin follows [its rebuild](../runbooks/agent-sandbox.md)
- people **MAY** get a login of their own on a node from the directory, through one directory group that has one role there ([directory logins](./technical-specification.md#directory-logins-on-proxmox)). Which group and which role is the operator's decision, per node, and `root@pam` stays the way in that needs no directory
- the datacenter firewall is enabled only with permissive host policies and the node firewall off, so that only VM-level rules (the sandbox host's) take effect

### TLS to a Proxmox node

The token goes to whoever answers under a node's name, so the tools and Terraform check first who that is.

- **Two checks, always both:** the certificate **MUST** chain to the node's pinned CA file (`api_ca_file`), and it **MUST** hold the host of `api_url`, a name or an address. Through a tunnel it is still the node's own host that counts, not the tunnel's end. There **MUST NOT** be a switch that turns one of them off.
- **The pin holds exactly the node's own CA.** `make proxmox-access-bootstrap` writes it, again after a rebuild. For a node with `api_public_ca: true` it also holds the public CA's roots, all that are in [`public-ca-roots.pem`](../../metadata/certificates/public-ca-roots.pem) and no other. The node's own CA stays in it, because a rebuilt node has only its own certificate again. `make config-check` refuses any other content.
- **With the public roots, `api_url` MUST name the host.** A public CA signs for anybody, so only the name tells the node from a stranger, and a public certificate holds no private address.
- **Terraform** gets the pins of its nodes as the only CAs: `SSL_CERT_FILE` names them, and `SSL_CERT_DIR` keeps out the system's own, which it would read as well.
- **What `api_public_ca` costs.** With the node's own CA alone, posing as the node takes the node's key. With the public roots, it is enough to get a public certificate for its name and to redirect the traffic: somebody who controls the zone at the DNS provider, or the token for the certificates, and a path in the network could collect API tokens. So it is the operator's decision, in a decision record.
- <a id="nodes-without-dns"></a>**Without DNS** a name leads nowhere, and the DNS servers may be VMs on these nodes. Then one line per node does, first in the hosts file of the workstation, because it outlives a toolbox that is recreated:
  ```bash
  echo "192.0.2.11 node01.lab.example.net" | sudo tee -a /etc/hosts
  scripts/toolbox getent hosts node01.lab.example.net     # must print the address
  ```
  On macOS the toolbox asks the workstation for names, so the line counts at once. On Linux Podman copies the file when it makes the toolbox. If the second command prints nothing, put the line into the toolbox too; it is gone when the toolbox is recreated, but then the copy has it:
  ```bash
  scripts/toolbox sh -c 'echo "192.0.2.11 node01.lab.example.net" >> /etc/hosts'
  ```
  Take the lines away again once the DNS servers answer: an old one would hide a changed address.

### GitHub Apps

Each agent, the coordinator included, works on GitHub through an App of its own, installed in the organization by the operator. The configuration lists what the Apps may do (`agent_host_github_permissions` in `metadata/config/private/agent-hosts.yaml`), and the agent host role narrows every token to that list.

- An App **MUST** hold only read or write on repository contents, pull requests, issues and organization projects, and read on metadata, checks, statuses and actions; nothing else.
- No App **MAY** hold administration, of a repository or of the organization, nor workflows, secrets, environments, members or webhooks: each of these would let an agent change the guardrails, read the Actions secrets or widen its own access.
- Only the operator changes an App's permissions, and the list in the configuration in the same step.
- **Keys.** An App's private key exists only where it is used: root-only on an agent's host, and the coordinator's with mode `0600` in the workstation's key folder. A lost or exposed key is replaced by a new one on the App's page, never restored ([reissuable secrets](#reissuable-secrets)).
- **The check:** `gh api apps/<app> --jq .permissions` shows what an App may do, and needs no key; it **MUST** equal the configuration's list for every agent's App. An App's own token can't list the organization's installations (HTTP 403), which is what no administration looks like from inside.

#### The App of the automation hosts

All automation hosts share one App. Its name and numbers are `github_app` in the configuration's `metadata/config/private/playbook-runner.yaml`.

- It **MUST** hold read on repository contents, with the read on metadata that GitHub adds to it, and nothing else. It **MUST** be installed on the configuration's repository only (unchecked).
- Each host **MUST** have a private key of its own, so that one host can be cut off without the others. The operator installs it (`make agent-github-key`), root-only, and a key of another App is refused. A rebuilt host gets a new one, and the older one **MUST** be deleted on the App's page (unchecked).
- A token **MUST** be narrowed to that one repository and to reading. The host makes one only while its converge reads the repository, and revokes it at once. The key and the token are for root alone. They **MUST NOT** be printed, logged, or given to the container that runs the playbooks.
- Without its key a host gets everything but the configuration, the core, and the image, and the converge says at its end what to do.

#### GitHub from the toolbox

A command that the operator runs in the toolbox and that needs GitHub gets a token of its own ([`scripts/command_token.py`](../../scripts/command_token.py)). Nobody logs in there.

- **The key:** the coordinator's App key is a file in the workstation's key folder, the configuration's `secrets/runtime/`, under the name that `coordinator_github_app.key_file` in `agent-hosts.yaml` gives. Only its owner **MAY** read it (mode `0600`; the tools refuse it otherwise), so the operator, and whatever runs as the operator there. It **MUST NOT** be on an agent host: agents there use their own App.
- The token is made for that one command from this key, in the toolbox on the workstation. It **MUST** be for one repository and hold only the rights that the step needs: reading, unless the step pushes. A token that GitHub makes wider is revoked and refused. Only `make github-check` **MAY** read all repositories and the Project.
- A command with a token that may write **MUST** run its own fixed steps only: push one new branch, open one pull request on hold. It **MUST NOT** take a command, `gh` arguments or a branch name from outside, and **MUST NOT** push to `main` or merge. In a repository without branch rules, such as a private one on the Free plan, GitHub would allow the token both, so nothing but the command prevents it. An installation records that as an accepted risk.
- **Which commands ask for what:**

  | Command | Token | Does with it |
  |---|---|---|
  | `make github-fetch`, `make github-update` | Reads the configuration; the core is public and needs none | Fetches `main`; `github-update` then brings both checkouts forward, and leaves one with local work alone |
  | `make github-check` | Reads every repository and the Project | Compares. GitHub shows a repository's merge settings only to a login that may write, so in the toolbox these are listed as not compared |
  | `make command-token-check` | Reads the one named repository | Shows that the way works |
  | `make host-key-repin`, `make automation-host-key`, `make pins-pr` | Reads the configuration first. Then the command shows the change, and only after the operator typed `open` one that writes contents and pull requests there | Pushes one new branch, `host-key/…`, `automation-key/…` or `pins/…`, and opens one draft on hold. A pin is a plain file: a link or a deleted one is refused |

  No command merges. Merging is the operator's, on GitHub.
- The token **MUST** be only in the environment of the `git` and `gh` processes that use it: in no file, image, container setting, command line or output. Git gets it for that one repository only.
- **Those processes MUST NOT read anybody's settings:** not the checkout's, the home folder's, the machine's, or the caller's environment. A setting can send a token elsewhere, use another login instead, or start a program that then has it. So Git doesn't run in a checkout while it has the token, but in a new, empty repository of that command; commits go between the two in a step of their own, on this machine and without the token.
- Each such process ends after five minutes, with what it started. A program that detaches itself goes on, but its token is revoked by then. Git's background maintenance, which detaches itself, **MUST** be off there.
- The token is revoked when the command ends, also after an error or Ctrl-C.
  - **A closed terminal, a killed Podman client, or Ctrl-C without a terminal doesn't end the command:** they don't reach it inside the container. It runs to its end, so a push still goes through, and only then the token is revoked. Whether a pull request was opened shows on GitHub.
  - After a `kill -9` inside the container or a power cut nothing revokes the token. It lives until GitHub ends it, an hour at most.
- On Windows, a key file on a Windows drive may look readable by everyone inside the container, and then the tool refuses it. Nobody has tried that.
- Its pull request shows the coordinator's App as the author, so the text **MUST** say which command opened it and that the operator ran it.
- Once per workstation, `make command-token-check REPOSITORY=<name>` shows that the whole way works. It only reads.

---

<a id="access"></a>
## 2. Access

Where agents run their tools is in the [technical specification](./technical-specification.md#execution-environment). Proxmox pools, which bound what an identity can write to, are [there too](./technical-specification.md#proxmox-pools).

### Who approves what

An index of existing rules; the linked text is the rule. These standing approvals hold in an installation once its operator has adopted this specification; until then each action needs a [grant](#grants).

| Action | Approved by | Rule |
|---|---|---|
| Tier 0 and Tier 2 work | Standing, within the resource class | [Access tiers](#access-tiers) |
| Work on the sandbox host and its guests | Standing, except its replacement, firewall and secrets | [The sandbox host](#the-sandbox-host) |
| Tier 1 reads as `agent-ro` | Standing | [Reads as `agent-ro`](#reads-as-agent-ro) |
| Copying the repository and finished work to and from the agent VMs, as `agent` | Standing, with the operator's SSH key | [Copies to the agent VMs](#copies-to-the-agent-vms) |
| Other Tier 1 reads | The operator, per session | [Grants](#grants) |
| Tier 3 commands | The operator, per command | [Grants](#grants) |
| sudo for `agent-rw` | The operator, naming hosts and hours | [Elevated access](#elevated-access) |
| Merging a PR, pushing to `main` | The operator only | [Pull requests](./ai-pdlc-specification.md#merging) |
| Creating a private repository in the organization, for a ticket | The operator, per repository | [Creating a repository](./ai-pdlc-specification.md#creating-a-repository) |
| Changing an agent guardrail | The operator only | [AI-PDLC gates](./ai-pdlc-specification.md#in-the-loop) |
| Changing how a secret is sourced or injected | The operator, in a decision record | [Secrets Manager integration](#secrets-manager-integration) |
| Adding a key to the agents project (`grumpyLab-agents`) | The operator, in a decision record | [Secrets Manager integration](#secrets-manager-integration) |
| Creating a Bitwarden machine account | The operator | [Secrets Manager integration](#secrets-manager-integration) |

### Access tiers

A command's tier is the higher of the class of what it touches and the identity it runs as: a read that runs as a Tier 2 identity is Tier 2, and a read-only identity never lowers a command that touches a Tier 3 class.

| | Tier 0 — Local | Tier 1 — Observe | Tier 2 — Bounded change | Tier 3 — Platform change |
|---|---|---|---|---|
| **Touches** | The repository, the toolbox, CI | Live systems, read only | Agent-owned resource classes only: the [agent sandbox](./technical-specification.md#agent-sandbox) ([its host](#the-sandbox-host), VM `1070`, and guest VMIDs `6000-6999` with their pools) and the `templates` pool on any node ([cloud templates](./technical-specification.md#cloud-template-lifecycle)) | Anything shared or in production: the `production`, `foundation` and `agent-hosts` pools, host configuration, DNS, firewalls, Secrets Manager, access and ACLs, sudo |
| **Identity** | None | `agent-ro` (no sudo) and the per-node [Tier 1 Proxmox identity](#tier-1-proxmox-identity); other read-only, per-service scoped tokens | `agent-rw` inside the sandbox, and tokens scoped to one resource class (`template-builder`, `sandbox-operator`, `host-key-reader`, the inner `agent@pve`) | Operator credentials, root, write-capable platform tokens (for example `terraform@pve`), and `agent-rw` with [elevated access](#elevated-access) |
| **Executes** | Agent | Agent | Agent | The agent after the operator approves the exact command, or the operator |
| **Approval** | Standing | Standing for [reads as `agent-ro`](#reads-as-agent-ro); a Tier 1 [grant](#grants) for other identities | Standing within the resource class | A Tier 3 [grant](#grants) per command |
| **Guardrail** | `allow` | No question for reads as `agent-ro`; for other identities `allow` inside a grant (session-scoped), otherwise `ask` | `allow` for the class's Make targets | `ask` or `deny` |
| **Record** | Commit and CI | Results that matter in the work backlog; a grant, where one is needed, recorded before use | A run record in the work backlog | A run record in the work backlog with the command's output |

### Protection classes

What a machine does decides how strictly it is protected:

| Class | What it holds | Who changes it |
|---|---|---|
| Foundation | Hypervisors, storage, firewalls, DNS and directory servers | Only the operator, until the operator hands this class or a kind of host in it over to automation |
| Workload | The machines that run services | Only the operator, until the operator hands this class or a kind of host in it over to automation |
| Sandbox | Throwaway machines | The agents |

- **Handing over** is a decision of its own, in a decision record: it names the class or the kind of host, and the identity that automation uses there. Before it, automation **MUST NOT** change such a host.
- **Automation** here means automation that logs in from another machine. A machine that installs its own system's updates is not meant.
- Agent hosts and automation hosts are in no class yet.
- The classes change no right and no [tier](#access-tiers). A change that the operator approved as an exact command counts as the operator's, also when an agent runs it.

### Reads as `agent-ro`

Reads as `agent-ro` have the operator's standing approval, so that discovery costs as little as possible, and need no grant. They are logins with `scripts/agent-ssh agent-ro@<host>` on every host that has the account, and reads that use its Proxmox token or login, such as `make pve-read`, `make agent-access-sudo-report`, `make agent-host-status` and `make preflight`. The account has no sudo, so the host's own permissions are the limit. These rules hold for every such read:

- output **MUST NOT** contain secret values or private keys: do not read a file that may hold one, or remove the value on the host before it is printed
- a read **MUST NOT** put noticeable load on a production service, for example by scanning, flooding or repeating heavy queries
- host keys **MUST** be [checked strictly](#agent-access-requirements), through the jump host
- a denied action **MUST NOT** be tried again by other means, such as another account, path or host
- the login **MUST NOT** be used to go on to another host or account, to open a tunnel, or to change anything

`make agent-host-status` also shows the permission prompt each agent session waits on. On the host, the managed hook `pending-prompt` writes it to a file that only `agent-ro`'s group may read. Each entry **MUST** hold only:
- the tool, the session and the folder;
- for a shell command, the program and at most its subcommand words;
- for a file tool, the path.

The hook **MUST NOT** write an argument, option value, file content or environment value. It keeps only words known to be safe, instead of looking for secrets ([how](./technical-specification.md#agent-hosts)).

### The sandbox host

All work on the agent sandbox host and its guests has the operator's standing approval: for the sandbox host (`testbed01`, VM `1070` on `node01`) and the guests on it, and for nothing else on that node:

| On the sandbox host | Tier | Identity |
|---|---|---|
| Start, stop, snapshot, reset, read its SSH host key, compare its firewall | 2, standing | `sandbox-operator@pve` |
| Converge it, and everything inside it | 2, standing | Its first login or `agent-rw`; `agent@pve` |
| Replace it (`make sandbox-host-apply`) | 3 | `terraform@pve`, which can also change production VMs |
| Change its outer firewall | 3, operator only | `terraform@pve` |
| Store its secrets in `.env` or Secrets Manager | 3, operator only | The operator's |

- An agent **MUST NOT** stop, reset or rebuild the host while another session's guest has time left. `sandbox-host-check SANDBOX_ARGS=--empty` shows it, and the rebuild starts with it (unchecked for a stop or a reset).
- The agent guard doesn't ask for the host's rebuild, check, converge, host key, snapshot and reset. It refuses `sandbox-host-apply` (`tests/test_agent_guard.py`).
- <a id="standing-sudo"></a>**Standing sudo.** `agent-rw` has sudo on this host for as long as it lives, and only there. This is the one exception to the 72 hours of [elevated access](#elevated-access). The [weekly patch test](./technical-specification.md#patch-test) needs root, and nothing but a rebuild could renew a grant that ended. Root there stays behind the outer firewall, which the host cannot change. `outer.agent_rw_standing_sudo` turns it off.

### Copies to the agent VMs

Where the agent VMs have no GitHub access of their own, sessions on the operator's workstation carry work to and from them, with the operator's standing approval. No grant is needed for what is listed here, and nothing else is covered:

- **Login:** with the operator's own key, as `agent` on the agent VMs (`workbench01`, `workbench02`), with the host key [checked strictly](#agent-access-requirements). This is an exception to two rules there: agents use their own credentials, and they go through the jump host.
- **Sending:** the newest `origin/main`, by the [runbook's commands](../runbooks/converge-agent-host.md#4-first-use), and then `scripts/toolbox make check`. The toolbox is rebuilt only if it warns that its image is stale. The commands reset the checkout, so a session **MUST** first look for uncommitted files and for commits that `main` lacks, and stop if it finds any.
- **Fetching:** finished work, such as branches and drafts.
- **Not covered:** other hosts or accounts, admin rights, starting or stopping the agent sessions, and their sign-in. The sessions' own configuration folder **MUST NOT** be read.
- **End:** when the agent VMs have their own GitHub access, or when the operator says so.

### Grants

A grant is the operator's permission, in the operator's own words, quoted verbatim. Tier 3 commands need one, and so do Tier 1 reads with an identity other than `agent-ro`. Both use the same form:

- **Holder:** exactly one session, the one the operator is speaking to unless the operator names another.
- **Scope:** for Tier 1, the [Tier 1 catalog](#tier-1-catalog), whole or limited to named hosts (for example "Tier 1 for this session" or "Tier 1 on node02"); for Tier 3, the exact command, or for [elevated access](#elevated-access) the hosts and duration.
- **Expiry:** for Tier 1, the end of the session or an earlier end the operator states; for a Tier 3 command, one execution; for elevated access, the stated duration.
- **Record:** the quoted words, holder, scope, and expiry are written to the work backlog or the coordination record before the grant is used.

A grant **MAY** be given at any point in a session. A coordinating session **MAY** relay a grant to one named session, verbatim; a relayed grant without the operator's quoted words is invalid. A grant **MUST NOT** be widened, carried over to another session, or, beyond the standing approval for [reads as `agent-ro`](#reads-as-agent-ro), persisted as `allow` rules in `.claude/settings.json` or `.claude/settings.local.json`. In Claude Code a Tier 1 grant is applied as session-scoped allow rules (such as `--allowedTools`) or as per-prompt approval, and the `ask` rules and the agent guard's questions remain the default when no grant exists. An allow rule may not silence a question from the guard; then each read is approved at its prompt. Without a grant, the agent queues the action as a `DISCOVER` item or a Tier 3 backlog step ([AI-PDLC](./ai-pdlc-specification.md#in-the-loop)).

### Grants by ticket number

The operator **MAY** give a [grant](#grants) with no more than a ticket's number, for example "ticket 12 approved". Every rule under [Grants](#grants) applies here too: for Tier 3 the exact command, one session and one run. The ticket only saves repeating the words:

- **The Approval section.** Before the operator is asked, the ticket **MUST** have a section titled "Approval" with the exact command, the hosts and paths, the one session that runs it, the preconditions, and what stops the work.
- **What counts** is a message that the operator typed in the session that runs it. A coordinating session **MAY** also pass the operator's approval on, exactly as [Grants](#grants) allows it: to one named session, with the operator's own words and the ticket's number. Every other message, a comment or a label on the ticket, and a copy of the operator's words is only a record and never an approval. A PR approval counts only once [its own rule](#grants-by-pr-approval) is in force.
- **What it covers** is the section as it stood when the operator was shown it. If the ticket's text was edited since, the session **MUST** ask again. It checks that right before the run.
- **When it lapses.** 24 hours after the operator's message. The run **MUST** start before then.
- **The record.** Before the run, the session copies the section and the operator's words into a comment on the ticket. The copy **MUST** say itself that it is a record and not an approval.
- **Doing it.** If the preconditions hold, the session does exactly what the section says and posts what was checked, and the output without secrets. Anything outside the section, or a precondition that fails, **MUST** stop the work, and it goes back to the operator.

### Grants by PR approval

This section says when a PR approval counts as a Tier 3 [grant](#grants).

**Not in force until a reviewed change to this section says so.** Until then, no PR approval is a grant. It can come into force only when every session other than the operator writes on GitHub under an identity of its own, so that an approving review from the operator's account can only be the operator's. Its conditions:

- the changes are tracked in [tickets](./ai-pdlc-specification.md#tickets);
- agents open PRs under their own GitHub identity, because GitHub does not let an author approve their own PR;
- agents cannot approve or merge as the operator;
- `main` is protected, so that an agent can't merge its own request. Whether the rule may come into force without that protection is the operator's decision;
- sessions on the operator's workstation don't write as the operator.

An installation records the state of each condition in its private records.

Once it is in force:

- **What the PR names.** Its description has a section titled "Tier 3 command for approval" with exactly one command in full, its target hosts, the one session that will run it, and where it runs: a session on the operator's workstation, or another host the operator has named.
- **What counts.** Only an approving review that the operator submits on that PR. A merge, a comment, a label, a ticket's status or an automated approval is not a grant.
- **What it covers.** That command, exactly as written, run once by that session. A failed or interrupted run uses the approval up. Anything else needs its own grant, including a retry, a changed argument or host, the plan or check-mode run before it, and a rollback.
- **When it lapses.** 24 hours after the approving review is submitted. The run **MUST** start before then; after that it needs a new approval.
- **What voids it.** Any commit pushed to the PR, or any edit to its description, after the approval and before the run. The session **MUST** check for both, and that the approval has not lapsed, immediately before it runs the command.
- **What it never does.** It is not a Tier 1 grant or [elevated access](#elevated-access), and it does not replace a guardrail, such as a `deny` rule or a confirmation typed at a terminal.
- **Order.** If the command depends on changes in the PR, it runs only after the operator has merged them.
- **Record.** Before the run, the session records the link to the approval, the command as approved, the approved commit and its own name; these stand in for the operator's quoted words. The command's output is recorded afterwards.

### Tier 1 catalog

For `agent-ro`, this table is guidance: it shows what is known to work, and other [reads as `agent-ro`](#reads-as-agent-ro) need no entry. For every other identity it is a limit: a Tier 1 grant covers only these commands, and adding an entry is a reviewed change to this table. An installation marks each entry **pending** until its condition is met; until then it is classified by the rule above.

| Host class | Command | Identity |
|---|---|---|
| Jump hosts (`bastion01`, `bastion02`) | `scripts/agent-ssh agent-ro@bastion01.lab.example.net '<command>'`, for example with `dig @<server> <name>`, `ping -c <n> <address>`, or `ip neigh` | `agent-ro` |
| Managed Linux hosts, through a jump host | `scripts/agent-ssh agent-ro@<host>.lab.example.net '<command>'` with commands that need no sudo, such as `lsblk`, `findmnt`, `df`, `ss -tln`, `systemctl status <unit>`, `journalctl -u <unit>` (where readable), `cat` of world-readable files | `agent-ro`, where the `agent_access` role is applied |
| Proxmox nodes (API) | Read-only API reads: storage, VM lists, and configuration, the API form of `pvesh get`: `make pve-read PVE_READ_ARGS='<node> <path>'`, for example `/cluster/resources`, `/nodes/<node>/storage`, `/nodes/<node>/qemu` | [Tier 1 Proxmox identity](#tier-1-proxmox-identity), where it is applied and its secret stored |
| OPNsense (API) | `make ansible-validate-opnsense`, and the alias comparison of `opnsense-aliases.yml` in check mode | A read-only OPNsense API user; the comparison also needs its read privilege on the firewall aliases |
| Proxmox, private Terraform root | `make tf-plan-private` | A read-only plan identity; with a token that can write, the plan is Tier 3 by identity |
| Converged hosts | `make ansible-check` | `agent-ro`; with Ansible's login it is Tier 3 by identity |
| Storage hosts (NFS) | `make validate SERVICE=nfs`, which reads the export table and changes nothing | Ansible's login with `sudo`, for the one read of a table that only root may read, or root; both are Tier 3 by identity |

Read-only commands that run as a Tier 2 identity, such as `make template-list`, `make template-plan`, `make template-pending`, `make sandbox-list`, and `make pve-host-key` (the `host-key-reader` token, [held like a Tier 2 credential](#proxmox-api-identities)), are Tier 2 by the rule above and need no grant.

### Elevated access

Time-bound elevated access, such as passwordless sudo for `agent-rw` or the temporary root key seeded by `make agent-access-seed`, is an explicit Tier 3 grant, for at most 72 hours:

- the grant names the hosts and a duration of at most 72 hours, with one exception, [the sandbox host](#standing-sudo);
- the expiry **MUST** be persistent: it is enforced on the host and survives a reboot (the `agent_access` role's expiry timer), and the expiry time is recorded in the work backlog;
- renewal **SHOULD NOT** depend on a grant that may have lapsed; `make agent-access-sudo-grant` renews `agent-rw` sudo on the Proxmox nodes as `root`, with its password typed each time in the toolbox or with the operator's own key from their machine; through Ansible, with Ansible's login, on VMs; and over the operator's own login on a jump host that is no VM of the inventory ([Granting sudo](../runbooks/grant-agent-sudo.md)). The agent VMs never get it;
- the grant **MAY** reach the Proxmox nodes through a jump host, with one login and one sudo there (`AGENT_SUDO_VIA`), over the jump host root's own SSH to the nodes. That path exists anyway, so it adds no trust. Host keys **MUST** be checked strictly against the keys pinned in the configuration, passed for that run only, never against the jump host's own known hosts, and the direct path stays as the fallback;
- a grant on a VM that holds the LDAP directory reaches the whole directory: root there can read and change every person's account in it, not only that host. The command says so before it runs, and the operator decides at each grant.

How to grant, renew and revoke it is in the runbook [Grant agents sudo for a limited time](../runbooks/grant-agent-sudo.md).

### Agent access requirements

- agent credentials **MUST** be distinct from operator and automation credentials, least-privilege, and revocable independently; the one exception is [copies to the agent VMs](#copies-to-the-agent-vms)
- agents **MUST NOT** reach the certificate stores or the certificates' DNS token: the token **MUST NOT** be in a secrets-manager project an agent can read, and the toolbox path refuses to run on an agent host ([certificates](./technical-specification.md#bootstrap-from-the-toolbox))
- agent SSH access **MUST** use two local accounts, each with its own key and a UID/GID reserved by an LDAP placeholder (the configuration's `metadata/config/shared/defaults/agent-access.yaml`; an installation's jump hosts and key sources in its `metadata/config/private/agent-access.yaml`): `agent-ro` for Tier 1, which **MUST NOT** have sudo, and `agent-rw` for Tiers 2–3, whose passwordless sudo **MUST** be an [elevated-access](#elevated-access) grant, except on [the sandbox host](#standing-sudo); downstream hosts **MUST** accept both keys only from the agent jump hosts
- `agent-ro` may read system logs, through the groups `systemd-journal` and `adm` where a host has them. These are its only groups. Logs can hold names, addresses, and whatever a program writes by mistake, so a program that logs a secret is a defect to fix at the source
- the agents' public keys are kept in the configuration's `agent-access.yaml`, each with the date it is to be replaced, and hosts accept exactly those. The date is tracked there, not enforced on each host; `make config-check` warns from 14 days before
- <a id="agent-jump-hosts"></a>there are two agent jump hosts (`bastion01` and `bastion02`), and agents use whichever is up. No other host is a jump host, and agents get no direct SSH path around them, except for [copies to the agent VMs](#copies-to-the-agent-vms). The tooling takes several jump hosts in the order to try them (`agent_access_jump_hosts` in `agent-access.yaml`), and every hop uses the first one whose SSH port answers (`scripts/agent-jump`). A jump host is used only once its host key is pinned and its name and address are in `agent-access.yaml`
  - All jump hosts **MUST** be names in one domain. With an entry from another domain, or an IP address in the list, every connection behind a jump host is refused, also those that another entry could have carried. `make config-validate` refuses such a list
  - A new jump host also needs its address in `agent_access_key_sources`, and its name on the `Match !host` line of the configuration's `metadata/config/private/ssh/agent_ssh_config`; the checks fail while that line and the setting differ
  - A jump host accepts each agent account's key only from that account's own list of networks, `agent_access_jump_host_sources` in the same file: there the agents' own addresses count, not the jump hosts'. The converge of a jump host stops when a list is missing
  - For recovery while DNS is down, `agent_access_jump_addresses` gives a jump host's address, which **MUST** be one of `agent_access_key_sources`. When the name doesn't resolve, the hop goes there, and ssh checks the host key pinned under the name
- agent and agent-access SSH connections **MUST** check host keys strictly against the configuration's `metadata/config/private/ssh/known_hosts`; a changed host key **MUST** be verified out of band before that file is updated. A host key is verified by the path that built the host:
  - hosts built by automation (for example template build VMs and sandbox guests) are pinned by their tooling, which reads the key from the guest; no manual check is needed;
  - for other Proxmox VMs, `scripts/pve-host-key` (`make pve-host-key`) is the check: it reads the key through the QEMU guest agent over the TLS-pinned API, refuses to overwrite a different pinned key without `--replace`, and pins only the IP addresses the guest itself reports;
  - any other host (hypervisors, appliances, hosts without a guest agent) is verified from its console by comparing fingerprints;
  - a key that has not been verified by one of these paths **MUST NOT** be pinned or used by any path that feeds automation
  - a new host key **MUST NOT** be used before the pull request that pins it is merged, also not for the first converge of a new or rebuilt VM. Hosts that their tooling pins (above) need no pull request. Two commands are the exception: each pins the key that it has checked itself, goes on at once, and the pin **MUST** reach the configuration through a pull request afterwards:
    - `make node-first-login`, after the operator compared the key at the node's console ([first login](#first-login-on-a-node));
    - `make sandbox-host-rebuild`, which reads the key through the outer node's API ([the rebuild](./technical-specification.md#the-sandbox-hosts-rebuild))
- agents **MUST NOT** read the root `.env`, runtime key material, Terraform state, `terraform.tfvars`, or saved Terraform plan files (`*.tfplan`), which can contain secret inputs and prior state; credentials are injected at runtime
- client-side guardrails such as [`.claude/settings.json`](../../.claude/settings.json) and [`.github/hooks/agent-guard.json`](../../.github/hooks/agent-guard.json) deny or prompt for Tier 3 commands but are **not** a security boundary; credential scope is the boundary
- [`scripts/agent-guard`](../../scripts/agent-guard) decides by what a command runs, not by the words in it:
  - it refuses Tier 3 applies, reads of protected files, merging a PR or turning on auto-merge, every push that can reach `main`, and a force push other than `--force-with-lease`
  - it asks before a login, Ansible run, Make target or script that reaches a live host or uses operator access, and whenever it can't see the real command or target
  - it gives no answer for local work, [sandbox](./technical-specification.md#agent-sandbox) guests (`sbx-*`) and [reads as `agent-ro`](#reads-as-agent-ro), so the other rules decide
  - it asks for a Make target it does not know when the target's name or recipe reaches a live host
  - on Copilot surfaces a question becomes a refusal, because not every one of them can ask
- Per-surface guardrails and tier ceilings:

  | Agent surface | Guardrail | Tier ceiling |
  |---|---|---|
  | Claude Code | `.claude/settings.json`, managed settings, and the `PreToolUse` agent guard | Tiers 0–3 as individually approved |
  | Copilot cloud agent | Runner isolation, no secrets, and `.github/hooks/agent-guard.json` | Tier 0 |
  | Copilot CLI | `.github/hooks/agent-guard.json`; verify the logged payload before enabling enforcement | Tier 0 until the logged check passes; Claude-equivalent tiers after |
  | VS Code agent mode | Preview hook in `.github/hooks/agent-guard.json`; requires a trusted folder and hooks enabled | Tier 0 until the logged check passes |
  | JetBrains and other clients | No known pre-tool hook | Tier 0 |

  Any agent surface without a pre-tool hook is limited to Tier 0.

---

<a id="secrets"></a>
## 3. Secrets

### Handling

- Non-secret configuration, topology, and defaults stay in Git.
- Plaintext secrets **MUST NOT** be committed.
- <a id="a-file-with-a-secret"></a>**A file with a secret is written in its own place at once.** Ansible's `copy` and `template` put what they write into a temporary file first, on the controller and on the host, and a run that is killed can leave it there. A task that writes a secret **MUST** use the module [`secret_file`](../../orchestration/ansible/plugins/modules/secret_file.py), with `no_log`: it writes beside the target, with the final owner and mode before the first byte. An exception **MUST** have its reason in `tests/test_secret_file.py`.
- **Bitwarden Secrets Manager** is the source for unattended automation.
- A local **Vault** (HashiCorp Vault or OpenBao) is planned as a later phase, for per-machine identities and short-lived access.
- `sops` + `age` or **Ansible Vault** **MAY** still be used for temporary encrypted bootstrap material when a vault-backed workflow is not yet available.
- Local `.env` files remain operator-local and gitignored.

### Reissuable secrets

- **Recreated, not stored.** Where the issuer makes a new secret at no cost and the old one can be revoked (GitHub App keys, API tokens, the agents' SSH keys, machine tokens), the secret **MUST** exist only where it is used. A lost one **MUST** be replaced, never restored: each stored copy would only be one more place to leak from. A workstation's machine token for the secrets manager that reads every secret, as with a single project, would also hand any such copy to every session there.
  - **One exception, named secret by secret:** a reissuable secret that a [disposable host](./architecture-specification.md#disposable-hosts) needs for its rebuild **MAY** be stored in the secrets manager when the operator has decided it for that secret, in a decision record. It is scoped as narrowly as the issuer allows, and **MUST NOT** be in the agents' project. It is still replaced, never restored, when it may have leaked. A key that a host makes itself is not covered, nor are an agent host's own credentials (its GitHub App key and its secrets-manager token) and an automation host's GitHub App key: a rebuilt host gets new ones from the operator. Today it is the certificates' DNS token; a mail provider's login needs its own decision, if it can be issued again.
- **Stored.** Secrets that can't be reissued **MUST** be kept in the secrets manager and in the installation's offline copy: root passwords of physical devices, recovery codes, encryption keys of backups, and a CA's private key.

### Leakage prevention

The repository baseline for secret leakage prevention is intentionally shared between local development and CI.

The implementation **MUST**:

- use a repository-local gitleaks configuration as the single policy source for local and CI scanning
- enforce local commit-time scanning through pre-commit hooks
- enforce CI scanning on both `push` and `pull_request` events, except in a [private repository without forks](#one-scan-per-push)
- run CI scans against full reachable git history before public release readiness checks
- fail CI on findings and publish SARIF results for security visibility: as a workflow artifact always, and to GitHub code scanning when it is enabled for the repository (public, or private with GitHub Advanced Security); an unavailable code-scanning upload **MUST NOT** mask the scan result
- keep scan output redacted and avoid printing raw secret values in CI logs

**No secret in notes.** The notes of a VM, a container or a node in Proxmox VE **MUST NOT** hold a password, a key, a token or a product key: everyone who may see the machine's settings reads them, and they are in each of its backups. `make pve-notes-check` says where one stands and never shows it. `make pve-read` leaves notes and comments out of its answers; `--notes` shows them, and an agent **MUST NOT** use it on a machine that the check has named.

Operational notes:

- local hook and CI behavior **MUST** remain aligned so developers see failures before review
- repository examples such as `.env.example` and `terraform.tfvars.example` **MUST** remain non-secret templates
- operator secret resolution uses protected local inputs and Bitwarden Secrets Manager

Operator guidance:

- do not pass secrets directly on command lines when a file or environment reference is available
- use protected runtime inputs for machine-account tokens
- remove synthetic test artifacts immediately after validating controls

The controls in place: one policy, [`.gitleaks.toml`](../../.gitleaks.toml), for the hook before each commit ([`.pre-commit-config.yaml`](../../.pre-commit-config.yaml)) and for CI ([`secret-scan.yml`](../../.github/workflows/secret-scan.yml)). It finds API tokens and credentials, private keys and files that usually hold one, kubeconfig, Terraform state and variables, and a committed `.env`.

#### One scan per push

A private repository that allows no forks **MAY** scan on `push` only. Every commit of its pull requests is pushed to the repository itself, so the push has scanned it already, and each further run there is billed as a full minute. Nothing may be checked less:

- The scan **MUST** run on a push to any branch, over the full history of every branch, and fail on a finding.
- It **MUST** use the branch's own `.gitleaks.toml`. On every branch but `main`, a second pass in the same job **MUST** follow, run from a checkout of `main`: with `main`'s `.gitleaks.toml` and `.gitleaksignore`, and with `--ignore-gitleaks-allow`. So an old branch is scanned with the rules that `main` got since, and a branch can't pass by accepting its own finding, in the ignore list or in a comment.
- If `main` can't be checked out, the scan **MUST** fail.
- <a id="accepting-a-finding"></a>**A finding that is no secret:** the text **SHOULD** be changed in the unmerged branch, with the commit that has it rewritten. Accepting it is the last resort, and goes through `main`'s `.gitleaksignore` in a pull request of its own. A `gitleaks:allow` comment **MUST NOT** be used in such a repository.
  - The entry **MUST** be `file:rule:line`, without the commit: one with the commit stops counting when the branch is rebased. It accepts whatever that rule finds on that line, in any commit.
  - **This pull request is the only one that is merged with a red scan,** because `main` doesn't accept the finding yet. The operator **MUST** see three things first: it changes only `.gitleaksignore`, its first pass is green, and its second pass shows only the findings that its new entries name.
  - The scan covers every branch, so one finding turns all of them red. After the merge every open branch **MUST** be rebased once, and its scan stays red until then.
- **The workflow comes from the branch too.** On `pull_request`, GitHub runs the merged workflow file; on a push it runs the branch's own. So a pull request **MUST NOT** be merged while its branch's `secret-scan.yml` differs from `main`'s, unless changing that file is what it is for: it is rebased first. When a new version of the workflow is merged, every open branch **MUST** be rebased once.
- A repository that becomes public or allows forks **MUST** scan on both events again before that change.

### Secrets Manager integration

For unattended automation, the intended secret source is Bitwarden Secrets Manager with a scoped machine account and a `BWS_ACCESS_TOKEN`. The machine-account token **MAY** be stored in the repo root `.env` (mode `0600`, gitignored) as an accepted risk that the operator records; a value injected at runtime takes precedence. The token **MUST NOT** be committed to Git, passed in command arguments, or logged. The target model has separate read-only and read-write identities that limit blast radius, and autonomous rotation.

Secrets Manager push and retrieval helpers use a project ID and a key catalog. The Podman secrets role retrieves keys on the Ansible controller; see its [role documentation](../../orchestration/ansible/roles/podman_bitwarden_secrets/README.md). The toolbox includes `bws` and the SDK for those paths. How the tools find a secret is in the [technical specification](./technical-specification.md#secrets-manager-integration), and the operator's steps are in [Store and change secrets](../runbooks/manage-secrets.md).

Secret sourcing:

- A secret **MUST** reach a VM or container only through automation: its converge, its deployment, or a target of its own. It is never placed there by hand ([disposable hosts](./architecture-specification.md#disposable-hosts)).
- Secret sources **MUST** be platform-agnostic: each source works on every host that runs the tooling (operator workstations, the jump hosts, and scheduled contexts), supports unattended refresh, and does not depend on an OS-specific credential store.
- Any change to how a secret is sourced or injected **MUST** be an operator decision recorded in the installation's decision records before it is implemented. The record **MUST** argue from concrete deltas: which secrets and hosts change, what each host can then read or write, and what risk is added or removed. Agents **MUST NOT** change sourcing or injection on their own initiative.

Changes to the root `.env`:

- Changes the operator applies to `.env` **MUST** be delivered as a script, never as instructions to edit the file by hand. The script **MUST** back up `.env` first (mode `0600`), print variable names only (never values), prompt with hidden input for tokens, and be safe to re-run.
- Recurring operations (copying values from a file, renaming variables, filling missing values from Secrets Manager) **SHOULD** use a reviewed repository tool rather than a one-off script. That tool is `scripts/env-set` (`make env-set`; [its cases](../runbooks/manage-secrets.md#4-change-env)).

Keys and accounts:

- Each sensitive value **MUST** be one Secrets Manager secret. The key is the **exact, case-sensitive environment variable name** consumed by the relevant workflow.
- **Two machine accounts:** one that can read and write, `grumpylab-bootstrap`, for the operator's workstation, and one that can only read the agents project, `grumpylab-agents-read`, for the agent hosts. Another one **MUST** have the operator's approval.
- **The write token** is typed at a hidden prompt on each push. `BWS_ACCESS_TOKEN` is the read token, and a push **MUST NOT** use it. Where the stored read token belongs to an account that can write, the installation **MUST** record that risk, its conditions and the ticket that ends it in its private records.
- Rotation, revocation and offline recovery of the tokens **MUST** be defined and tried. The steps are in the runbook [Get back into the secrets manager](../runbooks/get-back-into-the-secrets-manager.md); an installation records when it tried each part, and the result.
- Keys **MUST NOT** be duplicated, each machine account **MUST** be restricted to the projects it needs, and secret keys that could alter shell or program behavior (for example `PATH` or `LD_PRELOAD`) **MUST NOT** be created.

While the stored token can write, a leak of `.env` exposes the whole project, survives rotation of individual secrets until the token is revoked, and allows secrets to be changed. So `.env` **MUST** be kept at mode `0600`, the token **MUST** have an expiry, and it **MUST** be revoked immediately if `.env` may have been exposed.

### Secret references

`metadata/config/shared/secrets-manager-catalog.yaml` lists exact, case-sensitive Secrets Manager keys corresponding to consumer environment variables. The push and retrieval helpers use this catalog.

Secret values and machine access tokens **MUST** be kept out of metadata and Git. How a key is looked up is in the [technical specification](./technical-specification.md#two-projects).

### Per-node variable names

Environment variable and Secrets Manager key names that repeat per node or per host **MUST** put the type first (the service or identity, then the kind of value) and the unique part (node or host name) last, for example `TERRAFORM_TOKEN_SECRET_NODE02` or `AGENT_RO_TOKEN_ID_NODE01`, so that related names sort together. Lists of such names (the catalog, `.env.example`, the `Makefile`) **SHOULD** be ordered by type, then node.

<a id="the-dns-update-key"></a>
### The DNS update key

The TSIG key that signs changes to the internal zones. It is quick to make again and one server uses it, so it isn't in Secrets Manager.

- **The DNS primary makes it and has the only copy,** in named's key file, readable by root and `named`. The converge makes it when there is none, so a rebuilt primary has a new one, and otherwise leaves it alone. Secondaries never get this key.
- **octoDNS reads it from the primary** over Ansible's login at the start of each run, and holds it in that run's environment only. It **MUST NOT** be put in `.env`, Secrets Manager, a file elsewhere, a process argument or any output. So a run that needs it, a plan too, also needs Ansible's login.
- **`make dns-key-rotate` replaces it** (Tier 3, the operator's; it asks for a word).
- Its name and algorithm are no secrets: `update_key` in `dns-server.yaml`, and the same in octoDNS's `config.yaml`; `make config-validate` compares them.
- An installation whose `update_key` still names environment variables (`secret_env`) keeps working from those until it has changed. That form goes once none uses it.

### The DNS transfer key

An optional TSIG key that signs zone transfers and NOTIFY between the DNS primary and its own secondaries (`transfer_key` in `dns-server.yaml`). Without it, transfers are limited by address only.

- **The primary makes it,** at a converge that finds none, and each secondary's converge copies it from there over Ansible's login. Only these servers have it, readable by root and `named`. It isn't in Secrets Manager, and **MUST NOT** be put in `.env`, a repository, a process argument or any output.
- It can read whole zones and change none. It **MUST** be another key than the update key.
- `dns-server.yaml` holds its name and algorithm, which are no secrets, and **MUST NOT** hold its value.
- A rebuilt primary makes a new one, so every secondary **MUST** be converged after it.
- Outside secondaries don't get it: they stay limited by address.

### SSH key handling

- Private keys **MUST NOT** be stored in user home directories.
- Private keys for repo-driven automation **MUST** be materialized only under `secrets/runtime/` (or a non-home explicit override path).
- Runtime key files are gitignored and **MUST** remain untracked.
- All Ansible CLI invocations **SHOULD** explicitly pass `--private-key "$ANSIBLE_PRIVATE_KEY_FILE"`.
- Template creation **MUST** explicitly pass `--sshkey "$TEMPLATE_SSHKEY"`.
- Template workflows **MAY** write public keys on managed Proxmox hosts, for future access bootstrapping.

### Classes of secret

Names only; the exact key names are in the configuration's catalog (`metadata/config/shared/secrets-manager-catalog.yaml`). Unless a row says otherwise, a secret's source is Bitwarden Secrets Manager; it is also in the root `.env` on the operator's workstation, from which a Make recipe in the toolbox takes only what its target declares (the toolbox container stores none of it; for make outside the toolbox see [not covered](./technical-specification.md#runtime-retrieval)); and only the operator may read it. Agents get values only injected at runtime, and may not read `.env` or key files ([rule](#agent-access-requirements)).

| Class | Names | Differences and extra copies | How it is replaced |
|---|---|---|---|
| Bitwarden machine token | `BWS_ACCESS_TOKEN` | Not in Bitwarden | Revoke at once if `.env` may be exposed |
| Cloudflare DNS credentials | `CLOUDFLARE_TOKEN` (a scoped API token, no account email) | — | — |
| Certificates' DNS token | `CERT_GET_PUT_DNS_TOKEN` (a scoped API token, only for the zones of the certificates) | Also in the credentials file in the certificate job's `secrets/` on the get host, for root only, written by its converge ([rules](./technical-specification.md#certificates)) | Store the new one, then `make certificates-get` |
| Internal DNS update key | Not in Secrets Manager | Only on the primary DNS server, readable by root and `named` ([rules](#the-dns-update-key)) | [Rotate the RFC2136 key](../runbooks/converge-dns-server.md#6-rotate-the-rfc2136-key) |
| Internal DNS transfer key, if used | Not in Secrets Manager | Only on the primary DNS server and its own secondaries, readable by root and `named` ([rules](#the-dns-transfer-key)) | [Sign the zone transfers](../runbooks/converge-dns-server.md#7-sign-the-zone-transfers) |
| DNSSEC signing keys, if zones are signed | Not in Secrets Manager | On the primary DNS server, readable by root and `named`, and one copy on the first secondary, readable by root ([rules](./technical-specification.md#dnssec-signing-keys)) | They don't expire. A new one needs every DS record and trust anchor replaced |
| OPNsense API credentials | `OPNSENSE_API_KEY`, `OPNSENSE_API_SECRET` | — | — |
| Ansible key | `ANSIBLE_PRIVATE_KEY_B64` | Also a key file under `secrets/runtime/`; the public half is on every VM that Terraform builds | [Exchanged](#exchange-ansible-key) on every host ([steps](../runbooks/manage-secrets.md#replace-the-ansible-key)) |
| Agent SSH keys | `AGENT_RO_SSH_PRIVATE_KEY_B64`, `AGENT_RW_SSH_PRIVATE_KEY_B64` | Also key files under `secrets/runtime/` | Before the date recorded with each key |
| Agent Proxmox tokens | `AGENT_RO_TOKEN_SECRET_*`, `SANDBOX_TOKEN_SECRET` | New ones are in the configuration's `secrets/runtime/proxmox-tokens/` until stored | [Token rotation](../runbooks/agent-sandbox.md#token-rotation) |
| Other Proxmox tokens | `TEMPLATE_BUILDER_TOKEN_SECRET_*`, `SANDBOX_OPERATOR_TOKEN_SECRET_*`, `HOST_KEY_READER_TOKEN_SECRET_*`, `TERRAFORM_TOKEN_SECRET_*` | As above | [Token rotation](../runbooks/agent-sandbox.md#token-rotation) |
| Directory passwords | `LDAP_ADMIN_PASSWORD`, `LDAP_READER_PASSWORD`, `LDAP_BIND_PASSWORD` | The reader's password also on the directory servers, for replication; the bind account's also on each directory client and each Proxmox node with directory logins, readable by root there | — |
| People's password hashes | — | In the directory and its backups only, not in Bitwarden or `.env` | Each person's password |
| Host passwords | — | `root` on physical devices and the firewalls; VMs have none. Kept by the operator outside the repository, and never in Secrets Manager, Vault, `.env` or Git | — |
| Container secrets | Per service | Files in the service's `secrets/` on the Podman host ([pod layout](./technical-specification.md#the-pod-layout)), which root owns and only the service can read. A service with its own account: the group is the service's own, mode `0640`, and nobody else reads it. A container that runs as root, or a file that Podman itself reads: `0600`. The [role](../../orchestration/ansible/roles/podman_bitwarden_secrets/README.md) writes them, each only on the host that has the service | Change it in Bitwarden, then deploy, and start the service again |
| TLS private keys | — | Not in Bitwarden or a repository: made where `cert_get_put` runs, with copies there and on the server. That is the get host, in the certificate job's `secrets/store/`, or the operator's toolbox at bootstrap and as the failsafe, whose store is in the configuration's key folder and outlives a recreate | [Certificates](./technical-specification.md#certificates) |
| ACME account key | — | Not in Bitwarden or a repository: in the store where `cert_get_put` runs, as the TLS keys are. A recreate of the toolbox keeps the toolbox's. Without one, the next request registers a new account | [Bootstrap from the toolbox](./technical-specification.md#bootstrap-from-the-toolbox) |
| Terraform state, variables and saved plans | — | Not in Bitwarden. Local files that can contain secret inputs | — |
| Storage appliance service credentials | — | Protected input: operator-local environment or Ansible variables | — |
| Argo CD and Rundeck tokens | `ARGOCD_AUTH_TOKEN`, `RD_TOKEN` | — | — |
| Kubernetes bootstrap material | Cluster-specific | Encrypted bootstrap secret or vault-backed store | — |
| Container registry credentials | Registry-specific | Secrets Manager or a runtime secret backend | — |
| Agent VM credentials | One Bitwarden token, GitHub App key, agent login and notes key per VM | Kept out of the shared Bitwarden projects, per VM | Cutting off one VM revokes only its own |

Which secrets an agent VM may hold, and which it never may, is an operator decision in the installation's records.

### What never enters the repository

- secret values, in any file ([handling](#handling))
- the Bitwarden machine token ([rule](#secrets-manager-integration))
- `.env`, key files under `secrets/runtime/`, Terraform state, `terraform.tfvars` and saved plans
- the certificate stores, with their TLS private keys and ACME account keys ([certificates](./technical-specification.md#bootstrap-from-the-toolbox))

Public keys, SSH host keys, CA certificates, token IDs and key names are not secrets and may be in Git.

---

## 4. When something fails

The access each failure leaves. An installation records its own state, and what it lacks, in its private records.

| Failure | What still works | What does not |
|---|---|---|
| **LDAP is down** | Local accounts: Ansible's login (Ansible only), `agent-ro`, `agent-rw`. Hosts look in their local files first. | Personal LDAP logins. |
| **A VM's SSH or network is down** | From its node: the guest agent, then its disk on another VM ([runbook](../runbooks/vm-without-ssh.md)), then a rebuild | Everything over SSH. |
| **A node can't be reached either** | `root` at its own console, with its password | Its VMs. |
| **Every jump host is down** | Ansible from the toolbox on the operator's workstation, with Ansible's login | All agent SSH: there is no path around the jump hosts. |
| **`agent-rw`'s sudo has ended** | Its login. The operator [grants it again](../runbooks/grant-agent-sudo.md), on VMs through Ansible. | Root work by agents until then. |
| **Secrets Manager is unavailable** | The workstation works from `.env`. | Fetching, storing and rotating secrets. Container deployments stop, unless each value is set in the environment. |
| **The operator's workstation is lost** | The secrets in Bitwarden. A new workstation starts from the [bootstrap path](./bootstrap-order-specification.md#path-1-build-from-scratch). | Production changes that run only from that workstation, and whatever has no copy elsewhere. |
| **`.env` may be exposed** | — | Revoke the Bitwarden token at once, then replace every value in it. |

---

## 5. Publishing

The core and the example configuration are public; an installation's configuration is not ([data specification](./data-specification.md#publication)). Before a repository is made public, and for everything it publishes later:

- **The scan.** `make publication-check` finds the installation's names, addresses, MAC addresses, accounts, keys, password hashes and dated quotes in every file that would be published, from values it reads out of the private configuration. A finding **MUST** be removed, or accepted by the operator in a pull request. `gitleaks` scans for secrets in CI and before each commit.
- **The review.** A person reads what the scan can't judge: habits, weaknesses, undated quotes, and whether each file's side is right. The commit data, tickets and pull requests of a repository are read before it is published.
- **Open weaknesses MUST NOT be published.** They stay in the installation's private records until they are closed.

### Guard rules for two repositories

The agent guard reads the commands in the repository it runs in, but work spans the core and a configuration:

- the guard **MUST** treat a command as reaching a live system when it does so through either repository: a Make target of the core run with a configuration, or a script of the configuration;
- protected paths (runtime keys, `.env`, Terraform state and plans) **MUST** be refused in the configuration's tree as in the core's;
- the guard's rules and settings are the operator's to change in both repositories, and an agent **MUST NOT** change them.