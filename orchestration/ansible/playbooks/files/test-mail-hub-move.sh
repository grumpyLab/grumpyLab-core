#!/bin/bash
# One step of test-mail-hub-move.yml, on the guest. Each line "ok:" is something that was seen.
set -uo pipefail
move=/usr/local/sbin/pod-layout-move quadlet=/etc/containers/systemd/mail-hub.container old=/var/lib/mail-hub
new=$(python3 -c 'import json; print(json.load(open("/etc/grumpylab/pod-layout.json"))["folders"]["local"])' 2>/dev/null)/mail-hub

ok() { echo "ok: $1"; }
fail() { echo "FAILED: $1" >&2; exit 1; }
runs() { systemctl is-active -q mail-hub.service; }
account() { getent passwd mail-hub | cut -d: -f3,4,6; }
queue() { podman exec mail-hub exim -bpr | awk '$3 ~ /-/ {print $3}' | sort; }  # the waiting mails' own names
listens() { local address; address=$(ip -4 -json route get 192.0.2.1 | python3 -c 'import json, sys; print(json.load(sys.stdin)[0]["prefsrc"])'); echo "$address"; }
post() { python3 -c '
import smtplib, sys
with smtplib.SMTP(sys.argv[1], 8025, timeout=20) as hub:
    hub.sendmail("root@guest.sandbox.test", ["root-trial@sandbox.test"], f"Subject: {sys.argv[2]}\r\n\r\ninvented\r\n")' "$(listens)" "$1"; }
modes() { stat -c '%n %u:%g %a' /etc/mail-hub /etc/mail-hub/exim.conf /etc/mail-hub/login /etc/mail-hub/login/user /etc/mail-hub/login/password $old $old/input; }

case "$1" in
wait)
    post "move-one" && post "move-two" || fail "the hub takes no mail"
    sleep 3; queue > /root/hub.queue
    [[ $(wc -l < /root/hub.queue) == 2 ]] && ok "two mails wait" || fail "waiting: $(cat /root/hub.queue)"
    account > /root/hub.account; modes > /root/hub.modes; cp $quadlet /root/hub.quadlet ;;
stopped)
    runs && cmp -s $quadlet /root/hub.quadlet && [[ $(queue) == "$(cat /root/hub.queue)" ]] && ok "it goes on in the old place, and the mail waits" || fail "it isn't as before"
    [[ $(account) == "$(cat /root/hub.account)" && -z $(ls -A "$new/data" "$new/config" "$new/secrets" | grep -v :) ]] && ok "its account and the new place are untouched" || fail "something has changed"
    [[ $($move needed mail-hub) == *"make pod-move-in SERVICE=mail-hub"* ]] && ok "the program names the command" || fail "needed" ;;
in)
    $move in mail-hub --check || fail "the preview"
    $move in mail-hub || fail "the move"
    runs && fail "it runs before its converge" || ok "it waits for its converge"
    [[ $(account) == "70501:70501:$new/data" ]] && ok "its account has the number of its entry, and its home there" || fail "account: $(account)"
    [[ $(stat -c '%u:%g %a' "$new/secrets/login/password") == "0:70501 640" && $(stat -c '%u:%g' "$new/data/input") == "70501:70501" ]] && ok "the login is root's, the queue its own" || fail "owners"
    [[ $(stat -c '%u %a' $old) == "0 700" && $(stat -c '%u %a' /etc/mail-hub/login) == "0 700" ]] && ok "the old queue and login are closed" || fail "the old folders" ;;
new)
    runs || fail "it doesn't run"
    ! grep -q "$old\|/etc/mail-hub" $quadlet && ok "its unit names the new place only" || fail "the quadlet"
    [[ $(queue) == "$(cat /root/hub.queue)" ]] && ok "the same mails wait, once each" || fail "waiting: $(queue)"
    podman exec mail-hub sh -c 'cat /run/mail-hub/user >/dev/null && ! echo x >> /run/mail-hub/user' 2>/dev/null && ok "it reads its login and can't change it" || fail "the login" ;;
back)
    # What is gone since the move must not come back, and what came must stay.
    gone=$(head -1 /root/hub.queue); podman exec mail-hub exim -Mrm "$gone" >/dev/null || fail "no mail was taken out"
    post "move-three"; sleep 3; queue > /root/hub.queue
    $move back mail-hub || fail "the way back"
    sleep 3; runs && cmp -s $quadlet /root/hub.quadlet && ok "it runs in the old place, with its old unit" || fail "the old unit"
    [[ $(queue) == "$(cat /root/hub.queue)" ]] && ! grep -qx "$gone" <(queue) && ok "today's mail waits there, and none that was gone" || fail "waiting: $(queue)"
    [[ $(account) == "$(cat /root/hub.account)" ]] && ok "its account has its old number and home" || fail "account: $(account)"
    modes | diff /root/hub.modes - >&2 && ok "owners and modes are as they were" || fail "modes" ;;
sent)
    podman exec mail-hub exim -qff; sleep 5
    [[ -z $(queue) ]] && ok "every mail went out, and none waits" || fail "waiting: $(queue)" ;;
remove)
    $move remove mail-hub || fail "remove"
    compgen -G "/var/lib/mail-hub*" >/dev/null || compgen -G "/etc/mail-hub*" >/dev/null && fail "something old is left: $(ls -d /var/lib/mail-hub* /etc/mail-hub* 2>/dev/null)" || ok "nothing old is left"
    [[ -z $(find "$new" -name '*.back-*') ]] && ok "nor what was put aside" || fail "aside"
    runs && ok "it goes on" || fail "after the removal" ;;
esac
