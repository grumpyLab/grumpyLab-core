# `package_cache` role

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-25

The cache that fetches each package from the internet once: [apt-cacher-ng in a container](https://github.com/grumpyLab/grumpyLab-container-apt-cacher-ng), as a quadlet with the name `package-cache`. The rules are in the [technical specification](../../../../docs/technical-specification.md#package-cache); the playbooks are `converge-package-cache.yml` and `validate-package-cache.yml`. The hosts' side is the role [`package_cache_client`](../package_cache_client/README.md).

| Variable | Default | Meaning |
|---|---|---|
| `package_cache_image` | `""` | The image with its digest. Without one the role stops, except on a sandbox guest |
| `package_cache_config_folder` | `""` | The folder on the host with what the cache may fetch |
| `package_cache_cache_folder` | `""` | The folder on the host with the packages |
| `package_cache_port` | `3142` | The port on the host |
| `package_cache_max_gb` | `0` | The cache's largest size, in whole GB |
| `package_cache_clients` | `[]` | The networks that may use it |
| `package_cache_upstreams` | `""` | What it may fetch, from the filter `package_cache_upstreams` |

- **To move the cache to another host,** change the inventory group and the DNS name, and converge. The packages needn't come along: what is missing is fetched again. Ansible writes the other folder.
- **How full is it?** On the host: `podman exec package-cache status`.
- The container is in Podman's default network, so the host's firewall needs its port in `podman/services.yaml`. Where that firewall is on, `make podman-firewall-converge FIREWALL_HOST=<host>` has to follow this playbook: only that adds the rule.
