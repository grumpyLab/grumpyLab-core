# `package_cache_client` role

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2027-01-01

Lets a host ask the [package cache](../../../../docs/specifications/technical-specification.md#package-cache) first, and the distribution's own servers when the cache doesn't answer. It is part of the base.

| Variable | Default | Meaning |
|---|---|---|
| `package_cache_client_use` | `false` | Whether the host asks the cache. `false` takes away what this role wrote |
| `package_cache_client_name`, `package_cache_client_port` | `""`, `3142` | Where the cache is |
| `package_cache_client_places` | `[]` | What it fetches, as server/folder; everything else is asked for directly |
| `package_cache_client_replaces` | `[]` | Files in `/etc/apt/apt.conf.d` that name an older cache. They are removed, because a fixed proxy wins over this role's program |

| On the host | What |
|---|---|
| `/usr/local/lib/package-cache-proxy`, `/etc/apt/apt.conf.d/80package-cache` | Debian and Ubuntu: apt asks the program once for each server in a run. It answers with the cache if that has the address, and with `DIRECT` otherwise. The setting also keeps `https://` direct |
| `/etc/apt/mirrors/*.list` | Debian's cloud images only, which name their servers with `https://`. One line with the address that the cache can read comes first, where the list names Debian's own server; every other line stays |
| `/etc/apt/sources.list`, `/etc/apt/sources.list.d/*` | Hosts that name one `http://` address for a source, such as a Proxmox VE node. The same source is named once more behind it, as `https://server:443/…`, with a comment that says whose it is. Only for servers that answer over `https://`: Debian's and Proxmox VE's, not Ubuntu's. Nothing else in the files changes |
| `/etc/yum.repos.d/package-cache.repo` | Rocky Linux: repositories that dnf prefers, with the cache as the first address and Rocky Linux's server as the second. The distribution's own files stay as they are |

- Sources over `https://` never go through the cache.
- With the second address a host has each list twice, once from the cache and once from the distribution, and sees a new update when either has it. A package comes from the second address when the cache doesn't deliver it. When the cache answers a request for a list with an error, `apt-get update` still ends with an error, but the direct lists are there and an install works.
- `:443` belongs to the second address. Without it apt takes the two for one source and never asks the second. Proxmox VE's own page of repositories still knows the source by the first one.
- apt can keep one connection for everything on a server, so a folder that no list names, on a server that has a listed one, may still reach the cache, which refuses it. Add it to `sources` then.
- An older cache's file that was removed doesn't come back when the switch is turned off again; the host then fetches directly.
- With a cache that hangs, apt loses five seconds for each server, and dnf ten for each file.
