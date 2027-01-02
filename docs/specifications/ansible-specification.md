# Ansible Specification

**Kind:** specification  
**Audience:** Agents, and people who change how a host is configured  
**Last updated:** 2027-01-01  
**Status:** Accepted by the maintainer on 2026-12-31, with the plan  
**Scope:** How Ansible's roles, playbooks and settings are built, named and checked, and when a new one is allowed  
**Normative:** Yes: the RFC 2119 and RFC 8174 keywords, in capitals, state what is required

## Purpose

The aim is one way to configure a host: a new service adds a role and a line of data, and no playbook, no `make` target and no loader of its own.

**Some rules begin with a step** of the [plan](https://github.com/grumpyLab/grumpyLab-core/issues/646) and name it. Such a rule binds new work from the merge of its step on. Until then the way of today is the permitted one:

| Step | Until then |
|---|---|
| 1, one loader | It is there. Still read with a lookup, until [grumpyLab-core#36](https://github.com/grumpyLab/grumpyLab-core/issues/36) is done: the list of Ansible's login keys and `sshd.yaml`, both in the base |
| 2, three folders | Every playbook is in `playbooks/`, and `layers.yml` lists each one but the validations (`validate-`), also those outside the layers with their reason |
| 3, the main playbook | Today's platforms and services keep their playbook and their `make` target until they move. **A new one gets neither:** if it comes before the main playbook exists, it is the first one on it |
| 4, each role's check | A service is checked by a playbook of its own, `validate-<service>.yml` |

**A rule without a step holds now,** for everything. Only three bind just new work and whatever a change touches, until steps 3 and 4 bring the rest in line, service by service: the [parts of a role](#a-role), the way back when a program refuses its new settings, and an exception's end in `layers.yml`.

## Borders

| Question | Where |
|---|---|
| How a role, a playbook or a setting for Ansible is written, also for an image build or an appliance | Here |
| What makes a machine, an image or a DNS record exist, and what it is | IaC: Terraform, OctoDNS, the image definitions |
| In which order hosts are built and changed, what runs by the clock, and the `make` targets | Orchestration |
| What the base holds, who may log in, where a container's files lie | The [technical](./technical-specification.md#base-configuration) and [access](./access-specification.md) specifications; here is only how a role brings it |
| Which order settings inherit in | The [data specification](./data-specification.md#inheritance-and-override-order) |
| Which checks every change passes, and how much test code there may be | The [validation gates](./technical-specification.md#validation-gates) |

## Layout

| Place under `orchestration/ansible/` | What belongs there |
|---|---|
| `roles/<name>/` | Everything about one program or one duty of a host |
| `playbooks/` | Normal runs: the base, and the playbooks that today's platforms and services have until they move to the main playbook (step 3) |
| `playbooks/operations/` | One-time and occasional work: a rotation, a move, a first login, an image build (step 2) |
| `playbooks/tests/` | Rehearsals on sandbox guests (step 2) |
| `playbooks/tasks/`, `vars/`, `templates/`, `files/`, `filter_plugins/` | What playbooks share. A task file that several share is a sign that a role is missing |
| `layers.yml` | Which layer each role and playbook belongs to; from step 3 on, which group gets which roles, in which order; and the exceptions |
| `plugins/`, `inventories/`, `ansible.cfg`, `requirements.yml` | Ansible's own settings, plugins, the inventory's reader and the pinned collections |

- A role or a playbook **MUST NOT** lie elsewhere.
- `layers.yml` **MUST** stay readable: at most one screen for each layer. From step 2 on it **MUST NOT** list the playbooks of `operations/` and `tests/`; the folder says what they are, and each gives its reason in its first comment.

## Settings

- **One loader (step 1).** A playbook or a role **MUST NOT** load a settings file itself, with `vars_files`, `include_vars` or a lookup. The vars plugin `grumpylab_settings` gives every play the settings in the [order of the data specification](./data-specification.md#inheritance-and-override-order): shared, scope, group, host, and the later one wins. A run that may contact a host **MUST** stop when this plugin or its order is turned off, also by an exported variable, which wins over `ansible.cfg`: Ansible itself would only leave the settings out.
- **Where Ansible's usual folders are:** `metadata/config/<scope>/groups/` is what Ansible calls `group_vars`, and `metadata/config/<scope>/hosts/` is `host_vars`. They are in the configuration, which has a repository of its own, so Ansible doesn't find them by itself.
- **Every path goes through the lookup,** `lookup('grumpylab_path', '...')`. A fixed path **MUST NOT** be used, because the configuration may be in another checkout. A file with a secret lies in the configuration's key folder, `folder='keys'`.
- **The description of a machine** (`hosts/`) is no setting. A playbook that needs one loads it, also after step 1.
- **A difference between hosts MUST be a setting** or a condition, never a copied list of roles or a branch on a host's name.
- **A role gets everything from its variables.** It **MUST NOT** look up a path in the configuration itself; it is given the path. The one exception is `cloud_init_base`, whose default reads Ansible's login. From step 1 on a role **MUST NOT** read a settings file by a given path either, as `agent_accounts` does today.
- **A secret MUST NOT be in a settings file,** and a task that handles one has `no_log`. It comes from the environment, from a file that the call names, or from a hidden prompt, or it is made on the hosts themselves, as the DNS keys are. A new role gets it from the play; `podman_bitwarden_secrets` and `proxmox_access` read the environment themselves.

## A run

- **One main playbook (step 3)** takes each host's roles from `layers.yml`, by the host's groups and in the layers' order. A run names its host with `LIMIT`, and one service with `SERVICE` if it isn't for all.
- **What can refuse a host comes first,** before the first task that changes it: a missing setting, an unknown name, a state that nobody expected.
- **A preview MUST work** (`--check`), also on a new host, and say what it couldn't preview. A second converge **MUST** report no changes; a job that does its work each time reports it each time.
- **It says before it acts** what the host gets and what is left out: `site.yml` today, every converge from step 3 on.
- A limit **MUST** hold for every play of a run, imported ones too.

<a id="converge-layers"></a>
### Layers

They are not the platform layers L0-L9 of the [architecture specification](./architecture-specification.md#layered-operating-model), which say what the lab depends on.

| Layer | Question it answers |
|---|---|
| **Base** | Is it a managed Linux host? |
| **Platform** | What kind of host is it? |
| **Service** | What does it do? |

1. A role **MUST** belong to exactly one layer. Image builds, one-time work and appliances are outside.
2. A role **MUST NOT** depend on a higher layer.
3. A run of a layer **MUST** bring the lower layers that the host has, before its own roles.
4. Until step 3, today's platform and service playbooks stay as they are built: each uses only roles of its own layer and imports the next lower layer that its hosts have. One for hosts of several platforms imports the base.
5. Until step 3, `site.yml` runs everything that needs no input of its own, in order, on one host, and refuses any other limit. It imports only playbooks that take their hosts from an inventory group and need no input. Each platform or service playbook **MUST** be in one of the two lists under `site` in `layers.yml`: the ones that run, or the ones left out, each with its reason.

<a id="ssh-host-keys-in-ansible-runs"></a>
### SSH host keys

- A run that logs in to a real host **MUST** accept only a pinned key, from the configuration's file, and **MUST NOT** turn that check off, also not with `ANSIBLE_HOST_KEY_CHECKING=False`. `ansible.cfg` refuses the others and never asks. The Makefile's `PINNED_PLAYBOOK` and `PINNED_ANSIBLE` name the file; a playbook or script with a connection of its own names it itself.
- Each key is confirmed out of band before it is pinned ([how](./access-specification.md#agent-access-requirements)). ssh's own words say which case it is:

  | ssh says | It means | Next |
  |---|---|---|
  | "No … host key is known for …" | The host isn't pinned, or the pinned file is missing; `make` names the file then | A VM: `make pve-host-key HOST_KEY_ARGS='<fqdn> --write'`, then `make pins-pr` and its merge. A node or an appliance: compare the fingerprint at its console, then add the line in a pull request |
  | "REMOTE HOST IDENTIFICATION HAS CHANGED" | It was rebuilt, or something else answers | A rebuilt VM: `make host-key-repin REPIN_HOST=<fqdn>`. A node: its console. If nobody rebuilt it, stop and find out why |

  ssh's advice `ssh-keygen -R` **MUST NOT** be followed before the new key is confirmed: it removes the pin that has just warned.
- A run **MUST NOT** share an SSH connection with another run, because a key is checked only when a connection is opened: it uses [`vars/own-connections.yml`](../../orchestration/ansible/playbooks/vars/own-connections.yml), or `-o ControlPath=none`.

## A role

| Part | What it has to be |
|---|---|
| `defaults/main.yml` | Every variable that the role reads, with a safe value and a comment. What has no safe value is empty, and the role refuses it |
| `tasks/main.yml` | Brings the host to its state, and nothing else |
| `tasks/check.yml` | Only reads, and says what is wrong on the host. A converge ends with it, a validation runs it alone, a rehearsal uses it too (step 4) |
| `README.md` | What it is for and what it leaves out. No rule and no list that stands elsewhere |

- One role is one program or one duty. A second program that is useful without the first gets its own.
- A role **MUST** put back what was there when the program refuses its new settings, and **MUST** say so.
- A change of a setting takes effect in the same run, through a handler, or in another way that also works after a run that broke off. Such a run loses what it had noted for its handlers, so in every run a task **MUST** look at the host and notify each handler that is still due: [`unread_files`](../../orchestration/ansible/plugins/modules/unread_files.py) compares the files with the service's last start. A restart that others notice **MUST** be named in the README.

## When something new is allowed

| New | Allowed when | Not when |
|---|---|---|
| Role | A program or duty that no role has | A variable of an existing role does it |
| Playbook | One-time work or a rehearsal that isn't a normal run; until step 4 also the check of a new service | A new platform or service, also before step 3: that is a role and a line in `layers.yml`, run by the main playbook |
| Setting | Two hosts or two installations need different values | Only one value was ever wanted: then it is the role's own |
| Group | It says what a host is, and a role goes by it | It has one host's exception: that is the host's own setting |
| `make` target | By the orchestration specification | A new service's converge, also before step 3: that is the main playbook's target. A check of a service: that is a line for `make validate` |
| Test | By the validation gates | It looks for a wording in a source file |

An exception **MUST** stand in `layers.yml` with its reason and what ends it.

## Names

- A role is named for the program or the duty, in words with `_`: `openldap_server`, `mail_relay`.
- A new variable of a role **MUST** begin with the role's name, also in the settings files; from step 4 on every one. A variable that only a play uses begins with the playbook's name.
- A group says what its hosts are, in the plural where there can be several: `podman_hosts`, `ldap_clients`.
- A service has one name everywhere: in `SERVICE`, in the settings and in the documents.
- An old name is refused with the new one in the message. Both **MUST NOT** work side by side.

## What is checked

| Rule | Check |
|---|---|
| Each role in one layer, no higher layer, limits bind every play, exceptions have a reason and are used | `tests/test_ansible_layers.py` |
| `site.yml`: one host, the layers' order, every playbook in one of the two lists, says first what it does | `tests/test_ansible_site.py` |
| No fixed path; every file through the lookup | `tests/test_ansible_config_lookup.py` |
| One place for each setting | `make config-check` |
| The order in which settings win | `tests/test_settings_order.py` asks Ansible, with the real `ansible.cfg` |
| Pinned keys, a connection of one's own | `tests/test_makefile_host_keys.py` |
| A handler that a broken-off run had noted runs in the next one | `tests/test_unread_files.py`; it names the roles that ask the running service instead |
| Syntax and style of every playbook and role | `make ansible-syntax`, `make ansible-lint` |
| No run without the loader | `tests/test_settings_order.py`: the inventory plugin and the lookup `grumpylab_path` stop it |
| No settings file loaded by a playbook or role | `tests/test_ansible_config_lookup.py`, for the files that the layout list marks; it names the lookups that are left |
| Playbooks only in the three folders, and in the first only the named ones | To come with step 2, in `test_ansible_layers.py` |
| Every role of a layer has `tasks/check.yml`; a variable begins with its role's name | To come with step 4, in `test_ansible_layers.py` |

**What only a review sees (unchecked).** It asks first: *could a line of data have done this?*
- A new role, playbook, setting or group was needed, and a role is one duty.
- A difference between hosts is a setting or a condition. The tests find only a base role outside the base.
- A role looks up no path itself, and no secret is shown.
- What can refuse a host comes first; a preview works; a second converge changes nothing.
- A role puts back what was there when its program refuses. A restart that others notice is in the README, and a README sets no rule.
- An old name is refused with the new one. The tests see it for the names of `make` only.

## When to change this document

In a pull request of its own, before the first use of the new way, and merged by the maintainer. A change that needs an exception here first asks whether the rule is wrong. Every **MUST** about Ansible in the specifications, also in the others, **MUST** name the check that enforces it, or say that it is unchecked. Here that is the section above.
