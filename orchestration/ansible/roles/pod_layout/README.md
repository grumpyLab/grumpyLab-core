# pod_layout

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2026-12-29

Sets up the [pod layout](../../../../docs/specifications/technical-specification.md#the-pod-layout) on a Podman host: the two shares, each service's folders, and the check before each start. `make podman-converge` runs it on the hosts in `podman_hosts` once `podman/services.yaml` has a share or a service.

## What it does

- **Mounts** `/vol/pods` and `/vol/scratch`, each by a systemd unit that waits for the storage (`hard`) and keeps file locks on the host.
- **Looks before its first change,** also in a preview, and stops with the reason:
  - whether each share that isn't mounted can be mounted and read. It mounts the share only to read and for this look alone, in a mount namespace of its own, so nothing is left however the look ends. A share that is mounted already isn't asked, so storage that is silent for a moment stops no converge;
  - whether the kept share has files of a service that this host ran without it. Nobody knows whose they are, so it names the folder. Move that away, and converge again;
  - whether the account of each service that is new to a share can write there. It makes a small file (`.try.HOST.…`), reads it, and deletes it. A preview doesn't, and says so;
  - whether files are left when a part gets another place, because the share goes or its entry says `local` now. Nothing moves them: set the entry back, or stop the service and bring them over. The refusal names the owner and the mode of both folders: on the host's disk the service's own folder stays root's;
  - whether something that runs needs a share that the configuration names no more: systemd would stop it with the mount. Without that the share is unmounted, and its unit goes.
- **Makes each service's folders** with the owners and modes of the layout. On a share it works as the service's account, because root has no rights there. It never makes anything below a share that isn't mounted, and never takes over a folder that belongs to somebody else.
- **Gives `tmp/` a limit:** it is a file system of its own, in a file of the size `tmp_max_gb`. Its content may be lost at any time.
- **Has each container ask before it starts:** `pod-layout may-start SERVICE`, as `ExecCondition=` of its unit. A refusal is no failure; the unit stays inactive, and its log says why.
- **Tries again** (`pod-layout-try-again.timer`), one minute after a start of the host and then every ten minutes, or as `podman_pod_try_again_seconds` says: the mounts, and each service that was refused, whose start failed because a mount did, or that hasn't run since the machine started. What somebody stopped by hand stays stopped. To keep one stopped that was refused, mask its unit.

## The settings

```yaml
podman_pod_folders:            # only where they aren't these, the default ones; the same on every Podman host
  pods: /vol/pods
  scratch: /vol/scratch
  local: /local/pods           # on a disk of the host
podman_pod_try_again_seconds: 600   # how often a host tries again after a failure of the storage; 60 to 3600, this is the default
podman_pod_shares:
  pods: {server: nas.lab.example.net, export: /volume1/pods}         # kept; in the storage's own backup
  scratch: {server: nas.lab.example.net, export: /volume2/scratch, max_gb: 300}   # can be lost, no backup; its size, and its quota where the volume can have one
podman_pod_services:
  - name: demo                  # its folders' name, and its unit's unless `unit` names another
    host: app01                 # as in the inventory
    dns_name: demo.lab.example.net
    uid: 70501                  # 70500 to 70999, never used twice
    parts: [config, data, cache, tmp]
    local:                      # only what can't be on the share, with the reason
      data: {reason: cannot-run-from-nas, proof: https://example.org/why}
    cache_max_gb: 20            # the program's own limit; all of them together fit into scratch's max_gb
    tmp_max_gb: 2
    database: {part: data, copied_with: sqlite3 .backup}   # one that has to be kept; it needs export/ for the copy
    own_address: {address: 192.0.2.99, reason: something-points-to-the-number}   # only with one of the reasons below
podman_pod_numbers_gone: [70502]   # numbers of services that are gone; none is used again
podman_home_folders: [/home]  # folders that hold homes, for the search for containers of other accounts; this is the default
```

**Another base folder** is for a new installation. A host that has files of a service in the old one refuses it and names both; nothing moves them. The local one has to be on a disk of the host: the converge and each start look at the file system, and a link counts where it leads.

Without `own_address` the service's name is a CNAME to its host, and `make config-check` compares both with the zones. The reasons for an address of its own: `something-points-to-the-number`, `a-firewall-rule-for-it-alone`, `the-same-port-as-another`.

**The checks.** `make config-check` refuses a wrong entry, and names each setting that still says itself where a container's file lies. `make check` reads every quadlet of the core, and `make validate SERVICE=podman` every container of root's Podman on the host, also one that somebody started by hand: a file outside the layout, or a volume of Podman's own, fails. So does an option that the check doesn't know. A link counts where it leads. A container of another account than root's fails too; `podman_home_folders` names the folders with the homes of the directory's accounts, where those aren't in `/home`. Places from before the layout are a list in [`container_files.py`](../../playbooks/filter_plugins/container_files.py), each with its ticket; they are only named.

`twice_is_harmless: true` lets a service with local parts only start without the storage, whatever its name says.

**Before the first data that can't be made again** lies on `/vol/pods`, its share is in the storage's own backup. The role can't see that: whoever adds such a service confirms it in the pull request.

**A host without shares** (`podman_pod_shares` empty) has services whose parts are all local. They have no note: the entry's `host` alone decides who runs one. When `host` changes, converge the old host first; it stops the service there and takes its units away. The new host refuses while another one still has the service or doesn't answer. If the old machine is dead and you have made sure that it is off: `-e pod_layout_host_is_off=demo@app02`. When the shares come, the first converge writes the notes.

**A container that runs as root** has an entry like this, with local parts only, and never a note:

```yaml
  - name: job
    host: app01
    runs_as_root: its image can't run otherwise   # the reason, in place of uid and dns_name
    parts: [config, secrets]
    started_by: timer                            # nothing else starts it
    makes_secrets: it makes private keys         # it may write in secrets/store/, and only there
```

`host_files: {/etc/ssl/certs: it checks other certificates}` lets any service read a folder of the host. A folder where keys or other secrets lie is refused, and so is one above it; `make validate SERVICE=podman` also looks for private keys in it, and fails when it finds one or can't read everything there. A link that leads nowhere is no reason to fail.

## Moving an installation in

For a service that had its files elsewhere (`pod_layout_moves`), its converge changes nothing and stops until they have moved:

| Command (Tier 3; first with `ANSIBLE_CHECK=1`) | What it does |
|---|---|
| `make pod-move-in SERVICE=demo` | copies the files beside the new place, compares every one, gives them their names last, looks once more that nobody used or wrote the old ones, and closes those to all but root. Then converge the service: that starts it |
| `make pod-move-back SERVICE=demo` | brings today's files back, with the owners, modes, quadlet, and the account's home and number that were noted, and starts it there. Settings that its converge writes (`settings: true`) are the old ones again, because they belong to the old unit |
| `make pod-remove-old SERVICE=demo` | after a clean `make validate SERVICE=podman`: deletes the old files and what a move put aside. It refuses while anything names or mounts the old place or a folder above it, and until the new place is proven: a service runs there, a job has ended well since the move. A file that it doesn't know, or that has changed since the move, stays and is named |

**Cut off or ended by an error,** each of them is run again and finishes. A way back that isn't whole stops every converge of the service, and only `pod-move-back` goes on.

**Nothing starts from the old place** after a move, whoever asks: a restart of the host, a timer, a person. Until the service's converge has written its new unit, `pod-layout may-start` refuses and names that converge, and the timer doesn't try again. It refuses too while files are being moved, and after a way back that was cut off. Before a move, after one that failed, and after a whole way back the old place counts, and the service starts there.

**The playbook runner** has no entry, because it runs on several hosts. Its role describes its move in `/etc/grumpylab/pod-moves/playbook-runner.json`, in the form of the settings here. `modes: kept` on a folder keeps its files executable, as a Git checkout needs, and `fetched` says that its content can be fetched again. `pause` names how its own program lets nothing start, and `programs` those that know the old place, which the way back brings back.

**When the new place is gone** after a move, nothing starts, and the converge and `pod-move-back` say so. While the old files are still there, `make pod-move-in SERVICE=demo` takes them once more, as they were at the move; what the service wrote since then isn't in them. Once they are deleted, only a backup or the copy in `export/` helps. An empty place counts as gone too. Only a mail queue may be empty (`used_up` in the settings), and the same command only makes that one anew: its old mail would be sent twice. **`pod-remove-old` deletes nothing** while a place is empty or gone, or when it isn't the folder that the move made; then somebody compares the two and deletes the old one by hand. It refuses too when single files are gone or without content, and names them, as `make validate SERVICE=podman` does. Where the service has deleted one rightly, a person names it: `make pod-remove-old SERVICE=demo WITHOUT='data/old.log'`. Each name is exactly one that the refusal gave, a file or a folder that is gone whole; the folder around it doesn't do. What goes missing later is asked about anew, and the run prints what it goes without. For the playbook runner's checkouts nobody asks (`fetched`): Git changes their files with every update.

**A number that somebody else has.** With the move a service's account gets the number of its entry, and its old one is free. Both ways ask first who has the number that they need, in the preview too, and refuse before anything moves.
- **On the way in** another account has the entry's number: choose another number in the entry, or give that account another one.
- **On the way back** the distribution has given the old number to a new account, which the message names. The service runs on in the new place, and nothing was changed. If it has to go back, that account needs another number first: stop what runs as it, `usermod --uid <free number> <account>`, and for its group `groupmod --gid`; then give it its files outside its home again, which `find / -xdev -uid <old number>` lists. Then try the way back once more.

**A proof of its own:** with `proof: {is: the first renewal is installed, new_file_in: "secrets/store/*/archive"}` in its move, the old files stay until `pod-layout-move proven SERVICE` has noted it on the host. That refuses until the service has made a new file there, in a folder that had files before the move: the renewal of a moved certificate counts, and the first certificate for a new name doesn't. With `--check` it only says whether there is one.

**It refuses** a link in the way to the old place, a link inside with a full path to it or one that leads out of the folder, a socket, and a part that belongs on network storage. Files that end in `.env` in `secrets/` become root's alone (`0600`).

A job that is running is never stopped: the command refuses, and leaves everything as it was. What is needed for the way back is in `/var/lib/grumpylab-pods/moved/`, for root alone.

## Starting a job once

`make pod-run-job SERVICE=demo` (Tier 3; first with `ANSIBLE_CHECK=1`) starts a job whose entry says `started_by: timer`, waits up to an hour for its end, and shows the log of this run. It ends with an error when the job did, or when the pod layout refused it.

It doesn't start a job that runs already or whose unit is masked, nor one whose files are being moved, or have moved while its unit still names the old place. With the timer off it stops too, because somebody may have stopped it on purpose. `TIMER_IS_OFF=1` starts it once all the same, and leaves the timer off.

## On the host

| Command | What it does |
|---|---|
| `sudo pod-layout status` | what it finds for each service, and why one is refused |
| `sudo pod-layout export-ready SERVICE` | for the job that writes a copy to `export/`: ends with an error and says `NO COPY` when the share isn't there or the service belongs to another host |
| `sudo pod-layout put SERVICE config/NAME` | for the converge of a service with its settings on the share: writes this one file from standard input as the service's account, with `--check` only says whether it would. It refuses while the share doesn't answer or the note names another host |
| `sudo pod-layout drop SERVICE` | deletes the folders of a stopped service and its note, only for one with nothing but `config/` and `cache/` on the shares. `--check` says which. It deletes nothing when something is mounted in them, a link is in place of a part, or a file there is no part of the service. A run that was cut off is finished by another one; the converge names both ways then, `drop` to finish it and `take` to keep the service. Where the service's account may not remove a folder, that stays, empty and with its note |
| `sudo pod-layout take SERVICE` | writes a note that is missing or empty, for this host. It never writes over one that names a host, nor into a folder that may be somebody else's. With `--empty` also the service's folder, when that is gone |

**A note that is missing:** the role writes a service's folder and its note in one step, the first time only. A folder without a note is therefore one that lost it. A service with files on the storage doesn't start, and the note isn't written again by itself: another host may be running the service. Look there first. If none does, run `take` on the host that shall run it. An empty note is the same case, and is called empty.

**A folder that was there before:** this host ran the service while there was no share, and the share has a folder of it without a note for this host. Nobody knows whose files these are, so `take` refuses, as the converge does. Look whose they are; if they are nobody's any more, rename the folder on the storage server and converge.

**To test a missing note,** delete it on the storage server or write another one over it; never move it aside there. A host may still show a file for up to a minute that exists somewhere else on the server ([rehearsal](../../playbooks/test-pod-layout-storage.yml)).

**A note that can't be read:** in the share's folder on the storage server, look at the owner and the rights of `SERVICE/` and `SERVICE/holder`, and whether another host runs the service. Nothing is written over it.

**No folder, and no record of one on this host:** that is a new service, or a host that was rebuilt, or one whose service went to another host. Only the first one is right to converge: the converge makes empty folders and a note for this host.

A service that needs nothing from the storage still starts without its note, by the same rules as when the storage is down. `status`, its log, and every converge name the missing note until somebody has looked.

**A folder that is gone:** when this host had the service on the share and its folder isn't there any more, that is no first time. The share may be mounted from a wrong or an empty folder, and new folders would let the service start without its files. So the role makes nothing and says so. With the right share mounted, everything goes on by itself. Only if the files are really lost or not needed, `take SERVICE --empty` begins anew, and the next converge makes the rest.
