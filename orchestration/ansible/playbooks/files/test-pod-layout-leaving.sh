#!/bin/bash
# The steps of test-pod-layout-leaving.yml, on the guest. Each line "ok:" is something that was seen.
set -uo pipefail
step=$1 image=$2 layout=/usr/local/sbin/pod-layout

ok() { echo "ok: $1"; }
fail() { echo "FAILED: $1" >&2; exit 1; }
runs() { systemctl is-active -q "$1.service"; }
quadlet() { printf '%s\n' '[Container]' ContainerName=kept "Image=$image" Network=none User=70512:70512 "Volume=$1:/data" \
    'Exec=sh -c "while :; do echo a result >> /data/results; sleep 1; done"' \
    > /etc/containers/systemd/kept.container; systemctl daemon-reload; }
lines() { setpriv --reuid 70512 --regid 70512 --clear-groups cat "$1/results" 2>/dev/null | wc -l; }
writes() { local before; before=$(lines "$1"); sleep 3; (( $(lines "$1") > before )); }

case $step in
far)
    quadlet /vol/pods/kept/data
    systemctl start kept.service && writes /vol/pods/kept/data && ok "the service writes on the share" || fail "$(journalctl -u kept.service -n 5 -o cat)"

    # Why the role asks what needs the mount: nobody says no.
    systemctl stop vol-pods.mount
    runs kept && fail "it runs without its mount" || ok "systemd stops the container together with its mount, and gives no error"
    systemctl start kept.service && grep -q ' /vol/pods nfs' /proc/mounts && ok "and both come back" || fail "the way back"

    # The look, ended by each signal at any moment, with a server that answers and with one that doesn't.
    mounts=$(sort /proc/mounts) held=$(ls -A /run)
    for signal in INT TERM HUP KILL; do
        for server in 127.0.0.1 192.0.2.1; do
            for _ in $(seq 1 25); do
                $layout share /vol/other $server /srv/pods >/dev/null 2>&1 &
                sleep "0.$(printf '%03d' $((RANDOM % 250)))"
                kill -$signal $! 2>/dev/null
                wait $! 2>/dev/null
            done
        done
        [[ $(sort /proc/mounts) == "$mounts" && $(ls -A /run) == "$held" ]] || fail "after $signal something is mounted or left"
    done
    for _ in $(seq 1 60); do pgrep -f 'mount.*(192.0.2.1|127.0.0.1):/srv/pods /mnt' >/dev/null || break; sleep 1; done
    pgrep -af 'mount.*(192.0.2.1|127.0.0.1):/srv/pods /mnt' && fail "a program of the look runs on"
    [[ $(sort /proc/mounts) == "$mounts" && $(ls -A /run) == "$held" ]] && ok "200 looks were ended by four signals: nothing is mounted, and nothing is left" || fail "something was mounted later"
    $layout share /vol/other 127.0.0.1 /srv/pods && [[ $(sort /proc/mounts) == "$mounts" ]] && ok "and one that ends by itself leaves nothing either" || fail "the look"
    lines /vol/pods/kept/data > /root/kept.lines ;;
over)
    systemctl stop kept.service
    install -d -m 0755 /local/pods/kept
    setpriv --reuid 70512 --regid 70512 --clear-groups cat /vol/pods/kept/data/results > /root/results
    install -d -m 0700 -o 70512 -g 70512 /local/pods/kept/data && install -m 0600 -o 70512 -g 70512 /root/results /local/pods/kept/data/results
    setpriv --reuid 70512 --regid 70512 --clear-groups rm /vol/pods/kept/data/results
    printf '%s\n' '[Unit]' RequiresMountsFor=/vol/pods '[Service]' 'ExecStart=/usr/bin/sleep infinity' > /etc/systemd/system/stray.service
    systemctl daemon-reload; systemctl start stray.service && ok "the files are over" ;;
near)
    ! grep -q ' nfs ' /proc/mounts && ! ls /etc/systemd/system | grep -q '^vol-' && ok "both mounts and their units are gone" || fail "$(grep ' nfs ' /proc/mounts; ls /etc/systemd/system)"
    quadlet /local/pods/kept/data
    systemctl start kept.service && writes /local/pods/kept/data || fail "$($layout status)"
    (( $(lines /local/pods/kept/data) > $(cat /root/kept.lines) )) && ok "the service goes on in its new place, with every result from before" || fail "results were lost" ;;
esac
