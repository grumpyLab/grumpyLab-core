# Move a VM to Another Node

**Kind:** runbook  
**Audience:** Operator  
**Last updated:** 2027-01-01  
**Status:** Written from the rules and from Proxmox's commands, not tried yet  
**Scope:** Moving one VM between two standalone Proxmox nodes by backup and restore, while it is off. There is no tool and no tag for it: this list is worked through by hand

**Each move is approved by the operator,** as an exact list of commands for one VM (Tier 3, a [grant](../specifications/access-specification.md#grants)). Everything here runs as `root` on the nodes. The VM is off from step 2 until step 4.

**A VM that Terraform built isn't moved this way.** With another node in its entry, Terraform would delete the VM and build an empty one. Build it anew on the other node instead ([steps](vm-template-workflow.md)), and bring its data back.

The example moves `infra01`, number `1053`, from `node02` to `node03`. The nodes share the storage `nfs-nas01-vms`.

## 1. Before

- [ ] The number is free on the new node: `qm status 1053` on `node03` says that there is no such VM.
- [ ] The new node has the memory and the disk space: `free -m` and `pvesm status`. The shared storage has room for one more archive.
- [ ] The new node has every bridge that the VM uses, on the same networks: `qm config 1053 | grep ^net` on the old node, `ip -br link` on the new one.
- [ ] The new node's processor can run the VM's system. Its [`cpu_level`](../specifications/data-specification.md) is not lower, or the system works with the lower one.
- [ ] Nothing of the VM stays behind. No USB or PCI device of the old node is passed to it, and no disk is left out of backups: `qm config 1053 | grep -E '^(usb|hostpci)|backup=0'` prints nothing.
- [ ] The VM has no snapshot that is still needed (`qm listsnapshot 1053`). A backup doesn't hold them.
- [ ] You know what the VM does when it is well, so that you can tell in step 4.

Don't paste a VM's whole configuration into a ticket: its notes can hold anything.

## 2. Back it up, switched off (old node)

1. Note whether it starts with the node, then turn that off. From here on the old copy must not start by itself:

   ```bash
   qm config 1053 | grep ^onboot
   qm set 1053 --onboot 0
   ```

2. Shut it down, and see that it is off:

   ```bash
   qm shutdown 1053 --timeout 180
   qm status 1053
   ```

3. Back it up. `--remove 0` keeps the older archives, and `--protected 1` keeps the weekly job from deleting this one:

   ```bash
   vzdump 1053 --storage nfs-nas01-vms --mode stop --compress zstd --remove 0 --protected 1
   ```

   Meanwhile the VM can show as running, because its disks are read; it isn't started. The last lines name the archive and say that the job finished successfully. If they don't, start the VM again, turn its start with the node on again, and stop here.

## 3. Restore it (new node)

Use the archive's name from step 2, and the storage that the VM's disks go to:

```bash
qmrestore /mnt/pve/nfs-nas01-vms/dump/<archive> 1053 --storage local-lvm
```

If the VM was in a pool, add `--pool <name>`. The copy keeps its network cards' addresses, its IP address, and its SSH host key, so nothing has to be pinned again. **That is also why the two must never run at the same time.**

## 4. Start the new one

1. On the old node, `qm status 1053` says `stopped`.
2. On the new node:

   ```bash
   qm start 1053
   ```

3. Check what the VM does, not only that it answers. Where its service has a check (`make validate SERVICE=<name>`), run it.
4. If it is well and the old one started with its node:

   ```bash
   qm set 1053 --onboot 1
   ```

**The way back.** What was written on the new one is lost then. In this order:

1. On the new node, turn its start with the node off **first**. Otherwise two copies with the same addresses run after the node's next restart:

   ```bash
   qm set 1053 --onboot 0
   ```

2. Still on the new node, shut it down. Go on only when it says `stopped`:

   ```bash
   qm shutdown 1053 --timeout 180
   qm status 1053
   ```

3. On the old node, start the old one:

   ```bash
   qm start 1053
   ```

4. Only if the old one started with its node before (step 2, the first command), turn that on again there:

   ```bash
   qm set 1053 --onboot 1
   ```

## 5. Afterwards

- [ ] The VM's entry in the configuration names the new node, in a pull request.
- [ ] Its backup job: on the new node, and off the old one. The old copy is under `not_permanent` with its reason, for example "stopped copy of infra01, which moved to node03; never start it" ([steps](vm-template-workflow.md#phase-5-add-the-vm-to-its-nodes-backup-job)).
- [ ] **The old copy is never started again.** It has the same addresses as the new one, and its data is old. It stays off until it is removed.
- [ ] Once the new node's job has made a backup, the operator approves the removal: the old copy, its `not_permanent` entry, and the archive from step 2. Before removing the copy, `qm status 1053` on the **old** node says `stopped` and on the new one `running`.
- [ ] **When the old copy is destroyed, the option to delete disks that its settings don't name stays off:** "Destroy unreferenced disks owned by guest" in the web page, `--destroy-unreferenced-disks 0` with `qm destroy`. Both copies can have disks under the number 1053 on the shared storage, and the option would take the new one's too.

Written by: Coordinator
