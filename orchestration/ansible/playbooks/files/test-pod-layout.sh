#!/bin/bash
# What test-pod-layout.yml looks at on the guest, in four steps. Each line "ok:" is something that was seen.
set -uo pipefail
move=/usr/local/sbin/pod-layout-move
store=/local/pods/job/secrets/store/production

ok() { echo "ok: $1"; }
fail() { echo "FAILED: $1" >&2; exit 1; }
expect() { local what=$1; shift; "$@" >/dev/null 2>&1 && ok "$what" || fail "$what"; }
refuse() { local what=$1 words=$2 said; shift 2; said=$("$@" 2>&1) && fail "$what: it wasn't refused"; [[ "$said" == *"$words"* ]] && ok "$what" || fail "$what: $said"; }
sums() { (cd "$1" && find . -type f ! -name ran -print0 | sort -z | xargs -0 sha256sum; find . -type l -printf '%p %l\n' | sort); }
lines() { wc -l < "$1"; }
job_runs() { systemctl start job.service && [[ $(journalctl -u job.service --since "-20s" -o cat) == *"web has a certificate and a key: True not due"* ]]; }

case "$1" in
before)
    expect "the old installation runs beside the new layout" systemctl is-active watch.service
    [[ $("$move" needed job; echo $?) == *3 && $("$move" needed watch; echo $?) == *3 ]] && ok "both still need their move" || fail "needed"
    [[ $(stat -c '%U:%g %a' /local/pods/watch/config) == "root:70511 750" && $(stat -c '%u:%g %a' /local/pods/watch/data) == "70511:70511 700" ]] && ok "the parts have the layout's owners" || fail "owners"
    [[ ! -e /vol && ! -e /local/pods/watch/export ]] && ok "nothing was made on a share" || fail "a share"
    [[ $(/usr/local/sbin/pod-layout status) == *"watch: NO COPY of its database"* ]] && ok "status names the database without a copy" || fail "status"

    touch /var/lib/old-job/production/slow
    systemctl start --no-block job.service; sleep 2
    refuse "a running job is not stopped" "is running; wait" "$move" in job
    systemctl is-active -q job.service || [[ $(systemctl show -P ActiveState job.service) == activating ]] && ok "and it still runs" || fail "the job was stopped"
    systemctl is-active -q job.timer && ok "and its timer is on again" || fail "the timer"
    while [[ $(systemctl show -P ActiveState job.service) == activating ]]; do sleep 1; done
    rm /var/lib/old-job/production/slow
    podman run -d --rm --name by-a-playbook --network none -v /var/lib/old-job/production:/x docker.io/library/python:3.13-slim sleep 60 >/dev/null
    refuse "a container that somebody else started counts too" "by-a-playbook uses its files" "$move" in job
    podman kill by-a-playbook >/dev/null; sleep 2

    sums /var/lib/old-job/production > /run/store.sums
    [[ $("$move" in job --check) == *"would: copy"* && ! -e $store ]] && ok "a preview copies nothing" || fail "preview"
    "$move" in job || fail "the job's move"
    sums "$store" | diff -q /run/store.sums - >/dev/null && ok "the store is the same, its links too" || fail "the store differs"
    [[ $(stat -c '%u:%g %a' "$store/archive/web/privkey1.pem") == "0:0 600" && $(stat -c '%u:%g %a' /local/pods/job/secrets/credentials) == "0:0 600" ]] && ok "the key and the token are root's alone" || fail "modes"
    [[ $(stat -c %a /var/lib/old-job/production) == 700 && -e /var/lib/old-job/installed-elsewhere ]] && ok "the old store stays, and what isn't the job's is untouched" || fail "old store"

    before=$(lines /var/lib/old-watch/results)
    "$move" in watch || fail "the watcher's move"
    [[ $(lines /local/pods/watch/data/results) -ge $before && $(stat -c '%u' /local/pods/watch/data/results) == 70511 ]] && ok "the results are there, with the new number" || fail "results"
    [[ $(getent passwd watch | cut -d: -f6) == /local/pods/watch/data ]] && ok "the account's home follows" || fail "home"
    [[ $("$move" needed job; echo $?) == 0 && $("$move" needed watch; echo $?) == 0 ]] && ok "nothing needs a move any more" || fail "needed after"
    ;;
back)
    expect "the job runs in the new place and finds nothing due" job_runs
    [[ -s $store/ran ]] && ok "it can write in its store" || fail "the store is read-only"
    refuse "it can't write its token" "" podman run --rm --network none -v /local/pods/job/secrets/credentials:/t:ro docker.io/library/python:3.13-slim sh -c 'echo x > /t'
    sleep 3
    expect "the watcher runs in the new place" systemctl is-active watch.service
    grep -q "a result from before" /local/pods/watch/data/results && ok "with its results from before" || fail "old results"
    lost=$(lines /local/pods/watch/data/results)

    "$move" back watch || fail "the way back"
    sleep 3
    expect "back in the old place it runs again" systemctl is-active watch.service
    [[ $(lines /var/lib/old-watch/results) -gt $lost ]] && ok "with every result since the move, and new ones" || fail "results were lost on the way back"
    [[ $(stat -c '%U %a' /var/lib/old-watch) == "watch 750" ]] && ok "with its old number and mode" || fail "old owner"
    [[ $("$move" needed watch; echo $?) == *3 ]] && ok "the next converge stops until it moves again" || fail "needed after back"
    "$move" in watch || fail "the second move"
    ;;
remove)
    sleep 2
    podman run -d --rm --name old-user --network none -v /var/lib/old-watch:/x docker.io/library/python:3.13-slim sleep 60 >/dev/null
    refuse "nothing is deleted while a container uses the old place" "old-user still uses" "$move" remove watch
    podman kill old-user >/dev/null; sleep 2
    lines /local/pods/watch/data/results > /run/before-remove
    echo "whose?" > /var/lib/old-job/production/later
    [[ $("$move" remove job) == *"left, because it isn't known: /var/lib/old-job/production/later"* ]] && ok "an unknown file stays" || fail "unknown file"
    [[ ! -e /var/lib/old-job/production/archive && ! -e /etc/old-job && -e /var/lib/old-job/installed-elsewhere ]] && ok "the rest of the old store and the token are gone" || fail "old store after remove"
    "$move" remove watch || fail "remove"
    compgen -G "/var/lib/old-watch*" >/dev/null || compgen -G "/etc/old-watch*" >/dev/null && fail "something old is left" || ok "nothing old is left, nor what was put aside"
    expect "the job still finds nothing due" job_runs
    [[ $(lines /local/pods/watch/data/results) -ge $(cat /run/before-remove) ]] && ok "and the watcher goes on" || fail "the watcher"
    ;;
gone)
    refuse "the watcher doesn't run here any more" "" systemctl is-active watch.service
    refuse "nor does the job's timer" "" systemctl is-active job.timer
    [[ ! -e /etc/containers/systemd/watch.container && ! -e /etc/containers/systemd/job.container && ! -e /etc/systemd/system/job.timer ]] && ok "their units are gone" || fail "units"
    [[ -e $store/live/web/cert.pem && -s /local/pods/watch/data/results ]] && ok "their files stay" || fail "files"
    ;;
esac
