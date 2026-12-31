# `root_keys` role

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-30

> See [`README.md`](../../../../README.md) for the documentation hub, [`../README.md`](../README.md) for the role collection overview, and [`../../README.md`](../../README.md) for Ansible guidance.

## Purpose

Installs root's public keys from the configuration's `root-keys.yaml`, each accepted from its own addresses only. The rules are in the [access specification](../../../../docs/specifications/access-specification.md#roots-own-keys). Part of the [base](../../../../docs/specifications/technical-specification.md#base-configuration).

```yaml
root_keys:
  - name: bastion01              # the host that holds the private half
    owner: the operator
    public_key: ssh-ed25519 AAAA...
    addresses: [192.0.2.47]      # as the hosts see it; one for each network that it comes from
    hosts: [managed_linux]
```

## What it does

- writes the keys to `/etc/ssh/authorized_keys.d/root`, exactly as listed, and has sshd read that file for the listed addresses, beside the ones that it reads for root already
- has sshd refuse a password for root, except on a Proxmox node. It refuses the password itself and leaves `PermitRootLogin` alone, so a stricter host stays as strict. Before that it says that the password stops, and which way in is left.
- decides only where root's way in is the same from every address. A `Match` block by address, port, host or group that sets anything about how root gets in, in any file that sshd reads, and one that can't be read for certain, is named with its file and line, and a person has to decide. The same goes for a host where a key alone lets nobody in and a password is taken (`PubkeyAuthentication no`, `AuthenticationMethods publickey,password`). The role then leaves sshd's settings as they are, what an earlier run wrote included, and the validation fails. Only the listed keys that are installed already follow the list: one that left it goes, a changed entry is changed, and an address that none of them needs any more is closed again. An added key waits for the decision, and so does an added address, unless another listed key here comes from it already. When that would leave no listed key that works, though the list still has one, it stops before it changes root's keys or sshd's settings, and says whether an entry has other addresses, or a key was replaced or withdrawn and the old one still works. For an old key that has to go at once the message names the way, and what it costs. A block for other users by name doesn't count
- opens root's login on a host that refuses it (`PermitRootLogin no` or `forced-commands-only`), but only for the listed addresses, and says so in one line. It asks sshd in each run what the host says without this role's settings, so a host that becomes stricter later stays so too. From those addresses, what the host has set beside the key files holds as well: `AuthorizedKeysCommand`, `TrustedUserCAKeys` and `HostbasedAuthentication`, which the line names, and Kerberos (`GSSAPIAuthentication`), which it doesn't
- says when sshd keeps root out with a listed key all the same, for example because `AllowUsers` doesn't name root. It changes nothing about that. On an agent host the rest of its converge does, and the message says so
- leaves root alone on an agent host when the base runs by itself, and names the command that handles root's keys there (`make agent-host-converge`)
- says before a change when it sees no way in over SSH for root afterwards. It asks sshd about one address that isn't listed
- changes both files or neither: when sshd refuses its settings, both go back, and nothing is reloaded. A run that was broken off is finished by the next one
- never changes root's own `authorized_keys`. It names each key there by its fingerprint, and warns when a listed one stands there too, open to more addresses
- checks the list as `make config-check` does, and names an entry's place and field, never a value
- does nothing, when the configuration has no such file. On a host with keys from an earlier run it stops then

`make ansible-validate-root-keys [BASE_LIMIT=app01]` compares each host with the list and changes nothing.

## When a listed key doesn't work

The converge can't see from where a host is reached, so it installs the key and says nothing about that. It doesn't look at `AllowGroups` and `DenyGroups` either. On the host, `journalctl -u ssh -u sshd` shows the address that a refused login came from. If the key's host has another address in that network, add it to the entry's `addresses`. If it is a gateway's, exempt the way from the address translation; never list the gateway.

## Taking a key away

Take the entry out, or write `root_keys: []` for none, and converge the base on every host. Until its next converge a host still accepts the key.

Rehearsal in the sandbox: [`test-root-keys.yml`](../../playbooks/test-root-keys.yml).
