# Respond to a Failed Certificate Renewal

**Status:** Active runbook (not yet used on a real failure; `cert_get_put` is not set up here yet)  
**Intended path:** `docs/runbooks/certificate-renewal-failure.md`  
**Last updated:** 2026-12-14  
**Audience:** Operators, agents  
**Scope:** Certificates that the [`cert_get_put`](https://github.com/grumpyLab/grumpyLab-ansible-cert_get_put) collection requests, renews and installs: finding what failed, checking the DNS provider's token, renewing or rolling back, and the order in which services restart

Names here are examples: the certificate `dir-a-ldap` for `dir-a.lab.example.net`, on the two directory servers `dir-a` and `dir-b.lab.example.net`. Why the lab uses this collection is in the [technical specification](../technical-specification.md#certificates); tiers are in the [same document](../technical-specification.md#access-tiers). The collection's own [runbook](https://github.com/grumpyLab/grumpyLab-ansible-cert_get_put/blob/main/docs/runbook.md) holds the renewing and rolling back. This page adds what is particular to this lab.

## How much time there is

A certificate is renewed when fewer than `renew_before_days` (45) are left, and validation fails when fewer than 30 are left ([identity servers](converge-identity-server.md#5-certificates)). A renewal that fails once is not urgent: the old certificate stays in use, and the next daily run tries again. Read the date it runs out from the service itself:

```bash
openssl s_client -connect dir-a.lab.example.net:636 </dev/null 2>/dev/null | openssl x509 -noout -enddate
```

## 1. Find which job failed (Tier 1)

Two daily jobs run on the get host ([schedule](https://github.com/grumpyLab/grumpyLab-ansible-cert_get_put/blob/main/docs/runbook.md#schedule-the-two-jobs)):

| Job | It does | When it fails |
|---|---|---|
| `get` | Asks the CA for what is due, through a DNS challenge at the provider. Touches no service | No new certificate; the old one stays in use. Go to step 2 |
| `put_and_check` | Installs what changed, restarts the services, checks every certificate | The previous files are put back. Go to step 4 |

`journalctl -u cert-get-put-get.service -u cert-get-put-put.service --since -2d` shows both. The collection's [table of messages](https://github.com/grumpyLab/grumpyLab-ansible-cert_get_put/blob/main/docs/runbook.md#when-something-fails) says what each one means.

## 2. Check the DNS provider's token (Tier 1)

Most `get` failures are the DNS challenge: certbot can't write the `_acme-challenge` record. The messages are `No usable credentials`, or `certbot failed` followed by an authentication or permission error from the provider.

1. **Is the token still valid?** Cloudflare answers without changing anything. Send the token in a header read from standard input, so that it never appears in the process list:

   ```bash
   printf 'Authorization: Bearer %s\n' "$CLOUDFLARE_TOKEN" |
     curl -sS -H @- https://api.cloudflare.com/client/v4/user/tokens/verify
   ```

   `"status": "active"` means it is valid. `expired` or `disabled`, or an error, means it must be replaced at Cloudflare. A token owned by an account, not a user, is checked at `/client/v4/accounts/ACCOUNT_ID/tokens/verify` instead.
2. **May it edit the zone?** The token needs *Zone: DNS: Edit* on the zone of each name in the certificate. A token limited to other zones passes step 1 and still fails the challenge. Cloudflare's dashboard shows its permissions.
3. **Is it the token the job uses?** The `get` job reads it from its credentials file on the get host, not from `.env`. After replacing a token, update both: the value in Bitwarden (`CLOUDFLARE_TOKEN`, [secrets](../../secrets/README.md#lookup-mapping)) and the get host's file. Storing a token is the operator's.
4. **Did the record appear?** If the token is fine and the challenge still fails, the record may be written but not seen. `dig +short TXT _acme-challenge.dir-a.lab.example.net @1.1.1.1` during a run shows whether the public resolvers see it.

## 3. Renew again (Tier 3)

Once the cause is fixed, run `get` for that one certificate, as the collection's runbook describes, with `-e '{"cert_get_put_only": ["dir-a-ldap"]}'`. It changes live DNS records (the challenge) and counts against the CA's rate limits, so it is Tier 3, and it is not repeated without a change: a run that ends in `still due after certbot ran` uses up the limit again.

A key that may have been read by someone is not a renewal: [replace it](https://github.com/grumpyLab/grumpyLab-ansible-cert_get_put/blob/main/docs/runbook.md#replace-a-compromised-key).

## 4. Install, or roll back (Tier 3)

`put_and_check` installs one host after the other and puts the old files back by itself if a service does not start or does not send the new certificate. To go back to the previous certificate by hand, use the collection's [roll back](https://github.com/grumpyLab/grumpyLab-ansible-cert_get_put/blob/main/docs/runbook.md#roll-back). The next `put` installs the newest certificate again, so fix the cause first.

## 5. Restart order

A service reads its certificate when it starts or reloads, so a new certificate means a restart. The order keeps one copy of each service answering:

1. **One server of a pair at a time.** `dir-a` first. Check it serves the new certificate (the `openssl` command above), then `dir-b`. Clients list both, so they carry on through the other one. The certificate list keeps the two servers in separate entries for this reason.
2. **A single server in its quiet hour.** A service with one copy is down for its restart; restart it when nobody uses it.
3. **Servers before their clients.** A client that pins the server's CA or certificate changes only once the server serves the new one.
4. **Never both at once by hand.** If the automatic install failed on the first server, the second still has the old, working certificate. Leave it until the first works.

slapd restarts for about a second ([identity servers](converge-identity-server.md#5-certificates)). When both servers are down at once, see [identity outage](identity-outage-response.md).

## Afterwards

1. Validation passes, for example `make ansible-validate-identity` for the directory servers.
2. The incident's ticket records:
   - what failed;
   - how many days were left;
   - what was replaced (a token, a key, a setting).
