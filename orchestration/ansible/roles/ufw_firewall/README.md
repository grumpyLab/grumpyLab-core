# `ufw_firewall` role

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2027-01-01

> See [`README.md`](../../../../README.md) for the documentation hub, [`../README.md`](../README.md) for the role collection overview, and [`../../README.md`](../../README.md) for Ansible guidance.

## Purpose

Manages UFW-based host firewall configuration first translated from an earlier SaltStack setup.

## Status

Active migration-oriented role for Linux hosts that still use UFW.

## What it does

- installs `ufw`
- manages `/etc/default/ufw`, and reloads a running firewall at once when its IPv6 chains don't fit `ufw_firewall_ipv6`, also after a run that broke off
- optionally manages `/etc/ufw/sysctl.conf`
- applies default policies
- applies application rules and explicit port rules
- enables or disables the firewall, and refuses to enable it when no rule lets SSH in (TCP 22). A rule for one network is enough for that check: then only that network gets in, so it must be the one that Ansible comes from
- lets containers with a network of their own through, if they are named, and refuses a host where one runs that isn't

In check mode on a host without UFW, the role ends after the package step and says what was not previewed.

## Main variables

- `ufw_firewall_enabled`
- `ufw_firewall_ipv6`
- `ufw_firewall_logging`
- `ufw_firewall_default_policies`
- `ufw_firewall_application_rules`
- `ufw_firewall_rules`
- `ufw_firewall_prune_comment`: opt-in. When set, IPv4 port rules that carry exactly this comment but are no longer in `ufw_firewall_rules` are deleted after the wanted rules are applied. Rules without that comment (application rules, rules added by hand or by other playbooks) are never touched. Empty by default: the role only adds rules.

- `ufw_firewall_container_networks`, `ufw_firewall_container_ports`: see below. Empty by default.

## Hosts with containers

A container with a network of its own needs its host to forward packets, and this firewall refuses that by default. The container then looks healthy, but reaches nothing, and nobody else reaches its published port.

- **Name each container network** in `ufw_firewall_container_networks`, with `name`, `interface`, and `subnet` as `podman network inspect` shows them. The role compares them with Podman's.
- **Name each published port** in `ufw_firewall_container_ports`: `name`, `network`, `port`, `container_port`, `from` (the networks that may use it, never everyone), and `proto` if it isn't `tcp`.
- **"Out" allows much:** the containers of a named network may ask everything that their host reaches, in all its networks and outside. The one exception is another container network, which they reach only through a published port whose `from` names them.
- **"In" is only the way through a published port.** A machine that sends packets straight to a container's address gets nothing, even if it is in `from`.
- **What isn't named stays closed.** The role stops before it changes anything if a container exists, running or stopped, whose network or published port isn't named. A port that is published for `127.0.0.1` only needs no entry.
- **The host never becomes a router** between its own networks: what has no container on either side isn't forwarded, pings included.
- **Two containers with the same port inside** need the same `from`, or different container networks, because the firewall's rule sees only that port. Otherwise the role refuses.
- **A playbook that says nothing of containers** leaves both variables without a value. The role then refuses a host that has such a container, or rules for one. `[]` says that there are none, and deletes earlier rules.
- Containers on the host's own network aren't forwarded; they need an ordinary rule in `ufw_firewall_rules`.

**What the role doesn't see or cover**
- A quadlet whose container doesn't exist at that moment, because its service is stopped: Podman doesn't list it. Name it in the settings all the same.
- Containers that an ordinary account runs without root, Docker, containerd, and a Podman that isn't `/usr/bin/podman`.
- Pods: the role refuses a host that has one.
- IPv6.

`tasks_from: own-rules` is for the playbook of one service: it adds that service's rules and deletes its old ones, and changes nothing else, not even whether the firewall is on.

## Turning a firewall on for the first time

`converge-podman-firewall.yml` does this for a container host, with these parts of the role:

- `tasks_from: way-back` writes and starts a timer on the host that turns the firewall off again after `ufw_firewall_way_back_minutes` (15). It starts at boot too, so it also works after a restart, and when nobody can log in any more.
- `tasks_from: listeners` refuses while a TCP service listens for other machines and no rule names it, and says its port and program. A port that nobody needs goes into `ufw_firewall_closed_ports`; the name service for a link (5355) is in there.
- `tasks_from: turn-on` starts the timer's time anew, stops if the timer doesn't run, notes the time, and only then turns the firewall on. So the firewall never comes on without its whole time to be checked, however long the run took before. The role itself leaves the firewall as it is with `ufw_firewall_leave_state: true`.
- `tasks_from: way-back-check` fails for a login that is older than that, because an open connection survives a new firewall. `tasks_from: way-back-end` takes the timer away.

It doesn't see UDP services, nor a service that is stopped at that moment.

For a validation, `tasks_from: validate-containers` compares the rules and asks from inside each container's network.

> This role uses `community.general.ufw` for rule management.
