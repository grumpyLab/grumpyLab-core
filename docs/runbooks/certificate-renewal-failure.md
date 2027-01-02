# Respond to a Failed Certificate Renewal

**Kind:** runbook  
**Audience:** Operator  
**Last updated:** 2027-01-01  
**Status:** Active runbook  
**Scope:** Certificates that the [`cert_get_put`](https://github.com/grumpyLab/grumpyLab-ansible-cert_get_put) collection requests, renews, and installs: finding what failed, checking the DNS provider's token, renewing or rolling back, and restarting services by hand

Names here are examples: the certificate `dir-a-ldap` for `dir-a.lab.example.net`, on the two directory servers `dir-a` and `dir-b.lab.example.net`. Why the project uses this collection is in the [technical specification](../specifications/technical-specification.md#certificates); tiers are in the [access specification](../specifications/access-specification.md#access-tiers). The collection's own [runbook](https://github.com/grumpyLab/grumpyLab-ansible-cert_get_put/blob/main/docs/runbook.md) holds the renewing and rolling back. This page adds what is particular to grumpyLab.

## How much time there is

A failed renewal leaves weeks, not hours ([how renewal works](../specifications/technical-specification.md#certificates)). Read the date the certificate runs out from the service itself:

```bash
openssl s_client -connect dir-a.lab.example.net:636 </dev/null 2>/dev/null | openssl x509 -noout -enddate
```

If the get host is lost, or there's none yet, certificates come from the toolbox: [Issue certificates from the toolbox](issue-bootstrap-certificates.md#7-as-the-failsafe). Checking the token (step 2) and restarting by hand (step 5) apply there too, except that the toolbox reads the token from the secrets manager or `.env` at each run, not from a file.

## 1. Find which job failed (Tier 1)

Two jobs ([where they run](../specifications/technical-specification.md#certificates)):

| Job | Runs | It does | When it fails |
|---|---|---|---|
| `get` | On the get host, by its timer | Asks the CA for what is due, through a DNS challenge at the provider. Touches no service | No new certificate; the old one stays in use. Go to step 2 |
| `put_and_check` | From the toolbox: `make certificates-put` | Installs what changed, restarts the services, checks every certificate | The previous files are put back. Go to step 4 |

The job's files are on the get host in `/local/pods/cert-get-put`: the store in `secrets/store/`, the DNS token in `secrets/credentials`. If a run stops with "still in the old place", move them first: `make pod-move-in SERVICE=cert-get-put`.

On the get host, `journalctl -u cert-get-put.service --since -2d` shows the timer's runs, and `systemctl list-timers cert-get-put.timer` its next one. `make certificates-put` prints its own result, and `make certificates-check` reports every certificate without changing anything. The collection's [table of messages](https://github.com/grumpyLab/grumpyLab-ansible-cert_get_put/blob/main/docs/runbook.md#when-something-fails) says what each one means.

## 2. Check the DNS provider's token (Tier 1)

Most `get` failures are the DNS challenge: certbot can't write the `_acme-challenge` record. The messages are `No usable credentials`, or `certbot failed` followed by an authentication or permission error from the provider.

1. **Is the token still valid?** Cloudflare answers without changing anything. Send the token in a header read from standard input, so that it never appears in the process list:

   ```bash
   printf 'Authorization: Bearer %s\n' "$CERT_GET_PUT_DNS_TOKEN" |
     curl -sS -H @- https://api.cloudflare.com/client/v4/user/tokens/verify
   ```

   `"status": "active"` means it is valid. `expired` or `disabled`, or an error, means it must be replaced at Cloudflare. A token owned by an account, not a user, is checked at `/client/v4/accounts/ACCOUNT_ID/tokens/verify` instead.
2. **May it edit the zone?** The token needs *Zone: DNS: Edit* on the zone of each name in the certificate. A token limited to other zones passes step 1 and still fails the challenge. Cloudflare's dashboard shows its permissions.
3. **Is it the token the job uses?** The get host's timer reads its credentials file. The get host's converge and `make certificates-get` write that file from `CERT_GET_PUT_DNS_TOKEN` ([classes of secret](../specifications/access-specification.md#classes-of-secret)), not from `CLOUDFLARE_TOKEN`, which is octoDNS's. After replacing a token, store the new value as `CERT_GET_PUT_DNS_TOKEN` ([steps](./manage-secrets.md)), then run `make certificates-get`: it writes the file before it renews.
4. **Did the record appear?** If the token is fine and the challenge still fails, the record may be written but not seen. `scripts/toolbox dig +short TXT _acme-challenge.dir-a.lab.example.net @1.1.1.1` during a run shows whether the public resolvers see it.

## 3. Renew again (Tier 3)

Once the cause is fixed, run `get` for that one certificate, first as a preview:

```bash
scripts/toolbox make certificates-get CERTIFICATES_ONLY=dir-a-ldap ANSIBLE_CHECK=1
scripts/toolbox make certificates-get CERTIFICATES_ONLY=dir-a-ldap
```

The second command changes live DNS records (the challenge) and counts against the CA's rate limits, so it is Tier 3, and it is not repeated without a change: a run that ends in `still due after certbot ran` uses up the limit again.

**A missed time is caught up by itself.** When a run starts, wakes or restarts the timer and a scheduled time was missed, systemd catches it up, and the run doesn't wait for that renewal. It begins at once when the get host has been up for more than an hour (the timer's random delay), otherwise at some moment in the first hour after the boot. `systemctl status cert-get-put.service` on the get host shows how it ended.

To see that the timer's own job works again, start it once. It asks for everything that is due, so it is Tier 3 too:

```bash
scripts/toolbox make pod-run-job SERVICE=cert-get-put ANSIBLE_CHECK=1
scripts/toolbox make pod-run-job SERVICE=cert-get-put
```

### A new key before the certificate is due (Tier 3)

A key that may have been read by someone is replaced, not renewed. This requests the named certificate now, with a new key. The preview must say `it was forced`:

```bash
scripts/toolbox make certificates-get CERTIFICATES_ONLY=dir-a-ldap CERTIFICATES_NEW_KEY=1 ANSIBLE_CHECK=1
scripts/toolbox make certificates-get CERTIFICATES_ONLY=dir-a-ldap CERTIFICATES_NEW_KEY=1
```

The old certificate and its key stay in the store, and the service uses them until [step 4](#4-install-or-roll-back-tier-3) has installed the new ones. Each run of the second command requests one more, which counts against the CA's rate limits. Afterwards [revoke the old certificate](https://github.com/grumpyLab/grumpyLab-ansible-cert_get_put/blob/main/docs/runbook.md#replace-a-compromised-key), step 2 there.

## 4. Install, or roll back (Tier 3)

`put_and_check` installs one host after the other and puts the old files back by itself if a service does not start or does not send the new certificate:

```bash
scripts/toolbox make certificates-put CERTIFICATES_ONLY=dir-a-ldap ANSIBLE_CHECK=1
scripts/toolbox make certificates-put CERTIFICATES_ONLY=dir-a-ldap
```

To go back to the previous certificate by hand, use the collection's [roll back](https://github.com/grumpyLab/grumpyLab-ansible-cert_get_put/blob/main/docs/runbook.md#roll-back). The next `put` installs the newest certificate again, so fix the cause first.

## 5. Restart by hand

Only when the automatic install can't do it. Keep one copy of each service answering ([order](../specifications/technical-specification.md#certificates)):

1. **A pair:** restart `dir-a`, check it serves the new certificate (the `openssl` command above), then `dir-b`. Never both at once.
2. **A single server:** restart it in its quiet hour.
3. **Clients that pin the server's CA or certificate:** change them only once the server serves the new one.

When both directory servers are down at once, see [identity outage](identity-outage-response.md).

## Afterwards

1. Validation passes, for example `make validate SERVICE=identity` for the directory servers.
2. The incident's ticket records:
   - what failed;
   - how many days were left;
   - what was replaced (a token, a key, a setting).
