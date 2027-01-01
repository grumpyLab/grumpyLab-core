# `package_cache_client` role

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2026-12-25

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
| `/etc/yum.repos.d/package-cache.repo` | Rocky Linux: repositories that dnf prefers, with the cache as the first address and Rocky Linux's server as the second. The distribution's own files stay as they are |

- Sources over `https://` never go through the cache.
- apt can keep one connection for everything on a server, so a folder that no list names, on a server that has a listed one, may still reach the cache, which refuses it. Add it to `sources` then.
- An older cache's file that was removed doesn't come back when the switch is turned off again; the host then fetches directly.
- With a cache that hangs, apt loses five seconds for each server, and dnf ten for each file.
