# `firewalld_firewall` role

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2027-01-01

> See [`../README.md`](../README.md) for the role collection overview, and [`../ufw_firewall/README.md`](../ufw_firewall/README.md) for the same job on Debian-family hosts.

The host firewall of RedHat-family hosts, with firewalld:

- installs firewalld, and starts it now and at every boot;
- opens the services in `firewalld_firewall_services` to everyone, before the firewall starts. `ssh` has to be one of them, because Ansible comes in that way;
- opens the ports in `firewalld_firewall_sources` to the listed IPv4 sources only. Each entry's sources are one set (ipset), written whole on every run, so a source that is taken out loses its access. The role compares the running firewall with it and reloads if they differ, also when an earlier run stopped halfway;
- closes every other service that the zone allows, such as cockpit, which the distribution opens.

It sets one zone, `public`, and stops if that isn't the host's default zone, because rules elsewhere would do nothing. It looks before it changes or starts anything, also while firewalld is stopped: with the default zone `drop`, the start would close SSH. It also stops if another zone lists an interface or a source, now or after the next reload, or if the network's own settings name another zone (NetworkManager's `connection.zone`). The message names the zone and what it lists. Move what somebody put there by hand into `public`. Leave what another program put there, such as a container network in `trusted`: the program needs it, and this role can't look after such a host yet.

**What it leaves alone:** ports and rules that something else added to the zone, and the rule of an entry whose name is no longer in the list.

In check mode on a host without firewalld, the role ends after the package step and says what was not previewed.

The variables are in [`defaults/main.yml`](defaults/main.yml).
