# Ansible Specification

**Kind:** specification  
**Audience:** Agents, and people who change how a host is configured  
**Last updated:** 2026-12-31  
**Status:** Draft; the maintainer decides on it and on the plan  
**Scope:** How Ansible's roles, playbooks and settings are built, named and checked, and when a new one is allowed  
**Normative:** Yes: the RFC 2119 and RFC 8174 keywords, in capitals, state what is required

## Purpose

There is one way to configure a host. A new service adds a role and a line of data, and no playbook, no `make` target and no loader of its own.

**New work follows these rules from the start.** What was there before follows step by step, by the [plan](https://github.com/grumpyLab/grumpyLab-core/issues/646). A rule that waits for a step says so, and nothing new may be built in the old way meanwhile.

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
| `playbooks/` | Normal runs: the main playbook and the base. Until the plan's step 3 also one playbook for each service |
| `playbooks/operations/` | One-time and occasional work: a rotation, a move, a first login, an image build (step 2) |
| `playbooks/tests/` | Rehearsals on sandbox guests (step 2) |
| `layers.yml` | Which group gets which roles, in which layer and order; and the exceptions |

- A file **MUST NOT** lie elsewhere. A task file that several playbooks share is a sign that a role is missing.
- `layers.yml` **MUST** stay readable: at most one screen for each layer. It **MUST NOT** list the playbooks of the other two folders; the folder says what they are, and each gives its reason in its first comment.

## Settings

- **One loader.** A playbook or a role **MUST NOT** load a settings file itself, with `vars_files`, `include_vars` or a lookup. The vars plugin `grumpylab_settings` gives every play the settings in the [order of the data specification](./data-specification.md#inheritance-and-override-order): shared, scope, group, host, and the later one wins (step 1).
- **Where Ansible's usual folders are:** `metadata/config/<scope>/groups/` is what Ansible calls `group_vars`, and `metadata/config/<scope>/hosts/` is `host_vars`. They are in the configuration, which has a repository of its own, so Ansible doesn't find them by itself.
- **The description of a machine** (`hosts/`) is no setting. A playbook that needs one loads it by its path, through `lookup('grumpylab_path', 'hosts/...')`. A fixed path **MUST NOT** be used, because the configuration may be in another checkout.
- **A difference between hosts MUST be a setting** or a condition, never a copied list of roles or a branch on a host's name.
- **A role gets everything from its variables.** It **MUST NOT** read the configuration or look up a path. The one exception is `cloud_init_base`, whose default reads Ansible's login.
- **A secret MUST NOT be in a settings file.** A role gets it from the environment through the play, with `no_log`.

## A run

- **One main playbook** takes each host's roles from `layers.yml`, by the host's groups and in the layers' order. A run names its host with `LIMIT`, and one service with `SERVICE` if it isn't for all (step 3).
- **What can refuse a host comes first,** before the first task that changes it: a missing setting, an unknown name, a state that nobody expected.
- **A preview MUST work** (`--check`), also on a new host, and say what it couldn't preview. A second run **MUST** report no changes.
- **It says before it acts** what the host gets and what is left out.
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
4. Until step 3, each service's playbook imports the next lower layer, uses only roles of its own layer, and is in one of the two lists under `site` in `layers.yml`. `site.yml` runs them for one host, and refuses any other limit.

<a id="ssh-host-keys-in-ansible-runs"></a>
### SSH host keys

- A run **MUST** accept only hosts whose key is pinned, from the configuration's file, and **MUST NOT** turn that check off, also not with `ANSIBLE_HOST_KEY_CHECKING=False`. `ansible.cfg` refuses the others and never asks. The Makefile's `PINNED_PLAYBOOK` and `PINNED_ANSIBLE` name the file; a playbook or script with a connection of its own names it itself.
- Each key is confirmed out of band before it is pinned ([how](./access-specification.md#agent-access-requirements)). ssh's own words say which case it is:

  | ssh says | It means | Next |
  |---|---|---|
  | "No … host key is known for …" | The host isn't pinned, or the pinned file is missing; `make` names the file then | A VM: `make pve-host-key HOST_KEY_ARGS='<fqdn> --write'`. A node or an appliance: compare the fingerprint at its console, then add the line in a pull request |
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
- A change of a setting takes effect in the same run, through a handler. A restart that others notice **MUST** be named in the README.

## When something new is allowed

| New | Allowed when | Not when |
|---|---|---|
| Role | A program or duty that no role has | A variable of an existing role does it |
| Playbook | One-time work or a rehearsal that isn't a normal run | A service is converged or checked: that is a role and a line in `layers.yml` |
| Setting | Two hosts or two installations need different values | Only one value was ever wanted: then it is the role's own |
| Group | It says what a host is, and a role goes by it | It has one host's exception: that is the host's own setting |
| `make` target | By the orchestration specification | It would only start one playbook with one service |
| Test | By the validation gates | It looks for a wording in a source file |

An exception **MUST** stand in `layers.yml` with its reason and what ends it.

## Names

- A role is named for the program or the duty, in words with `_`: `openldap_server`, `mail_relay`.
- A variable of a role **MUST** begin with the role's name, also in the settings files. A variable that only a play uses begins with the playbook's name.
- A group says what its hosts are, in the plural where there can be several: `podman_hosts`, `ldap_clients`.
- A service has one name everywhere: in `SERVICE`, in the settings and in the documents.
- An old name is refused with the new one in the message. Both **MUST NOT** work side by side.

## What is checked

| Rule | Check |
|---|---|
| Each role in one layer, no higher layer, limits bind every play, exceptions have a reason and are used | `tests/test_ansible_layers.py` |
| One host at a time through every layer (until step 3) | `tests/test_ansible_site.py` |
| No fixed path; every file through the lookup | `tests/test_ansible_config_lookup.py` |
| One place for each setting, the order in which they win | `tests/test_settings_order.py`, `make config-check` |
| Pinned keys, a connection of one's own | `tests/test_makefile_host_keys.py` |
| Syntax and style of every playbook and role | `make ansible-syntax`, `make ansible-lint` |
| No settings file loaded by a playbook or role | To come with step 1, in `test_ansible_config_lookup.py` |
| Playbooks only in the three folders, and in the first only the named ones | To come with step 2, in `test_ansible_layers.py` |
| Every role of a layer has `tasks/check.yml`; a variable begins with its role's name | To come with step 4, in `test_ansible_layers.py` |

**What only a review sees:** that a new role, playbook, setting or group was needed; that a role is one duty; that what can refuse comes first; that a README sets no rule; that a second run changes nothing. The review asks first: *could a line of data have done this?*

## When to change this document

In a pull request of its own, before the first use of the new way, and merged by the maintainer. A change that needs an exception here first asks whether the rule is wrong. Whoever adds a rule names its check, or puts it into the list for the review.
