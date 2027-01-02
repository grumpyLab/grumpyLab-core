# Orchestration

**Kind:** specification  
**Audience:** Agents, and people who start or schedule changes  
**Last updated:** 2027-01-02  
**Status:** Proposed  
**Scope:** When, where and in which order changes run over several systems: the order, runs over several hosts, reboots, patch rounds, the scheduler, and make targets as the operator's entry  
**Normative:** Yes: the RFC 2119 and RFC 8174 keywords, in capitals, state what is required

Orchestration says which change runs when, where, and in which order. It changes no host by itself. A rule that waits for a ticket says so and binds from then on; until then today's way holds, which it names. Names here are those of the invented [example lab](../example-lab.yaml).

## Purpose and borders

| Concern | Question | Where |
|---|---|---|
| Provisioning | What exists? | [Infrastructure as code](./infrastructure-as-code-specification.md) |
| Configuration management | How does one host look? Which roles, in which layers? | [Ansible](./ansible-specification.md) |
| **Orchestration** | What runs when, where, and in which order, over several hosts or over time? | Here |

- A playbook that orchestrates **MUST** only call what the other two define: import a converge playbook, start a target, reboot, wait, check. A task that configures a host belongs in a role.
- A step that one host needs in its own converge is configuration management, also when it has an order.

## Layout

| Means | For | Where |
|---|---|---|
| `make`, in the toolbox | A person or an agent starts it | The core's `Makefile` |
| The scheduler ([L9](./architecture-specification.md#layered-operating-model)) | Time starts it | The automation hosts; its jobs in `orchestration/rundeck/`. There is none yet |
| Argo CD | A merge starts it, for Kubernetes | `orchestration/argocd/`. Not in use yet ([core#58](https://github.com/grumpyLab/grumpyLab-core/issues/58)) |

`make` and the scheduler **MUST** run the same playbooks. A job **MUST NOT** hold steps that no playbook has.

## The order

- What the lab depends on, layer by layer, and the steps of a build and of a recovery are in the [bootstrap order](./bootstrap-order-specification.md), and nowhere else.
- **A build ends in this order:** the VM exists, the base, its platform, its service, its check. `make site-converge` runs the base, platforms and services of one host; it makes no VM, and names the services that it leaves out because they need an input.
- <a id="foundation-converge"></a>**The foundational services** go in the order that the configuration's `foundation.yaml` lists (`dns`, `dhcp`, `identity`), each by its own target and with that one's tier: `make foundation-converge`. The run **MUST** stop at the first service that fails, and refuse an unknown name before anything runs.

## A run over several hosts

1. **A preview first** (`ANSIBLE_CHECK=1`), on the same hosts, for every run on real hosts that can show one.
2. **A new change goes to one host first,** the one whose failure costs least, and its check passes before the next.
3. **Two that serve together,** such as two DNS servers, **MUST NOT** change in the same step. The second follows only when the first serves again. One exception, until core#106: `make dns-server-converge` without a limit takes all DNS servers in one run, which the [runbook](../runbooks/converge-dns-server.md) needs when their keys change. `make foundation-converge` takes all DNS servers, and then all DHCP servers, in one run too, so where a pair serves already, each service goes by its own target with `LIMIT`.
4. **A run MUST stop at the first host that fails.** `make base-converge` goes one host at a time and does that. Not every target does yet: `make vm-converge` takes all its hosts at once, so on real hosts it goes with a limit to one.
5. A run **MUST** be repeatable: started again after a stop, it changes nothing on a host that is done.

A limit names hosts or groups of the inventory. An orchestrating playbook **MUST** take its hosts from one inventory group or a limit, never from a list of its own.

## Reboots and patch rounds

- **Rings.** Maintenance goes in rings and **MUST** refuse both members of a pair in one run: first a test copy with its checks, then one member of each pair, then, after a pause, the other. The playbooks for reboots and packages do this without the test copy ([core#106](https://github.com/grumpyLab/grumpyLab-core/issues/106)), so a person begins with the host whose loss costs least, and looks at it before the next.
- **Hosts that serve together** are in the configuration's `maintenance.yaml` (`maintenance.pairs`, each entry two or more names). Servers with the same role for DNS or the directory **MUST** be in one entry; `make config-check` refuses the file otherwise. Without the file, no maintenance run starts.
- **The pause:** after a restart or an update that changed something, and passed the check, a host **MUST** keep the date (`/var/lib/grumpylab/maintenance/done`), and a run on a host that serves with it is refused for `maintenance.pause_days`, 3 when it isn't said. It is asked on the partner itself, so a partner that can't be reached stops the run too.
- **A run that was broken off,** or stopped at its check, leaves the list of the services that ran before (`begun`, beside it). Until a later run on that host has passed with that list, its partners are refused.
- **Two runs at the same moment,** one for each partner: at most one **MUST** go on. So a run writes its own `begun` first, and then looks at its partners again. One that is refused there has changed nothing, and takes its note back.
- **A reboot MUST have one home,** tasks that restart a host only when it asks for it, one at a time, and go on only after its check passed: `tasks/maintenance-end.yml`; `orchestrate-reboots.yml` only restarts, `orchestrate-package-maintenance.yml` updates the packages first. Both need a limit, and refuse, before they change anything there: a host where a service has failed already; one whose partner doesn't answer or isn't well, also when the partner isn't in the run; a Proxmox node, whose VMs go down with it; and the host that the run comes from. The check, also without a restart: every service that starts with the host and ran before runs again, and none has failed. Whether the service answers its clients is the service's own check, `make validate`, and a person's until the playbook calls it. Its job comes with [core#51](https://github.com/grumpyLab/grumpyLab-core/issues/51). A role **MUST NOT** reboot a host that is in use.
- **Proxmox nodes** get exactly the versions that passed the [weekly patch test](./technical-specification.md#patch-test), one node at a time.
- **A stateless host** is built again from a newer template instead of being patched for long ([disposable hosts](./architecture-specification.md#disposable-hosts)).

<a id="ansible-on-the-automation-hosts"></a>
## The scheduler and the automation hosts

The hosts in the inventory group `automation_hosts` run playbooks with one command, `run-playbook`, by the role [`playbook_runner`](../../orchestration/ansible/roles/playbook_runner/README.md) (`make playbook-runner-converge`). Who may use its key is in the [access specification](./access-specification.md#ansibles-login-and-rundeck).

- **A job is a playbook, a schedule and a group of hosts,** and nothing more. Without `--apply` a run only shows what would change.
- **The toolbox's Ansible:** the container **MUST** have the same Ansible, collections and Python packages as the toolbox, from one list with exact versions, and nothing more: no Terraform, no client of the secrets manager. The certificates' collection is in it at the full commit in the configuration's `certificates-collection.yaml`; the image **MUST NOT** be built with a branch or a tag.
- **The right core:** a run **MUST** use the core at the configuration's `core.ref`, and refuse another commit and an edited checkout.
- **Read-only, and no secret:** the container sees the key and both checkouts read-only. Each secret that a job needs is a decision of its own. Host keys are pinned, and no option changes that.
- **One run at a time** on each automation host. A converge of that host stops while a run is going on, and no run starts until it has ended well.
- **The output is kept** on the host for 90 days, for root only, because a preview can show what a file holds. Without a terminal it **MUST NOT** be printed anywhere else.
- **Security updates:** each host **MUST** build the image again every week. After a failed build the old one stays in use, and the runs say so once it is 14 days old.
- **Its files** follow the paths of the [pod layout](./technical-specification.md#the-pod-layout), but nothing else of it. With a key in an old place and none in the new one, the converge **MUST NOT** make a new one: every host would refuse it.

## Make targets

`make` is the one entry for people and agents. A new target **MUST** be named for a task, not for a host, a service or an option.

**A new target is allowed only when at least one of these is true.** Otherwise the task is an argument of a target that is there:

1. It needs other secrets than every target that is there.
2. It has another [access tier](./access-specification.md#access-tiers), or asks a person for another confirmation.
3. It is another task, one that a person would look for by another name in `make help`.

What that means for a new service, also today: [when something new is allowed](./ansible-specification.md#when-something-new-is-allowed).

**Arguments have one name everywhere:** `ANSIBLE_CHECK=1` for a preview, `LIMIT` for hosts, and `SERVICE` for one service. A new target **MUST NOT** bring another name for one of these.

- A new target **MUST** be in `make help` with its arguments and its tier. An older one that isn't there is listed with the reason in `tests/test_toolbox_only.py`.
- A new target **MUST** call a playbook or a script, and hold no logic of its own beyond checking its arguments.
- It counts as one that changes something and needs the toolbox until it is listed otherwise in the `Makefile`.
- **When a new target makes an old one unnecessary,** the old one goes in the same change.

## What is checked

| Rule | By |
|---|---|
| The foundational services: order, first failure, unknown names | `tests/test_foundation_converge.py` |
| The automation hosts' command | `tests/test_playbook_runner.py` |
| Real nodes get only tested versions | `tests/test_proxmox_patch_apply.py` |
| A target reaches the lab only from the toolbox, and at the tested core | `tests/test_toolbox_only.py`, `tests/test_core_commit.py` |
| Every target is in `make help`, or listed with the reason | `tests/test_toolbox_only.py`. Review: its arguments and its tier |
| A new target is needed; its name and its arguments | Review: the pull request names which of the three points holds |
| No task that configures a host in an orchestrating playbook; no host list of its own | Review of the playbook |
| Reboots and packages: never both of a pair, and each pair is listed | `tests/test_maintenance_pairs.py`, `make config-check` |
| The other rings, one host first | Review of the run's plan, until core#106 is built |

## When to change this specification

A new way to start a change beside the three means, a new kind of run over several hosts, or an exception that comes a second time. An exception **MUST** stand beside the code with its reason and its ticket.
