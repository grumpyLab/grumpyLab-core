# `synology` role

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2027-01-01

> See [`README.md`](../../../../README.md) for the documentation hub, [`../README.md`](../README.md) for the role collection overview, and [`../../README.md`](../../README.md) for Ansible guidance.

## Purpose

For a Synology NAS (`nas01` in the [example lab](../../../../docs/example-lab.yaml)): checks its NFS exports against the configuration, and makes the shares that it lacks.

## The check

`make validate SERVICE=nfs` (`tasks/main.yml`) changes nothing and needs no Python on the NAS. Its login needs `sudo` without a password, unless it is root, because DSM lets only root read the table. It

- reads `/etc/exports` with `raw`, as root
- compares it with `synology_nfs_exports` and `synology_shares`, both ways: a path or client that is missing fails, and so does one too many, for example a host that is gone but still allowed. It names every difference
- fails on a line that it can't read, instead of passing over it, and names its number and path
- compares what each client may do, where the list says it (below), and names the share, the client, and the difference in words
- shows paths, clients, line numbers, and those differences, never the options of an entry as they stand
- confirms required client hosts and trusted CIDRs are still authorized somewhere
- compares the NFS service itself with `nfs_service`, and the version of DSM with `dsm.version`, where the configuration has them (below)

An entry says what its clients may do in the words of `synology_shares`, once for the whole share. A client that differs says only what differs:

```yaml
synology_nfs_exports:
  - path: /volume1/vms
    access: rw             # or ro
    root_is: root          # what root becomes: guest, admin, or root when it keeps its rights
    confirms_early: false  # true when a write is confirmed before it is stored
    clients:
      - node01.lab.example.net
      - {client: bastion01.lab.example.net, access: ro, root_is: guest}
```

A path is listed once: `make config-check` and the check refuse a second entry for it. What an entry doesn't say isn't compared, and the check names that entry, also when it fails. There is no word for an export that turns everybody into guest or admin, not only root: leave `root_is` out there, or the check names it as a difference. `make config-check` refuses a value that isn't one of these. Other options, such as `crossmnt` and `insecure`, aren't compared.

**The service and the version,** both optional, in the same file:

```yaml
nfs_service:
  enabled: true
  versions: [3]              # of 2, 3, and 4; a 4.1 or 4.2 isn't compared
  read_packet_bytes: 16384   # the largest packet
  write_packet_bytes: 16384
dsm:
  version: 7.4.0-12345 Update 3   # as DSM shows it
```

- **A difference in `nfs_service` fails,** and is named. What it doesn't say isn't compared, and the check names that. DSM is asked as root (`SYNO.Core.FileServ.NFS`, method `get`), and the versions are in `/proc/fs/nfsd/versions`.
- **Another version of DSM is only named,** because an update is normal: correct the record then. The check fails when the version isn't in `synology_dsm_versions`, because `make storage-shares` refuses it too.

## Making shares

`make storage-shares SHARE=<name>|all`, Tier 3, first with `ANSIBLE_CHECK=1` (`tasks/shares.yml`). It needs a login with `sudo` without a password, or root, and Synology's package Python 3.9 (`ansible_python_interpreter`). An entry in `hosts/storage/nfs-server.yaml`:

```yaml
synology_shares:
  - name: scratch_01
    volume: /volume1
    quota_gb: 300          # optional, and only on Btrfs. Or no_quota: the reason why the volume can't have one, refused on Btrfs
    checksums: false       # only on Btrfs. It can't be changed once the share is there
    recycle_bin: false
    mode: "1777"           # of the top folder, set while it is empty
    nfs:                   # root_is: guest, admin, or root, which keeps root's rights
      - {client: 198.18.2.80/29, access: rw, root_is: guest}
```

- **The two shares of the pod layout** (`podman_pod_shares`) have no `nfs` in their entry. They are open to the `storage_address` of each host in the inventory group `podman_hosts` (`hosts/podman/hosts.yaml`), which reads and writes there, with root as guest and each write confirmed when it is stored. Each run brings their rules in line with that: it adds a new host, takes out one that is gone, and sets a changed rule right. `make config-check` refuses an entry with clients of its own, and a Podman host without a `storage_address`. The disposable share has `quota_gb`, the same as its `max_gb`, or `no_quota`.

  ```yaml
  - {name: scratch_01, volume: /volume1, no_quota: the volume is ext4, mode: "1777"}
  ```

  **Before a host is taken out,** its services are stopped and its shares unmounted: it loses what it still has mounted. Take it out of `podman_hosts` and out of `hosts/podman/hosts.yaml`, then run `make storage-shares`. While only one of the two lists has it, `make config-check` and the run refuse, so that a slip in one list closes the shares to nobody. Whether DSM restarts its NFS server when it saves rules is described nowhere; the run says what happened.
- **The preview** names each share, each rule, and each size, and how much room the volume has.
- **It makes only what is missing.** A share that is there is compared, and a difference ends the run with its name. It deletes no share and no file.
- **One thing wrong, and nothing is made:** a quota on a volume that can't have one, too little room, a folder of that name, or a difference in a described share.
- **It stops when DSM's own rules and the table in use differ,** for any share. DSM writes that table anew from its rules with each change, and more than the new share would change.
- **It never saves rules on any other share that has some,** because DSM saves all of a share's rules at once. Change those in DSM.
- **After every end that follows a first change it looks again,** also when a step failed: every other share has the settings and rules that it had, and the new one is as described. It says whether DSM restarted the NFS server within 20 seconds. NFS that ran before and is off now is an error.
- **When DSM doesn't answer that look,** the message says what is made and open already, and what to check by hand.
- **A run that broke off** is run again and goes on. What was there before the first change stays in `/var/lib/grumpylab-storage/before.json` on the NAS until such a look has ended well. So a run that was killed hides nothing: the next one compares with that, and changes nothing while something else is different. It names the share, the client, and its rule before and now. Put that right in DSM and run it again: the file then goes by itself. Delete the file only when somebody made that change on purpose.
- **Between the entry in the configuration and the run** `make validate SERVICE=nfs` fails, because it expects the new exports.

**DSM's functions** (`synowebapi`: `SYNO.Core.Share`, `SYNO.Core.FileServ.NFS.SharePrivilege`) are described in no document of Synology's, but [its own storage driver](https://github.com/SynologyOpenSource/synology-csi) uses them. An update of DSM may change them. So the run stops on a version that isn't in `synology_dsm_versions`, and on an answer in a form that it doesn't know. By hand in DSM it all works the same.

**Status:** tried against a stand-in only. The first run on a real NAS belongs in a quiet hour, with one share alone.
