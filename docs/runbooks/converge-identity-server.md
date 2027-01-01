# Converge the LDAP Servers

**Kind:** runbook  
**Audience:** Operator  
**Last updated:** 2027-01-01  
**Status:** Active runbook  
**Scope:** Making a new directory, converging, validating, restoring, and rebuilding OpenLDAP on the foundation VMs (in the [example lab](../example-lab.yaml), `infra01` and `infra02`), and installing its certificates

How the servers work, what the converge refuses, what the validation checks, and why a restore takes both servers: [technical specification, LDAP servers](../specifications/technical-specification.md#ldap-servers). Tiers are in the [access specification](../specifications/access-specification.md#access-tiers).

## 1. Before the first converge

1. Settle the `DECIDE` and `DISCOVER` values in `directory.yaml`; `make config-validate` lists what is pending.
2. Check that `LDAP_READER_DN` and `LDAP_READER_PASSWORD` are set in the toolbox environment, and that the DN equals `reader_dn` in `directory.yaml`.

## 2. Converge (Tier 3)

### A new directory

For servers that have none: after the VMs are built and DNS is converged on them. In a terminal, from the operator's toolbox; it refuses to run on an agent host.

1. The passwords of the three service accounts are stored: `LDAP_ADMIN_PASSWORD`, `LDAP_READER_PASSWORD`, and `LDAP_BIND_PASSWORD` ([steps](./manage-secrets.md)).
2. The configuration's certificate list has an entry for each server ([section 5](#5-certificates), step 2), and the DNS provider's token is stored. If it has never been used, prove it first with a [staging run](issue-bootstrap-certificates.md).
3. Look at the plan, then start it:

   ```bash
   scripts/toolbox make identity-bring-up ANSIBLE_CHECK=1
   scripts/toolbox make identity-bring-up
   ```

After the plan it asks for the word `directory`, before it changes anything, and for `production` before each request to Let's Encrypt. Then it does everything by itself: the converge of every server, their certificates, the base with the three service accounts, the first backups, and the validation. People and groups come afterwards.

**It stopped?** Put right what it names, and start the same command again. It goes on where it was.

**It refuses?** Then a server already holds a directory, didn't answer, or can't be read. Nothing was changed. The message has the reason, for a directory that can't be read in slapd's own words, and names the section to go on with: [One server lost](#one-server-lost) or [A bring-up that was killed](#a-bring-up-that-was-killed).

### Servers with a directory, or step by step

One server at a time, the first one (`infra01`) first:

```bash
make identity-server-converge LIMIT=infra01 ANSIBLE_CHECK=1
make identity-server-converge LIMIT=infra01
make identity-server-converge LIMIT=infra01    # must report changed=0
```

On a VM without OpenLDAP, check mode shows `NOT PREVIEWED` for that role, and must still end with `failed=0`.

**After the first converge of both servers,** without `make identity-bring-up`, in this order. Validation fails until all three are done:

1. [Install the certificates](#5-certificates).
2. Load the directory on the first server (`grumpylab-ldap-load`). The other copies it.
3. Make a first backup on each server: `systemctl start grumpylab-ldap-backup` as root, or wait for 04:00.

## 3. Validate

Once both servers hold the directory:

```bash
make validate SERVICE=identity
```

Then check that agents can log in. It must print `PASS` with the system logs readable:

```bash
scripts/agent-login-check infra01.lab.example.net
```

## 4. Restore or rebuild

Run the commands on the servers as root (Tier 3).

### One server lost

The same for the first and the second server; here `infra02` is lost. **Change nothing on the one that is left:** it has the only directory.

1. On `infra01`: `systemctl start grumpylab-ldap-backup`, before the new server is connected.
2. Rebuild the VM of `infra02`, with the same name and address.
3. Converge DNS and then LDAP on it alone: `make dns-server-converge LIMIT=infra02`, `make identity-server-converge LIMIT=infra02`.
4. [Install its certificate](#5-certificates). From then on it copies the directory from `infra01`; load nothing.
5. On `infra02`: `systemctl start grumpylab-ldap-backup`.
6. `make validate SERVICE=identity`. It passes once the copy is complete. `infra01` can take a minute until it copies from the new server too.

To empty a server that isn't rebuilt, so that it copies the other one: `grumpylab-ldap-load --empty --replace`.

### A bring-up that was killed

`make identity-bring-up` was killed while it loaded the first entries on `infra01`. slapd is off there then, or runs with entries that no note names. The command can't tell that from a directory in use, so it refuses. Go by what `ls -l /var/lib/ldap` on `infra01` shows for `data.mdb`:

- **It belongs to `root`:** the loading was killed while it wrote. slapd has an account of its own and can't open the file. Nobody has used this directory.
  1. On `infra01`: `rm /var/lib/ldap/data.mdb /var/lib/ldap/lock.mdb`, then `systemctl start slapd`
  2. Start `make identity-bring-up` again.
- **It belongs to `openldap`:** the entries are whole, and only the note is missing.
  1. **Make sure that it is the new, empty directory:** on `infra01`, `slapcat -n 1 | grep -c '^dn:'` says 6 or less, or after an export at most the number that the plan showed. With more, somebody has added entries: stop here.
  2. On `infra02`: `systemctl stop slapd`
  3. On `infra01`, then on `infra02`: `grumpylab-ldap-load --empty --replace`
  4. Start `make identity-bring-up` again.
  5. When it has finished, delete `/var/lib/ldap.replaced-<time>` on both servers. It holds password hashes.

The folder with the first entries, `/run/grumpylab-ldap-bring-up` on `infra01`, holds password hashes too. It is in memory only. The next start of the command removes it; if you don't start it again, delete the folder yourself.

### A bring-up with the wrong entries

With `FROM`, the command says that the unfinished directory was loaded without an export, or from another one. That happens when `FROM` was forgotten and the run was stopped. The directory hasn't been used, and the export isn't in it. Go by steps 2 to 5 of "It belongs to `openldap`" [above](#a-bring-up-that-was-killed), and start the command with `FROM`. If it says so again after that, `infra02` was probably not stopped (step 2), and `infra01` copied the old entries back from it: do steps 2 to 5 again.

### Going back to a backup

**Entries deleted or changed by mistake.** To go back to a backup on both servers:

1. On `infra02`: `systemctl stop slapd`
2. On `infra01`: choose a commit from `git -C /var/backups/ldap log`, then `grumpylab-ldap-load --backup <commit> --replace`
   - The log shows only the time and the number of entries of each backup, so choose by the time: the last one before the mistake.
   - Logins and lookups fail while it loads, because no server answers: a second or so for a small directory.
3. On `infra02`: `grumpylab-ldap-load --empty --replace`. It starts slapd and copies `infra01`.
4. `make validate SERVICE=identity`

Every change since that backup is lost. The replaced database is kept in `/var/lib/ldap.replaced-<time>` on each server; delete it once the result is confirmed. It holds password hashes.

### Both servers lost

Only the copy that is kept off both servers helps: an export (`directory.ldif` of the daily backup). **Everything that was changed after it is lost,** passwords too. If one server is left, or its disk, don't do this: go by [One server lost](#one-server-lost). The command refuses as soon as a server holds entries.

1. Rebuild both VMs and converge DNS on them.
2. Put the export into the configuration's key folder, `secrets/runtime/`, for its owner alone (`chmod 600`). It holds everybody's password hashes.
3. Look at the plan. It says how many entries and people the export has, and how old it is. Compare the numbers with what you know; the title of a backup's commit has the number of its entries.

   ```bash
   scripts/toolbox make identity-bring-up FROM=/workspace/config/secrets/runtime/directory.ldif ANSIBLE_CHECK=1
   ```

4. The same without `ANSIBLE_CHECK=1`. It asks for the word `export`, which always means that the directory comes from an export. If it asks for `directory`, it doesn't: `FROM` is missing. Don't type the word. It then does the same as for [a new directory](#a-new-directory), and at the end shows how many entries and people each server has.
5. The three service accounts have the passwords that are stored now. People have those from the export: whoever changed theirs since needs a new one.
6. Compare these numbers with the export's own, from step 3. Only when both servers have the same, delete the export from the key folder.

**It stopped?** Start it again in the same way, with `FROM`. If the entries were loaded already, the plan says "from an export, the one that `FROM` names", and the word is `export` again.

### Undo LDAP on a server that stays a DNS server

Run as root (Tier 3). Undo both servers, or the one left keeps trying to reach the other. BIND answers throughout.

**Switch it off.** This keeps everything, and the next LDAP converge turns it on again:

1. `systemctl disable --now grumpylab-ldap-backup.timer slapd`
2. `ufw status numbered`, then `ufw delete <number>` for each rule with the comment `LDAP (directory.yaml)`, the highest number first.

**Remove it** as well, only if LDAP is not coming back to this server:

1. Move `/var/lib/ldap/data.mdb` and `/var/backups/ldap` to a directory only root can read. They hold password hashes; delete them when nobody needs them.
2. `apt-get purge slapd ldap-utils`. It reports an error about the LDAP directory, because step 1 moved the data; that is harmless. Git and a few libraries stay.
3. Delete what the purge leaves:
   - `/etc/ldap` and `/var/backups/slapd-*`, which **hold the replication password**
   - `/var/lib/ldap`
   - `grumpylab-ldap-backup.service`, `grumpylab-ldap-backup.timer`, and `slapd.service.d` in `/etc/systemd/system`, then `systemctl daemon-reload`
   - `/usr/local/sbin/grumpylab-ldap-*`
   - the block `grumpyLab LDAP servers` in `/etc/hosts` and `/etc/cloud/templates/hosts.debian.tmpl`
   - the account: `deluser --system openldap`
4. Take the `ldap` role off the VM in `hosts/infra/infra-vms.yaml`, or the next LDAP converge installs it again.

Afterwards run `make validate SERVICE=dns`.

## 5. Certificates

Let's Encrypt signs them, through the [`cert_get_put`](https://github.com/grumpyLab/grumpyLab-ansible-cert_get_put) collection, with a DNS challenge at Cloudflare ([specification](../specifications/technical-specification.md#certificates)).

1. **Converge LDAP first.** The `openldap` group and a running slapd must exist.
2. **Add the LDAP entries to the installation's certificate list,** `cert_get_put_certificates` in `metadata/config/private/certificates.yaml`. The names must equal the VM's own name plus `tls_service_names` in `directory.yaml`:

   ```yaml
   - name: infra01-ldap           # and the same for infra02
     names:
       - infra01.lab.example.net
       - ldap<NN>.lab.example.net   # one line for each of tls_service_names
     renew_before_days: 20        # earlier than tls_min_days, so validation fails only when renewal did
     targets:
       - hosts: [infra01]
         files:
           - {content: fullchain, path: /etc/ldap/tls/server.crt}
           - {content: key, path: /etc/ldap/tls/server.key, group: openldap, mode: "0640"}
         services:
           - {name: slapd, action: restart}
         tls_check: {port: 636}
   ```

Steps 3 and 4 are the get host's path. Before a get host issues, or when it is lost, issue and install them from the toolbox instead, one server at a time: [Issue certificates from the toolbox](issue-bootstrap-certificates.md).

3. **Get them (Tier 3), on the get host,** the one host in the inventory group `cert_get`. Once, before the first request: the provider's token is stored as `CERT_GET_PUT_DNS_TOKEN` ([steps](./manage-secrets.md)). The get host's converge (`make podman-converge`) writes it to the host's credentials file, so a rebuilt get host has it with no hand step. The first command only shows what would be requested, and needs no token; the second writes the token again, requests what is due, writes live DNS records for the challenge, and sets up the renewal timer:

   ```bash
   scripts/toolbox make certificates-get ANSIBLE_CHECK=1
   scripts/toolbox make certificates-get
   ```

4. **Install on one server at a time (Tier 3).** slapd restarts for about a second. `cert_get_put` puts the old files back if slapd doesn't start or doesn't send the new certificate. Preview, then the first server, and the second only once the first serves its new certificate:

   ```bash
   scripts/toolbox make certificates-put CERTIFICATES_ONLY=infra01-ldap ANSIBLE_CHECK=1
   scripts/toolbox make certificates-put CERTIFICATES_ONLY=infra01-ldap
   scripts/toolbox make certificates-put CERTIFICATES_ONLY=infra02-ldap
   ```

5. **Check.** `make certificates-check` and `make validate SERVICE=identity` pass. From then on the get host's timer renews, and `make certificates-put` installs what it renewed.

To try a change first, an agent runs it on sandbox guests ([specification](../specifications/technical-specification.md#ldap-servers)).
