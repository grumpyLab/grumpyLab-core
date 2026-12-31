# Respond to an Identity Server Outage

**Kind:** runbook  
**Audience:** Operator  
**Last updated:** 2026-12-31  
**Status:** Active runbook (not yet used in an outage; the recovery steps it links are tested in the agent sandbox)  
**Scope:** What stops when the LDAP servers can't be reached, how to get onto the hosts anyway, and the order in which to bring the directory back

Names here are examples: `dir-a.lab.example.net` and `dir-b.lab.example.net` are the two directory servers, `node01` their Proxmox node. Tiers are in the [access specification](../specifications/access-specification.md#access-tiers); building and restoring the servers is in the [LDAP runbook](converge-identity-server.md).

## What stops, and what keeps working

While one server answers, nothing stops; this runbook is for when neither does, or when the one left is wrong. What stops then, and what keeps working, is in the [technical specification](../specifications/technical-specification.md#ldap-servers). Every local account keeps working, so you can always log in to the hosts.

## 1. Find out what is down (Tier 1 and 2)

1. **From the toolbox:** `make validate SERVICE=identity`. It names what fails on each server: slapd, the certificate, LDAPS and StartTLS, replication (`contextCSN`), and the backup's age. It changes nothing.
2. **Logins:** `scripts/agent-login-check dir-a.lab.example.net`, and the same for `dir-b`. `PASS` means SSH and the local accounts work and the system logs are readable.
3. **With `agent-ro`**, read what the validation can't: `systemctl status slapd`, `journalctl -u slapd --since -1h`, and the disk and memory.

| What you see | Usually |
|---|---|
| The validation fails on one server only | That server; the other carries the load. Go to step 2. |
| Both fail on the certificate | It has expired: [renew it](converge-identity-server.md#5-certificates) before anything else |
| Both fail to connect, but slapd runs | The network or the firewall between clients and servers, not LDAP |
| `contextCSN` differs and stays different | Replication stopped; both may still answer, each with its own changes |
| A person's login on another host hangs after the key was accepted | Not LDAP: the storage server with their home is silent. The login goes on when the storage is back. Until then, use Ansible's login, or go [through the VM's node](vm-without-ssh.md) ([homes on a share](../specifications/technical-specification.md#ldap-clients)) |

## 2. Get onto a server that doesn't answer

- **SSH works:** log in with a local account, as above. A directory server never needs the directory for this.
- **SSH doesn't work:** go through its Proxmox node: the guest agent, or the disk on another VM ([runbook](vm-without-ssh.md)). Tier 3 on a production VM.
- **The VM is beyond repair:** rebuild it ([LDAP runbook, section 4](converge-identity-server.md#4-restore-or-rebuild)). It copies the directory back from the other server.

## 3. Bring the directory back, in this order (Tier 3)

1. **The server with the newest data first.** If both are down, start the one whose last backup or `contextCSN` is newer. Clients use it as soon as it answers.
2. **Then the other one,** which copies what it missed from the first. Restart it, or rebuild it if it is lost. Never restore it from its own backup while the first one runs: the first would send its newer entries back, or the restored one would send old ones.
3. **Entries lost or wrong on both:** go back to a backup on both servers, as the [LDAP runbook](converge-identity-server.md#4-restore-or-rebuild) describes. Every change since that backup is lost.
4. **Both servers lost with their backups:** only an off-server copy helps (the [LDAP runbook](converge-identity-server.md) requires one); without it, the directory has to be built again from what people still know.

## 4. Afterwards

1. `make validate SERVICE=identity` passes on both servers, including replication.
2. One login with a directory account works on a host that uses the directory.
3. In the incident's ticket, record:
   - what failed;
   - how long it lasted;
   - which steps were taken;
   - whether any changes were lost.
