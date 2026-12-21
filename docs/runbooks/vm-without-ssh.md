# Reach a VM Without SSH

**Kind:** runbook  
**Audience:** Operators  
**Last updated:** 2026-12-20  
**Status:** Proven 2026-12-13 on a Debian 13 sandbox guest with the base, through the Proxmox API ([what was tested](#what-was-tested)). Not used on a real node yet  
**Scope:** Getting root on a VM when its SSH or network doesn't work. VMs have no account or password for this

Everything here runs as `root` on the VM's Proxmox node, or in the node's web interface with the same rights. On a production VM each command is Tier 3.

**A VM without data of its own is rebuilt instead,** unless the cause has to be found first. In the commands, `<VMID>` is the broken VM and `<RESCUE>` another VM on the same node.

## 1. The guest agent

Works while the VM runs and its agent answers, also without SSH and without the VM's network:

```bash
qm guest exec <VMID> -- /bin/bash -c 'systemctl status ssh --no-pager; ip -br addr'
```

The answer holds the exit code and the output. Each call is one command as `root`; there is no shell that stays open.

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

**Works only on a VM that has had the base since its boot menu waits.** Cloud images start the system at once and ignore the keyboard: Debian's sets `GRUB_TIMEOUT=0`, Ubuntu's hides the menu. The [base](../technical-specification.md#base-configuration) makes the menu of every VM wait 3 seconds. A VM built before that waits only after its next base converge.

With the menu waiting it works, and needs nothing that runs in the VM:

1. Open the VM's console in the node's web interface, and restart the VM.
2. At the menu press `e`. Go down to the line that starts with `linux`, press `End`, and add a space and `rw init=/bin/bash`. Press `Ctrl-x`.
3. The root shell opens on the **serial** console, because that is the image's last `console=` setting: `qm terminal <VMID>` on the node. The menu itself takes keys only from the web console. To have the shell there too, also add `console=tty0` at the end (not tested).
4. Repair, run `sync`, then restart the VM from the node with `qm reset <VMID>`. The changed line applies to one start only.

## What was tested

On one guest, in this order:

| Way | Situation | Result |
|---|---|---|
| Guest agent | SSH stopped, network interface down | `root`, and both were brought back |
| Boot line, image as built | SSH and guest agent disabled | **Failed** in four starts of four, with no key, `Esc`, `e` and `Shift` pressed all the way through |
| Disk on another VM | The same guest, now locked out | Disk read and changed |
| Boot line, menu waits 3 seconds | The same guest, still locked out | Root shell; SSH and the guest agent were enabled again, and worked after the restart |

Not tested: the boot line on Rocky and Ubuntu, LVM storage, and the `qm` commands themselves. The test used the API calls behind them. On Rocky and Ubuntu guests only the base's change was tested: their generated menus wait 3 seconds (Ubuntu also after a failed start), a second converge changes nothing, and they restart normally.
