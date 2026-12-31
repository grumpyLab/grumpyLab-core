#!/bin/bash
# What test-pod-layout.yml looks at on the guest, in five steps. Each line "ok:" is something that was seen.
set -uo pipefail
move=/usr/local/sbin/pod-layout-move
base() { python3 -c 'import json, sys; print(json.load(open("/etc/grumpylab/pod-layout.json"))["folders"][sys.argv[1]])' "$1"; }
local=$(base local) pods=$(base pods)
store=$local/job/secrets/store/production

ok() { echo "ok: $1"; }
fail() { echo "FAILED: $1" >&2; exit 1; }
expect() { local what=$1; shift; "$@" >/dev/null 2>&1 && ok "$what" || fail "$what"; }
refuse() { local what=$1 words=$2 said; shift 2; said=$("$@" 2>&1) && fail "$what: it wasn't refused"; [[ "$said" == *"$words"* ]] && ok "$what" || fail "$what: $said"; }
sums() { (cd "$1" && find . -type f ! -name ran -print0 | sort -z | xargs -0 sha256sum; find . -type l -printf '%p %l\n' | sort); }
lines() { wc -l < "$1"; }
job_runs() { systemctl start job.service && [[ $(journalctl -u job.service --since "-20s" -o cat) == *"web has a certificate and a key: True not due"* ]]; }

# The real move of the job or its way back, killed (as by kill -9) at one point: killed_at in|back POINT.
killed_at() {
    python3 -B - "$1" "$2" <<'PYTHON'
import importlib.machinery, importlib.util, os, signal, sys
loader = importlib.machinery.SourceFileLoader("move", "/usr/local/sbin/pod-layout-move")
move = importlib.util.module_from_spec(importlib.util.spec_from_loader("move", loader))
loader.exec_module(move)
command, point, renamed, named = sys.argv[1], sys.argv[2], [], []
die = lambda: (sys.stdout.flush(), os.kill(os.getpid(), signal.SIGKILL))
copy, rename, set_as, save = move.copy, os.rename, move.set_as, move.Move.save

def cut_copy(source, target):
    copy(source, target)
    if point == "copying" and os.path.isdir(target):
        os.unlink(os.path.join(target, "list" if "timer" in target else "ran"))  # not everything has arrived
        die()

def cut_rename(source, target):
    rename(source, target)
    if command == "back" and "moved" not in str(source):  # a folder's name, not the record's
        named.append(target)
        if point == f"name-{len(named)}":
            die()
    elif command == "in" and str(source).endswith(".incoming"):
        renamed.append(target)
        if point == f"name-{len(renamed)}":
            die()

def cut_set_as(path, uid, gid, mode):
    set_as(path, uid, gid, mode)
    if point == "closing" and path == "/var/lib/old-job/timer":
        die()

def cut_save(self, **changes):
    if point == "noting" and "files" in changes or point == "done" and changes.get("phase") == "done":
        die()
    save(self, **changes)

move.copy, os.rename, move.set_as, move.Move.save = cut_copy, cut_rename, cut_set_as, cut_save
sys.exit(move.main([command, "job"]))
PYTHON
}

case "$1" in
cut)
    systemctl start job.service
    sums /var/lib/old-job/production > /run/cut.sums
    modes() { (cd /var/lib/old-job && find production timer -printf '%p %m %u\n' | sort; stat -c '%n %a %U' /etc/old-job/credentials); }
    modes > /run/cut.modes
    for point in noting copying name-1 name-2 name-3 closing done; do
        killed_at in "$point" >/dev/null 2>&1; code=$?
        [[ $code == 137 ]] || fail "$point: the move ended with $code, and not by the kill"
        [[ $("$move" needed job; echo $?) == *3 ]] || fail "$point: the half move counts as a whole one"
        "$move" in job >/dev/null || fail "$point: the second try"
        sums "$store" | diff -q /run/cut.sums - >/dev/null || fail "$point: the store differs after the second try"
        [[ $("$move" needed job; echo $?) == 0 ]] || fail "$point: it still needs a move"
        compgen -G "$local/job/*/*.incoming" >/dev/null && fail "$point: half a copy is left"
        "$move" back job >/dev/null || fail "$point: the way back"
        modes | diff /run/cut.modes - >&2 || fail "$point: owners or modes differ after the way back"
        sums /var/lib/old-job/production | diff -q /run/cut.sums - >/dev/null || fail "$point: the store differs after the way back"
        systemctl is-active -q job.timer || fail "$point: the timer is off after the way back"
        ok "killed while $point: it counts as not moved, the second try is whole, and so is the way back"
        sleep 1  # the way back names what it puts aside by the second
    done
    for point in name-1 name-2 name-3 name-4 name-5 name-6 name-7 name-8 name-9; do
        "$move" in job >/dev/null || fail "$point: the move before the way back"
        killed_at back "$point" >/dev/null 2>&1; code=$?
        [[ $code == 137 ]] || fail "$point of the way back: it ended with $code, and not by the kill"
        [[ $("$move" needed job; echo $?) == *"pod-move-back SERVICE=job"*3 ]] || fail "$point of the way back: a converge wouldn't stop"
        "$move" remove job >/dev/null 2>&1 && fail "$point of the way back: the removal wasn't refused"
        "$move" in job >/dev/null 2>&1 && fail "$point of the way back: a move in wasn't refused"
        "$move" back job >/dev/null || fail "$point of the way back: it can't be finished"
        sums /var/lib/old-job/production | diff -q /run/cut.sums - >/dev/null || fail "$point of the way back: the store differs"
        modes | diff /run/cut.modes - >&2 || fail "$point of the way back: owners or modes differ"
        systemctl is-active -q job.timer || fail "$point of the way back: the timer is off"
        ok "the way back killed at $point: only the way back goes on, and then it is whole"
        sleep 1
    done
    ;;
before)
    expect "the old installation runs beside the new layout" systemctl is-active watch.service
    [[ $("$move" needed job; echo $?) == *3 && $("$move" needed watch; echo $?) == *3 ]] && ok "both still need their move" || fail "needed"
    [[ $(stat -c '%U:%g %a' $local/watch/config) == "root:70511 750" && $(stat -c '%u:%g %a' $local/watch/data) == "70511:70511 700" ]] && ok "the parts have the layout's owners" || fail "owners"
    [[ ! -e $pods && ! -e $local/watch/export ]] && ok "nothing was made on a share" || fail "a share"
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
    [[ $(stat -c '%u:%g %a' "$store/archive/web/privkey1.pem") == "0:0 600" && $(stat -c '%u:%g %a' $local/job/secrets/credentials) == "0:0 600" ]] && ok "the key and the token are root's alone" || fail "modes"
    [[ $(stat -c %a /var/lib/old-job/production) == 700 && -e /var/lib/old-job/installed-elsewhere ]] && ok "the old store stays, and what isn't the job's is untouched" || fail "old store"

    before=$(lines /var/lib/old-watch/results)
    "$move" in watch || fail "the watcher's move"
    [[ $(lines $local/watch/data/results) -ge $before && $(stat -c '%u' $local/watch/data/results) == 70511 ]] && ok "the results are there, with the new number" || fail "results"
    [[ $(getent passwd watch | cut -d: -f6) == $local/watch/data ]] && ok "the account's home follows" || fail "home"
    [[ $("$move" needed job; echo $?) == 0 && $("$move" needed watch; echo $?) == 0 ]] && ok "nothing needs a move any more" || fail "needed after"
    ;;
back)
    refuse "the job's old files stay until it has run well in the new place" "hasn't ended well since its move" "$move" remove job
    expect "the job runs in the new place and finds nothing due" job_runs
    [[ -s $store/ran ]] && ok "it can write in its store" || fail "the store is read-only"
    refuse "it can't write its token" "" podman run --rm --network none -v $local/job/secrets/credentials:/t:ro docker.io/library/python:3.13-slim sh -c 'echo x > /t'
    sleep 3
    expect "the watcher runs in the new place" systemctl is-active watch.service
    grep -q "a result from before" $local/watch/data/results && ok "with its results from before" || fail "old results"
    lost=$(lines $local/watch/data/results)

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
    # The job's store gets lost, and a folder of the same name is made anew.
    expect "the job runs in the new place after the second round" job_runs
    systemctl stop job.timer
    cp -a "$store" /run/lost-store
    find "$store" -mindepth 1 -delete
    refuse "with an empty store the old files stay" "is empty or gone, and job had moved there" "$move" remove job
    [[ $(systemctl start job.service 2>&1; systemctl is-active job.service) != active && -z $(ls -A "$store") ]] && ok "and the job doesn't start on it" || fail "it started on an empty store"
    systemctl reset-failed job.service 2>/dev/null
    rmdir "$store"
    install -d -m 0700 "$store"
    [[ $("$move" needed job; echo $?) == *"make pod-move-in SERVICE=job takes the old files once more"*3 ]] && ok "a lost store stops the converge, which names the command" || fail "the lost store"
    [[ $("$move" in job --check) == *"once more"* && -z $(ls -A "$store") ]] && ok "a preview takes nothing" || fail "preview of the second taking"
    "$move" in job || fail "the old files once more"
    sums "$store" | diff -q /run/store.sums - >/dev/null && ok "the store is as it was at the move" || fail "the store differs after it was taken once more"
    [[ $(stat -c '%u:%g %a' "$store") == "0:0 700" && $("$move" needed job; echo $?) == 0 ]] && ok "and nothing needs a move" || fail "needed after the second taking"
    systemctl start job.timer
    refuse "the old files stay until the job has run well with them" "hasn't ended well since its move" "$move" remove job
    expect "it finds nothing due" job_runs
    podman run -d --rm --name old-user --network none -v /var/lib/old-watch:/x docker.io/library/python:3.13-slim sleep 60 >/dev/null
    refuse "nothing is deleted while a container uses the old place" "old-user still uses" "$move" remove watch
    podman kill old-user >/dev/null; sleep 2
    lines $local/watch/data/results > /run/before-remove
    # One file of the store is lost, and the job has run well since the move all the same.
    [[ $("$move" missing; echo $?) == 0 ]] && ok "nothing of a move is missing" || fail "missing: $("$move" missing)"
    mv "$store/archive/web/cert1.pem" /run/kept.pem
    for check in "" --check; do
        refuse "a file that is gone from the new place keeps the old ones${check:+, in the preview too}" "secrets/store/production/archive/web/cert1.pem in" "$move" remove job $check
    done
    [[ $("$move" missing; echo $?) == *"job: secrets/store/production/archive/web/cert1.pem"*3 ]] && ok "and the validation would name it" || fail "missing"
    refuse "a name that isn't missing is no way past it" "isn't one of the names of what is missing" "$move" remove job --without=secrets/store/production/archive/web/privkey1.pem
    mv /run/kept.pem "$store/archive/web/cert1.pem"
    echo "whose?" > /var/lib/old-job/production/later
    [[ $("$move" remove job) == *"left, because it isn't known: /var/lib/old-job/production/later"* ]] && ok "an unknown file stays" || fail "unknown file"
    [[ ! -e /var/lib/old-job/production/archive && ! -e /etc/old-job && -e /var/lib/old-job/installed-elsewhere ]] && ok "the rest of the old store and the token are gone" || fail "old store after remove"
    "$move" remove watch || fail "remove"
    compgen -G "/var/lib/old-watch*" >/dev/null || compgen -G "/etc/old-watch*" >/dev/null && fail "something old is left" || ok "nothing old is left, nor what was put aside"
    expect "the job still finds nothing due" job_runs
    [[ $(lines $local/watch/data/results) -ge $(cat /run/before-remove) ]] && ok "and the watcher goes on" || fail "the watcher"
    ;;
gone)
    refuse "the watcher doesn't run here any more" "" systemctl is-active watch.service
    refuse "nor does the job's timer" "" systemctl is-active job.timer
    [[ ! -e /etc/containers/systemd/watch.container && ! -e /etc/containers/systemd/job.container && ! -e /etc/systemd/system/job.timer ]] && ok "their units are gone" || fail "units"
    [[ -e $store/live/web/cert.pem && -s $local/watch/data/results ]] && ok "their files stay" || fail "files"
    ;;
esac
