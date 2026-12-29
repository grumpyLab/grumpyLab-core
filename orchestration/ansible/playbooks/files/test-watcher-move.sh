#!/bin/bash
# One step of test-watcher-move.yml, on the guest. Each line "ok:" is something that was seen.
set -uo pipefail
move=/usr/local/sbin/pod-layout-move layout=/usr/local/sbin/pod-layout quadlet=/etc/containers/systemd/lab-watcher.container
old=/var/lib/lab-watcher
base() { python3 -c 'import json, sys; print(json.load(open("/etc/grumpylab/pod-layout.json"))["folders"][sys.argv[1]])' "$1" 2>/dev/null; }
new=$(base local)/lab-watcher export=$(base pods)/lab-watcher/export

ok() { echo "ok: $1"; }
fail() { echo "FAILED: $1" >&2; exit 1; }
runs() { systemctl is-active -q lab-watcher.service; }
# How many results a database has, and the oldest one's time. Read with SQLite, as the program itself does.
results() { python3 -c 'import sqlite3, sys; print(sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True).execute("select count(*) from endpoint_results").fetchone()[0])' "$1/gatus.db"; }
oldest() { python3 -c 'import sqlite3, sys; print(sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True).execute("select min(timestamp) from endpoint_results").fetchone()[0])' "$1/gatus.db"; }
account() { getent passwd lab-watcher | cut -d: -f3,4,6; }
more_than() { for _ in $(seq 1 40); do (( $(results "$1") > $2 )) && return 0; sleep 3; done; return 1; }

case "$1" in
old)
    more_than $old 3 || fail "it has no results"
    account > /root/watcher.account; oldest $old > /root/watcher.oldest; cp $quadlet /root/watcher.quadlet
    stat -c '%u:%g %a' $old $old/gatus.db /etc/lab-watcher /etc/lab-watcher/config.yaml > /root/watcher.modes
    ok "it runs in the old place, with $(results $old) results, and its account is $(account)" ;;
stopped)
    runs && cmp -s $quadlet /root/watcher.quadlet && ok "it goes on in the old place" || fail "it doesn't run as before"
    [[ $(account) == "$(cat /root/watcher.account)" && -z $(ls -A "$new/data" "$new/config" | grep -v :) ]] && ok "its account and the new place are untouched" || fail "something has changed"
    [[ $($move needed lab-watcher) == *"make pod-move-in SERVICE=lab-watcher"* ]] && ok "the program names the command" || fail "needed" ;;
in)
    before=$(results $old)
    $move in lab-watcher --check || fail "the preview"
    $move in lab-watcher || fail "the move"
    runs && fail "it runs before its converge" || ok "it waits for its converge"
    (( $(results "$new/data") >= before )) && ok "its results are in the new place" || fail "results"
    [[ $(account) == "70500:70500:$new/data" ]] && ok "its account has the number of its entry, and its home there" || fail "account: $(account)"
    [[ $(stat -c '%u:%g %a' "$new/config/config.yaml") == "0:70500 640" && $(stat -c '%u:%g' "$new/data/gatus.db") == "70500:70500" ]] && ok "its settings are root's, its data its own" || fail "owners"
    [[ $(stat -c '%u %a' $old) == "0 700" ]] && ok "the old folder is closed" || fail "the old folder" ;;
restarted)  # the guest has restarted after `in`, before the converge: systemd wanted to start the old unit
    (( $(cut -d. -f1 /proc/uptime) < 1800 )) && [[ $(systemctl show lab-watcher.service -p LoadState --value) == loaded ]] || fail "the guest hasn't restarted, or the unit isn't there"
    sleep 90; runs && fail "it started from the old place"
    journalctl -b -u lab-watcher.service -o cat | grep -q "is refused: its files have moved.*make watcher-converge" && ok "it was refused, and its log names the converge" || fail "the log"
    before=$(journalctl -b -u lab-watcher.service -o cat | grep -c "is refused")
    $layout try-again; sleep 2; (( $(journalctl -b -u lab-watcher.service -o cat | grep -c "is refused") == before )) && ok "and it isn't tried again" || fail "it was tried again"
    [[ $(stat -c '%u %a' $old) == "0 700" ]] && ok "the old folder is closed still" || fail "the old folder" ;;
new)
    runs || fail "it doesn't run"
    grep -q "^Volume=$new/data:/data" $quadlet && ! grep -q "$old\|/etc/lab-watcher" $quadlet && ok "its unit names the new place only" || fail "the quadlet"
    [[ $(oldest "$new/data") == "$(cat /root/watcher.oldest)" ]] && ok "it still has its oldest result" || fail "the oldest result is gone"
    more_than "$new/data" "$(results "$new/data")" && ok "and makes new ones" || fail "no new results"
    [[ $($layout status) == *"lab-watcher: active; may start"* ]] && ok "the layout knows it" || fail "status: $($layout status)" ;;
back)
    newest=$(results "$new/data")
    $move back lab-watcher || fail "the way back"
    sleep 3; runs && cmp -s $quadlet /root/watcher.quadlet && ok "it runs in the old place, with its old unit" || fail "the old unit"
    more_than $old "$newest" && ok "with every result since the move, and new ones" || fail "results were lost"
    [[ $(account) == "$(cat /root/watcher.account)" ]] && ok "its account has its old number and home" || fail "account: $(account)"
    [[ $(stat -c '%u:%g %a' $old $old/gatus.db /etc/lab-watcher /etc/lab-watcher/config.yaml) == "$(cat /root/watcher.modes)" ]] && ok "owners and modes are as they were" || fail "modes" ;;
remove)
    kept=$(results "$new/data")
    $move remove lab-watcher || fail "remove"
    compgen -G "/var/lib/lab-watcher*" >/dev/null || compgen -G "/etc/lab-watcher" >/dev/null || compgen -G "/etc/lab-watcher.*" >/dev/null && fail "something old is left" || ok "nothing old is left"
    [[ -z $(find "$new" -maxdepth 1 -name '*.back-*') ]] && ok "nor what was put aside" || fail "aside"
    runs && (( $(results "$new/data") >= kept )) && ok "it goes on with its results" || fail "after the removal" ;;
share)
    apt-get install --yes --quiet nfs-kernel-server >/dev/null 2>&1 || fail "no NFS server"
    install -d -m 0755 /etc/exports.d; install -d -m 1777 /srv/nas-pods /srv/nas-scratch
    printf '%s\n' '/srv/nas-pods 127.0.0.1(rw,sync,root_squash,no_subtree_check)' '/srv/nas-scratch 127.0.0.1(rw,sync,root_squash,no_subtree_check)' > /etc/exports.d/rehearsal.exports
    exportfs -ra && ok "two shares are served" ;;
copy)
    systemctl is-active -q lab-watcher-copy.timer && ok "the timer of the copy is on" || fail "the timer"
    systemctl start lab-watcher-copy.service || fail "the copy: $(journalctl -u lab-watcher-copy.service -n 5 -o cat)"
    [[ $(stat -c '%u:%g %a' /srv/nas-pods/lab-watcher/export/gatus.db) == "70500:70500 600" ]] && ok "the copy is on the share, the service's own" || fail "the copy's owner"
    echo another-host > /srv/nas-pods/lab-watcher/holder
    systemctl start lab-watcher-copy.service 2>/dev/null && fail "it copied although another host has the note" || ok "no copy while the note names another host, and that is a failure"
    python3 -c 'import json; print(json.load(open("/etc/grumpylab/pod-layout.json"))["host"])' > /srv/nas-pods/lab-watcher/holder
    systemctl reset-failed lab-watcher-copy.service; systemctl start lab-watcher-copy.service && ok "and one again afterwards" || fail "the copy after the repair"
    # As a fresh host: no data, and then the copy.
    copied=$(results /srv/nas-pods/lab-watcher/export); first=$(oldest /srv/nas-pods/lab-watcher/export)
    systemctl stop lab-watcher.service; find "$new/data" -mindepth 1 -delete
    install -o 70500 -g 70500 -m 0600 /srv/nas-pods/lab-watcher/export/gatus.db "$new/data/gatus.db"
    systemctl start lab-watcher.service || fail "it doesn't start from the copy"
    more_than "$new/data" "$copied" && [[ $(oldest "$new/data") == "$first" ]] && ok "it starts from the copy, with its old results, and goes on" || fail "from the copy" ;;
esac
