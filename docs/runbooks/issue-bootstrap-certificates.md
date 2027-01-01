# Issue Certificates from the Toolbox

**Kind:** runbook  
**Audience:** Operator  
**Last updated:** 2026-12-27  
**Status:** Draft until its first run against Let's Encrypt. `make certificates-bootstrap` is built ([core#262](https://github.com/grumpyLab/grumpyLab-core/issues/262)) and tested in local plays  
**Scope:** Issuing and installing certificates from the operator's toolbox, at bootstrap and as the failsafe when the get host is lost: the token, staging, production, renewal, and what a recreate or a killed run leaves

Names here are examples: the certificates `dir-a-ldap` and `dir-b-ldap` for the two directory servers `dir-a` and `dir-b.lab.example.net`. The rules are in the technical specification, [bootstrap from the toolbox](../specifications/technical-specification.md#bootstrap-from-the-toolbox). The installation's decision records say when its bootstrap ends and a get host takes over. Every run except a preview (`ANSIBLE_CHECK=1`) is Tier 3: it writes live DNS records for the challenge, counts against the CA's rate limits, and restarts services ([tiers](../specifications/access-specification.md#access-tiers)).

## How it works

- `make certificates-bootstrap` runs certbot inside the toolbox, through the [`cert_get_put`](https://github.com/grumpyLab/grumpyLab-ansible-cert_get_put) collection, and installs what it got in the same run, one target after the other.
- It requests only what a target serves as due: missing, a service's own temporary certificate, or fewer than `renew_before_days` (20) left. A run with nothing due changes nothing.
- A line with `PROBLEM` stops the run before anything is requested: an installed certificate can't be read, or it is valid for less time than its renewal window. Fix that first, or name another certificate with `CERTIFICATES_ONLY`.
- The keys, the certificates, and the ACME account key stay in the store, in the configuration's key folder: on the host `<configuration checkout>/secrets/runtime/certificates`, in the toolbox `/workspace/config/secrets/runtime/certificates` ([one folder, two paths](../specifications/toolbox-structure-specification.md#two-checkouts-two-mounts)). They're never in a repository or the secrets manager, and a recreate of the toolbox keeps them.
- The toolbox must have the configuration mounted. If it doesn't, recreate it on the host, with `GRUMPYLAB_CONFIG_DIR` set: `make bootstrap-recreate`.
- To see what the store holds, names and dates only, in the toolbox: `GRUMPYLAB_CONFIG_DIR=<configuration checkout> scripts/toolbox make certificates-store`.
- It runs only when you call it. Building, recreating, or starting the toolbox issues nothing.
- It refuses to run on an agent host.

## The whole run, as one script (Tier 3)

Once the token is stored ([step 1](#1-store-the-token-tier-3-once)) and each service runs on its server, start this on the workstation, in a terminal, from the core's main checkout:

```bash
scripts/certificates-run <configuration checkout>
```

- It brings both checkouts to GitHub's `main`, and checks the toolbox, the configuration, the pinned collection, and the token. Then it does steps 2 and 3 below, one certificate after the other, and a final check. With directory servers in the configuration, it also checks that they hold the same changes.
- Before each production request it shows what is due and asks for a typed word.
- It stops at the first result that isn't the good one, and says what to do. Then start it again: what is served already is skipped, and a certificate that is already in the store is installed without a new request.
- It leaves a checkout with local changes, or on another branch, alone.
- The screen shows results only. The full output is in a private folder, which it names.

It's also the renewal of [step 4](#4-renew-while-the-bootstrap-lasts-tier-3). The steps below are the same run by hand.

## 1. Store the token (Tier 3, once)

The DNS challenge needs a scoped Cloudflare API token with *Zone: DNS: Edit* on the zone of each name, never the global API key. It's `CERT_GET_PUT_DNS_TOKEN`, separate from octoDNS's `CLOUDFLARE_TOKEN`.

1. Create the token at Cloudflare, and give it an expiry.
2. The installation's catalog (`metadata/config/shared/secrets-manager-catalog.yaml`) must list `CERT_GET_PUT_DNS_TOKEN`. Until it does, `bws-push` refuses the key as unknown.
3. Store it, with the value typed at a hidden prompt:

   ```bash
   scripts/toolbox make bws-push BWS_PROMPT=CERT_GET_PUT_DNS_TOKEN
   ```

A value in `.env` overrides the stored one, as for every secret. The run gets the token as a value. The collection writes it to a temporary `0600` file for certbot and removes it after the run, also after a failure. It is never on a command line, and never in a file between runs.

## 2. Staging first (Tier 3)

Staging proves the token, the plugin, and the challenge against Let's Encrypt's staging CA, which has its own, wider limits. It's the default, with a store of its own. A staging run requests what its own store lacks or has due, whatever the targets serve. The collection's `put` refuses staging certificates, so a staging run installs nothing.

```bash
scripts/toolbox make certificates-bootstrap CERTIFICATES_ACME=staging ANSIBLE_CHECK=1
scripts/toolbox make certificates-bootstrap CERTIFICATES_ACME=staging
```

If the second run fails, go by the collection's [table of messages](https://github.com/grumpyLab/grumpyLab-ansible-cert_get_put/blob/main/docs/runbook.md#when-something-fails), and check the token as in [a failed renewal](certificate-renewal-failure.md#2-check-the-dns-providers-token-tier-1). Don't move to production until staging passes. Five failed validations per name in an hour block that name for the hour.

## 3. Production, one certificate at a time (Tier 3)

The service must already run on its target, for example slapd after the [LDAP converge](converge-identity-server.md#5-certificates). Preview, then the first server of a pair, and the second only once the first serves its new certificate ([restart order](../specifications/technical-specification.md#certificates)):

```bash
scripts/toolbox make certificates-bootstrap CERTIFICATES_ACME=production CERTIFICATES_ONLY=dir-a-ldap ANSIBLE_CHECK=1
scripts/toolbox make certificates-bootstrap CERTIFICATES_ACME=production CERTIFICATES_ONLY=dir-a-ldap
scripts/toolbox make certificates-bootstrap CERTIFICATES_ACME=production CERTIFICATES_ONLY=dir-b-ldap ANSIBLE_CHECK=1
scripts/toolbox make certificates-bootstrap CERTIFICATES_ACME=production CERTIFICATES_ONLY=dir-b-ldap
```

The preview shows what each target serves and what would be requested. The real run requests, installs, restarts the service, and checks that it serves the new certificate. If the service doesn't start, or doesn't send the new certificate, the collection puts the previous files back.

Then check everything, which only reads:

```bash
scripts/toolbox make certificates-check
```

Let's Encrypt allows 5 certificates for the same set of names every 7 days. A real run that requested and then failed to install has used one of them, so fix the cause before running it again.

### If the DNS challenge fails

certbot's text follows `certbot failed` in the output:

- **An authentication or permission error:** the token is wrong, expired, or may not edit the zone. Replace it as in step 1, and revoke the old one.
- **The TXT record is missing or wrong:** it wasn't visible to the CA yet. Raise `cert_get_put_dns_propagation_seconds` in the configuration's certificate settings, for example to 120.

Wait before you try again, and go back to staging first.

## 4. Renew while the bootstrap lasts (Tier 3)

There's no timer on this path. Renewal starts at 20 days left, and a service's validation fails below 14, so run it at least every 5 days:

```bash
scripts/toolbox make certificates-bootstrap CERTIFICATES_ACME=production ANSIBLE_CHECK=1
scripts/toolbox make certificates-bootstrap CERTIFICATES_ACME=production
```

Only certificates within 20 days of their end are requested and installed. The rest are left alone.

## 5. After a recreate of the toolbox, or on a new workstation

`make bootstrap-recreate` keeps the store: it is a folder in the configuration's checkout, not in the container. On a new workstation, or after you delete it, the store is empty, and nothing is lost that matters:

- the servers keep serving what they have;
- the next run reads what they serve and requests nothing until a certificate is due;
- when one is due, the run registers a new ACME account and makes a new key.

Don't back up the store or copy it to another place to keep it.

## 6. A run that was killed

A run stopped hard, before its cleanup, can leave a `credentials.*` folder holding the token in the store's state folder. The next run removes it before anything else. To get rid of it at once, on the host: `rm -rf <configuration checkout>/secrets/runtime/certificates/credentials.*`. If the folder may have been read by someone else in the meantime, treat the token as leaked: replace it at Cloudflare, store the new value as in step 1, and revoke the old one.

A run killed between the request and the install has a new certificate in the store that isn't installed. The next run installs it, because the target still serves the old one as due.

## 7. As the failsafe

Once a get host issues the certificates, this path stays for when that host is lost:

1. See how much time there is: `scripts/toolbox make certificates-check`, or the [`openssl` command](certificate-renewal-failure.md#how-much-time-there-is).
2. Run [step 4](#4-renew-while-the-bootstrap-lasts-tier-3). It issues and installs only what is due, from the toolbox's store.
3. Rebuild the get host. Its store starts empty, so its first `get` requests every certificate again, which uses one of the 5 a week for each set of names.

Keep running step 4 every 5 days until the get host renews on its own again.
