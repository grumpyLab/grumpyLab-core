# `package_cache` role

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2027-01-01

The cache that fetches each package from the internet once: [apt-cacher-ng in a container](https://github.com/grumpyLab/grumpyLab-container-apt-cacher-ng), as a quadlet with the name `package-cache`. The rules are in the [technical specification](../../../../docs/specifications/technical-specification.md#package-cache); the playbooks are `converge-package-cache.yml`, `validate-package-cache.yml`, and `remove-package-cache.yml`. The hosts' side is the role [`package_cache_client`](../package_cache_client/README.md).

| Variable | Default | Meaning |
|---|---|---|
| `package_cache_image` | the published image | The image with its digest, and its version in a comment behind it. Without a digest the role stops, except on a sandbox guest |
| `package_cache_uid` | `0` | The number of its account, from its entry in `podman/services.yaml`. It has no name on the host |
| `package_cache_config_folder` | `""` | Its `config/`: the file `settings` and what the cache may fetch |
| `package_cache_cache_folder` | `""` | Its `cache/`: the packages |
| `package_cache_port` | `3142` | The port on the host |
| `package_cache_max_gb` | `0` | The cache's largest size, in whole GB: `cache_max_gb` of its entry |
| `package_cache_clients` | `[]` | The networks that may use it |
| `package_cache_upstreams` | `""` | What it may fetch, from the filter `package_cache_upstreams` |

- **Before the first converge:** both shares of the [pod layout](../pod_layout/README.md), the entry below in `podman/services.yaml`, the DNS name, and `make podman-converge`, which mounts the shares and makes the folders.

  ```yaml
  - name: package-cache
    host: app01               # the one host of the inventory group package_cache
    uid: 70502
    dns_name: packages.lab.example.net   # name in package-cache.yaml
    parts: [config, cache]
    cache_max_gb: 20
  ```

- **Its settings** are written by the layout's program as the cache's account, because root has no rights on the share. That refuses while the share doesn't answer or another host has the cache.
- **Without the storage** it doesn't start, and the hosts fetch directly. The layout's timer starts it when the storage is back.
- **An emptied `cache/`** is filled again. Empty it only while the cache is stopped, and leave the folder itself.
- **To take it away:** `make package-cache-remove`, first with `ANSIBLE_CHECK=1`. The folders stay unless you add `FOLDERS=1`. The last lines say what to take out of the configuration. The image stays in Podman: `podman image rm` deletes it.
- **A cache from before the pod layout** isn't moved: its packages are fetched again. Once the new one runs, delete the two old folders by hand.
- **How full is it?** On the host: `podman exec package-cache status`.
- **Error 503 "Cannot allocate memory"** in `apt update`, for minutes and again later, although the name server answers and `healthcheck` says that the cache is well: the name server sends a DNS cookie (RFC 7873) in some answers and none in others, as forwarders with a memory do, for example dnsmasq. The cache's library for look-ups then drops the answers without one for up to two minutes. A host with one address for each source misses those lists, and `apt update` only warns. Let the host of the cache ask name servers that send the cookie in every answer, such as BIND, or in none. The library's own [correction](https://github.com/c-ares/c-ares/pull/1657), which asks again over TCP, is newer than its version 1.34.9 in the image.
- The container is in Podman's default network, so the host's firewall needs its port in `podman/services.yaml`. Where that firewall is on, `make podman-firewall-converge LIMIT=<host>` has to follow this playbook: only that adds the rule.
