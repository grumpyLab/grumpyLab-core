# Reach a VM Without SSH

**Kind:** runbook  
**Audience:** Operators  
**Last updated:** 2026-12-23  
**Status:** Proven on Debian 13, Rocky 9, and Ubuntu 24.04 sandbox guests with the base, through the Proxmox API ([what was tested](#what-was-tested)). Not used on a real node yet  
**Scope:** Getting root on a VM when its SSH or network doesn't work. VMs have no account or password for this

Everything here runs as `root` on the VM's Proxmox node, or in the node's web interface with the same rights. On a production VM each command is Tier 3.

**A VM without data of its own is rebuilt instead,** unless the cause has to be found first. In the commands, `<VMID>` is the broken VM and `<RESCUE>` another VM on the same node.

## 1. The guest agent

Works while the VM runs and its agent answers, also without SSH and without the VM's network:

```bash
qm guest exec <VMID> -- /bin/bash -c 'systemctl status ssh --no-pager; ip -br addr'
```

The answer holds the exit code and the output. Each call is one command as `root`; there is no shell that stays open. Reading a file with the agent's own `file-read` is blocked on a converged VM: use `cat` in such a command.

**Not on Rocky:** its agent runs no commands. Go on with the disk.

## 2. The disk on another VM

Works when the guest agent doesn't answer, whatever is wrong inside the VM. The VM is off meanwhile.

1. Stop the VM:

   ```bash
   qm shutdown <VMID> --timeout 60 --forceStop 1
   ```

2. Hand its disk to the rescue VM, which may be running:

   ```bash
   qm disk move <VMID> scsi0 --target-vmid <RESCUE> --target-disk scsi1
   ```

3. In the rescue VM, find the new disk with `lsblk`, mount its largest partition on `/mnt`, repair it, unmount it. **Both disks can have the same partition IDs,** because VMs from one template do, so mount by device name.
4. Stop the rescue VM. Proxmox refuses to move a disk away from a running VM. Then give the disk back and start the VM:

   ```bash
   qm disk move <RESCUE> scsi1 --target-vmid <VMID> --target-disk scsi0
   ```

Terraform sees a difference until the disk is back, so run no plan in between. A VM with `protection` on may refuse the move; that was not tested.

## 3. The console with a changed boot line

**Works only on a VM that has had the base since its boot menu waits.** Cloud images start the system at once and ignore the keyboard: Debian's sets `GRUB_TIMEOUT=0`, Ubuntu's hides the menu. The [base](../specifications/technical-specification.md#base-configuration) makes the menu of every VM wait 3 seconds. A VM built before that waits only after its next base converge.

With the menu waiting it works, and needs nothing that runs in the VM. Use two terminals on the node. The root shell opens on the VM's **serial** console, which `qm terminal <VMID>` shows.

**Restart the VM only by stopping and starting it,** here and after the repair:

```bash
qm shutdown <VMID> --timeout 60 --forceStop 1
qm start <VMID>
```

**Never use `qm reset` here.** It is like pulling the power while services may be writing. And a Rocky VM restarted by itself about 50 seconds after it, in the middle of the open root shell, most likely through its watchdog. After a stop and a start it didn't.

### Debian and Ubuntu

1. Stop and start the VM, and open the console at once: on Ubuntu `qm terminal <VMID>`, which shows the menu; on Debian the VM's console in the node's web interface.
2. At the menu press `e`. Go down to the line that starts with `linux`, press `End`, and add a space and `rw init=/bin/bash`. Press `Ctrl-x`.
3. Go on when `qm terminal` shows a root prompt, such as `root@(none):/#`.

### Rocky

Its menu is not drawn on the serial console, and takes keys only from the VM's keyboard. So send them from the node, without seeing the menu:

1. Stop the VM. Then start it and send the keys, all in one go:

   ```bash
   keys() { for key in "$@"; do qm sendkey <VMID> "$key"; done; }
   qm start <VMID>
   for try in $(seq 20); do keys x; sleep 0.3; done     # any key stops the countdown; x does nothing else
   keys e down down down end                            # the linux line is the fourth
   keys spc r w spc i n i t equal slash b i n slash b a s h ctrl-x
   ```

2. Open `qm terminal <VMID>`. **It worked** when a root prompt appears within about a minute, such as `bash-5.1#`; press Enter if the screen is empty.
3. **If a `login:` prompt appears instead,** the keys came too early or too late and the VM started normally. Nothing was changed: begin again with step 1.
4. **If nothing appears for two minutes,** the VM may still be at its menu. Begin again with step 1.

### In the shell

1. Repair. On Rocky, run `export SYSTEMD_OFFLINE=1` first: without it, `systemctl enable` and `unmask` fail with "Failed to connect to bus".
2. **On Rocky, run `touch /.autorelabel` before you leave,** if you changed or replaced any file. Files written in this shell have no SELinux label, and a service may not read such a file: with a repaired `sshd_config` without its label, SSH still refused every login. At the next start the VM labels all its files and then restarts once more by itself. On a small test VM a login worked within a few minutes; a VM with many files takes longer. Don't stop it meanwhile.
3. Run `sync`, then stop and start the VM as above. The changed line applies to one start only.
4. Log in by SSH before you close the console.

## What was tested

On one Debian 13 guest, in this order:

| Way | Situation | Result |
|---|---|---|
| Guest agent | SSH stopped, network interface down | `root`, and both were brought back |
| Boot line, image as built | SSH and guest agent disabled | **Failed** in four starts of four, with no key, `Esc`, `e`, and `Shift` pressed all the way through |
| Disk on another VM | The same guest, now locked out | Disk read and changed |
| Boot line, menu waits 3 seconds | The same guest, still locked out | Root shell; SSH and the guest agent were enabled again, and worked after the restart |

The boot line on Rocky 9 and Ubuntu 24.04 guests, 2026-12-23, each with the base applied twice (the second time with no change):

| Guest | Situation | Result |
|---|---|---|
| Rocky 9 | SSH and guest agent masked; SSH refused after a restart | Root shell; both enabled again, and working after the restart, with SELinux enforcing |
| Rocky 9 | A broken line in `sshd_config`; the file replaced in the shell, without a relabel | **SSH still refused** after the restart: the new file had no label |
| Rocky 9 | The same guest, with `touch /.autorelabel` before the next restart | Login by SSH works |
| Rocky 9 | The root shell held open for two minutes | After `qm reset` the VM restarted 52 seconds in. After a stop and a start it stayed |
| Ubuntu 24.04 | SSH and guest agent masked | Root shell; both enabled again, and working after the restart |

Not tested: the web console, the stop and start on Ubuntu (a reset was used), a whole edit typed in `qm terminal` on Ubuntu (only the `e` was), LVM storage, UEFI guests, and the `qm` commands themselves. The tests used the API calls behind them.
