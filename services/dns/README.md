# OctoDNS integration

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-15

> See [`README.md`](../../README.md) for the documentation hub, [`docs/technical-specification.md`](../../docs/technical-specification.md#dns-and-certificate-implementation) for the implementation baseline, and [`docs/data-specification.md`](../../docs/data-specification.md#environment-and-designation-model) for the canonical designation model.

For macOS bootstrap operator environment prerequisites and compose-provider troubleshooting, see [`services/containers/bootstrap/podman-compose/README.md`](../../services/containers/bootstrap/podman-compose/README.md#macos-prerequisites-and-preflight).

The DNS of the public and private scopes is kept as octoDNS YAML. It is the source of the public zone. An installation that moves from an existing DNS server may keep the private zone as a copy of that server's until its cut-over ([below](#private-dns-source)):

- public: the public domain's zone in `services/dns/zones/`
- private: the private domain's zone in `services/dns/zones/`

## Providers

- Public target: Cloudflare via `CLOUDFLARE_TOKEN`, a scoped API token (Zone Read, DNS Read, DNS Edit on the zone) sent as a Bearer token, with no account email; supplied directly or through Bitwarden Secrets Manager
- A record's Cloudflare options, such as `proxied`, go under `octodns: cloudflare:`, the key octodns-cloudflare reads, not under the provider's name in `config.yaml`. Options under any other key are silently ignored; `make check` fails on them ([test](../../tests/test_dns_provider_options.py))
- Private target: local YAML output by default, or the live primary by RFC2136 (`octodns_bind.Rfc2136Provider`, in the toolbox), whose key `INTERNAL_DNS_KEY_SECRET` `scripts/octodns` reads from that primary for each run

## Protect a zone from deletions

A provider's zone can hold records that octoDNS doesn't manage, such as an address kept up by a dynamic-DNS updater. A record left out of the zone file, or renamed, shows up in a plan as a Delete, and an apply removes it. The core's `NoDeletes` processor ([`processors/grumpylab_octodns.py`](processors/grumpylab_octodns.py)) fails any plan that has a Delete and names each record. `scripts/octodns` puts the folder on `PYTHONPATH`. A configuration turns it on per zone in `services/dns/config.yaml`:

```yaml
processors:
  no-deletes:
    class: grumpylab_octodns.NoDeletes
zones:
  example.net.:
    sources: [zones]
    targets: [cloudflare]
    processors: [no-deletes]
```

- A record that another tool keeps goes in the zone file marked `octodns: ignored: true`. It is never left out: octoDNS skips an ignored record in both directions, so it is neither changed nor deleted.
- To remove a record on purpose, take the processor off the zone in the same change, and put it back in the next one.

## Commands

The workspace Python virtual environment is managed through the vendored `Makefile.venv` include.

- `make dns-install` — create or refresh `.venv`
- `make show-venv` — inspect the current managed Python environment
- `make clean-venv` — remove the managed `.venv`
- `make config-validate`
- `make dns-validate`
- `make dns-plan`
- `make dns-apply`
- `make dns-force`
- `make dns-migrate`

Direct script usage is supported only through the single `./scripts/octodns` entrypoint. If a repo `.env` file is present, its literal assignments are loaded automatically; nonempty inherited DNS credentials take precedence. Make recipes use the same loader. See [`secrets/README.md`](../../secrets/README.md#bitwarden-secrets-manager) for setup.

Supported commands:

- `./scripts/octodns validate`
- `./scripts/octodns plan`
- `./scripts/octodns apply`
- `./scripts/octodns force`

## Roll back a zone change

A zone change is undone the way it was made: through Git and a plan, never by editing the provider by hand. Names here are examples.

1. **Restore the zone file** as it was before the change, in a new commit on a branch, for example `git revert <commit>`, or `git checkout <commit>~1 -- services/dns/zones/example.net.yaml`.
2. **Validate it:** `make config-validate`, then `make dns-validate`.
3. **Plan it:** `make dns-plan`. The plan must show exactly the reverse of the change, and nothing else. If it shows more, someone changed the provider in between: stop and resolve that first.
4. **Apply it** (Tier 3), once the plan is a clean revert: `make dns-apply`.
5. **Check:** the changed names resolve as before, from a public resolver for the public zone, or from a client of the private servers, for example `scripts/toolbox dig +short www.example.net @192.0.2.53`.
6. **Merge the revert** through a pull request like any change, so that `main` and the provider agree again.

The private zone's server takes records only through RFC2136 updates after the cut-over. Its rollback is in the [DNS server runbook](../../docs/runbooks/converge-dns-server.md#7-roll-back).

## Migration pattern

1. Import the current private BIND zone with `scripts/import-bind-zone.py ZONE_FILE OUTPUT.yaml --origin ZONE`.
2. Dump or compare the public provider records as needed.
3. Review diffs carefully.
4. Run a dry run first.
5. Apply only after the plan is clean.

## Private DNS source

The private zone is sourced from the BIND files under:

- `<bind-source-dir>/named.conf.local`
- `<bind-source-dir>/primary/db.<private-domain>`

`<bind-source-dir>` is the local path to your exported BIND zone files.

Use `scripts/import-bind-zone.py` to regenerate `services/dns/zones/<private-domain>.yaml` from those files.

During such a move the YAML is a copy of the old server's zone and may drift; until the new DNS servers are live, the old server is the reference.
