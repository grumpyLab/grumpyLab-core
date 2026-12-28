# pod_layout

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-28

Sets up the [pod layout](../../../../docs/technical-specification.md#the-pod-layout) on a Podman host: the two shares, each service's folders, and the check before each start. `make podman-converge` runs it on the hosts in `podman_hosts` once `podman/services.yaml` names the shares.

## What it does

- **Mounts** `/vol/pods` and `/vol/scratch`, each by a systemd unit that waits for the storage (`hard`) and keeps file locks on the host.
- **Makes each service's folders** with the owners and modes of the layout. On a share it works as the service's account, because root has no rights there. It never makes anything below a share that isn't mounted, and never takes over a folder that belongs to somebody else.
- **Gives `tmp/` a limit:** it is a file system of its own, in a file of the size `tmp_max_gb`. Its content may be lost at any time.
- **Has each container ask before it starts:** `pod-layout may-start SERVICE`, as `ExecCondition=` of its unit. A refusal is no failure; the unit stays inactive, and its log says why.
- **Tries again every minute** (`pod-layout-try-again.timer`): the mounts, and each service that was refused, whose start failed because a mount did, or that hasn't run since the machine started. What somebody stopped by hand stays stopped. To keep one stopped that was refused, mask its unit.

## The settings

```yaml
podman_pod_shares:
  pods: {server: nas.lab.example.net, export: /volume1/pods}         # kept; in the storage's own backup
  scratch: {server: nas.lab.example.net, export: /volume2/scratch}   # can be lost; a quota, no backup
podman_pod_services:
  - name: demo                  # its folders' name, and its unit's unless `unit` names another
    host: app01                 # as in the inventory
    dns_name: demo.lab.example.net
    uid: 70501                  # 70500 to 70999, never used twice
    parts: [config, data, cache, tmp]
    local:                      # only what can't be on the share, with the reason
      data: {reason: cannot-run-from-nas, proof: https://example.org/why}
    cache_max_gb: 20            # the program's own limit; this role only wants it to be there
    tmp_max_gb: 2
    database: {part: data, copied_with: sqlite3 .backup}   # one that has to be kept; it needs export/ for the copy
    own_address: {address: 192.0.2.99, reason: something-points-to-the-number}   # only with one of the reasons below
podman_pod_numbers_gone: [70502]   # numbers of services that are gone; none is used again
```

Without `own_address` the service's name is a CNAME to its host, and `make config-check` compares both with the zones. The reasons for an address of its own: `something-points-to-the-number`, `a-firewall-rule-for-it-alone`, `the-same-port-as-another`.

**The checks.** `make config-check` refuses a wrong entry, and names each setting that still says itself where a container's file lies. `make check` reads every quadlet of the core, and `make podman-validate` every container of root's Podman on the host, also one that somebody started by hand: a file outside the layout, or a volume of Podman's own, fails. So does an option that the check doesn't know. A link counts where it leads. Containers under a person's own account aren't seen. Places from before the layout are a list in [`container_files.py`](../../playbooks/filter_plugins/container_files.py), each with its ticket; they are only named.

`twice_is_harmless: true` lets a service with local parts only start without the storage, whatever its name says.

**Before the first data that can't be made again** lies on `/vol/pods`, its share is in the storage's own backup. The role can't see that: whoever adds such a service confirms it in the pull request.

## On the host

| Command | What it does |
|---|---|
| `sudo pod-layout status` | what it finds for each service, and why one is refused |
| `sudo pod-layout export-ready SERVICE` | for the job that writes a copy to `export/`: ends with an error and says `NO COPY` when the share isn't there or the service belongs to another host |
| `sudo pod-layout take SERVICE` | writes a note that is missing, for this host. With `--empty` also the service's folder, when that is gone |

**A note that is missing:** the role writes a service's folder and its note in one step, the first time only. A folder without a note is therefore one that lost it. A service with files on the storage doesn't start, and the note isn't written again by itself: another host may be running the service. Look there first. If none does, run `take` on the host that shall run it.

A service that needs nothing from the storage still starts without its note, by the same rules as when the storage is down. `status`, its log and every converge name the missing note until somebody has looked.

**A folder that is gone:** when this host had the service on the share and its folder isn't there any more, that is no first time. The share may be mounted from a wrong or an empty folder, and new folders would let the service start without its files. So the role makes nothing and says so. With the right share mounted, everything goes on by itself. Only if the files are really lost or not needed, `take SERVICE --empty` begins anew, and the next converge makes the rest.
