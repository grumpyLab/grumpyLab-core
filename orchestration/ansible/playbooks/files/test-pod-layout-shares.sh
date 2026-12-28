#!/bin/bash
# What test-pod-layout-shares.yml looks at on the guest, after the first converge with shares.
set -uo pipefail
ok() { echo "ok: $1"; }
fail() { echo "FAILED: $1" >&2; exit 1; }
base() { python3 -c 'import json, sys; print(json.load(open("/etc/grumpylab/pod-layout.json"))["folders"][sys.argv[1]])' "$1"; }
layout=/usr/local/sbin/pod-layout local=$(base local) pods=$(base pods) scratch=$(base scratch)

[[ $(findmnt -no FSTYPE $pods) == nfs && $(findmnt -no FSTYPE $scratch) == nfs ]] && ok "both shares are mounted" || fail "mounts"
[[ $(cat $pods/watch/holder) == "$(hostname -s)" || $(cat $pods/watch/holder) == "$(python3 -c 'import json; print(json.load(open("/etc/grumpylab/pod-layout.json"))["host"])')" ]] && ok "the note names this host" || fail "the note: $(cat $pods/watch/holder)"
[[ $(stat -c '%u:%g %a' /srv/pods/watch /srv/pods/watch/export) == $'70511:70511 711\n70511:70511 700' ]] && ok "the folder and export/ are the service's" || fail "owners on the share"
[[ ! -e /srv/pods/job ]] && ok "the container that runs as root has nothing on the share" || fail "the job has a folder"
[[ $($layout status) != *"NO COPY"* ]] && ok "status no longer names a missing copy" || fail "status"
$layout export-ready watch && ok "a copy may be written now" || fail "export-ready"
setpriv --reuid 70511 --regid 70511 --clear-groups cp $local/watch/data/results $pods/watch/export/results && ok "and the service's account can write it" || fail "the copy"
grep -q "a result without a share" $local/watch/data/results && ok "the data stayed where it was" || fail "data"
[[ $($layout may-start watch) == *"the note names this host"* ]] && ok "from now on the note decides" || fail "$($layout may-start watch)"
[[ $($layout may-start job) == *"it has no note"* ]] && ok "for the container that runs as root the entry still does" || fail "the job's start"
systemctl restart watch.service && sleep 2 && systemctl is-active -q watch.service && ok "the service starts with it" || fail "the restart"
[[ -z $($layout folders) ]] && ok "a second converge makes nothing" || fail "a second converge"
echo another-host > /tmp/note && setpriv --reuid 70511 --regid 70511 --clear-groups cp /tmp/note $pods/watch/holder
$layout may-start watch >/dev/null && fail "it starts although the note names another host" || ok "with a note for another host it doesn't start"

# Local is what the file system says, whatever the path says: the share once more, over a local part and as a base folder.
install -d /mnt/nas && mount -t nfs -o vers=3,nolock 127.0.0.1:/srv/scratch /mnt/nas
[[ $($layout disk /mnt/nas/pods 2>&1) == *"it is on nfs"* ]] && ok "a base folder on network storage is refused" || fail "$($layout disk /mnt/nas/pods 2>&1)"
ln --symbolic --force --no-dereference /mnt/nas /srv/link
[[ $($layout disk /srv/link/pods 2>&1) == *"leads to /mnt/nas/pods"* ]] && ok "and so is a link to one" || fail "$($layout disk /srv/link/pods 2>&1)"
mount --bind /mnt/nas "$local/job/secrets"
[[ $($layout may-start job) == *"$local/job/secrets has to be on a disk of this host, and is on nfs"* ]] && ok "a service whose secrets are on network storage doesn't start" || fail "$($layout may-start job)"
umount "$local/job/secrets" /mnt/nas
$layout may-start job >/dev/null && ok "and starts again without that mount" || fail "$($layout may-start job)"
