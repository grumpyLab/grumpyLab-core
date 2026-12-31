# `sshd` role

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-31

Writes sshd's settings into one file that sshd reads first, `/etc/ssh/sshd_config.d/00-grumpylab.conf`, and root's listed keys into `/etc/ssh/authorized_keys.d/root`. Part of the [base](../../../../docs/specifications/technical-specification.md#base-configuration). The rules are in the [access specification](../../../../docs/specifications/access-specification.md#ssh-settings).

```yaml
# metadata/config/private/sshd.yaml
sshd:
  all: {PermitRootLogin: prohibit-password, PasswordAuthentication: no, KbdInteractiveAuthentication: no}
  groups:
    proxmox: {PermitRootLogin: null, PasswordAuthentication: null, KbdInteractiveAuthentication: null}  # the host's own
root_keys:
  - name: bastion01              # the host that holds the private half
    public_key: ssh-ed25519 AAAA...
    addresses: [192.0.2.47]      # as the hosts see it
    hosts: [managed_linux]
```

A change goes like this:

1. The host keeps its old files, and a timer there puts them back after 10 minutes.
2. The new files are written. When sshd refuses them, or wouldn't do what they say, the old ones go back at once and the run stops.
3. sshd takes them in, the run logs in anew, and only then the timer is stopped.

- **A run that was killed** needs nothing: the host goes back by itself, or the next run does it first.
- **Restarted within these minutes,** the host has the new files and no timer. The next run puts the old ones back first and starts again. If nobody gets in, [the console](../../../../docs/runbooks/vm-without-ssh.md) is left.
- **A listed key is refused:** `journalctl -u ssh -u sshd` on the host shows the address that it came from.
- **A key in root's own `authorized_keys`** goes on working from everywhere, also when it is listed too.
