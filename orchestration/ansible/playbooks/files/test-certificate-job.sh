#!/bin/bash
# One step of test-certificate-job.yml, on the guest. Each line "ok:" is something that was seen.
set -uo pipefail
state=/var/lib/cert_get_put
new=$(python3 -c 'import json; print(json.load(open("/etc/grumpylab/pod-layout.json"))["folders"]["local"])' 2>/dev/null)/cert-get-put
store=$new/secrets/store/production
move=/usr/local/sbin/pod-layout-move quadlet=/etc/containers/systemd/cert-get-put.container

ok() { echo "ok: $1"; }
fail() { echo "FAILED: $1" >&2; exit 1; }
sums() { (cd "$1" && find . -type f -print0 | sort -z | xargs -0 sha256sum; find . -type l -printf '%p %l\n' | sort) | sha256sum; }
modes() { stat -c '%U:%G %a' "$@" | paste -sd ' '; }
same_store() { [[ $(sums "$1") == "$(cat /root/rehearsal.sums)" ]] && ok "the store in $1 is the same, file by file" || fail "the store in $1 differs"; }

# The job as its timer starts it, but with a list that names the invented certificate, and with no network.
run_job() {
    cat > "$1/certificates.json" <<'JSON'
{"alert_days": 14, "certificates": [{"name": "web", "names": ["web.lab.example.net"], "key_type": "ecdsa", "renew_before_days": 20, "source": {"type": "certbot"}, "targets": []}]}
JSON
    install -d /etc/containers/systemd/cert-get-put.container.d
    printf '[Container]\nNetwork=none\n' > /etc/containers/systemd/cert-get-put.container.d/none.conf
    systemctl daemon-reload
    [[ $(systemctl cat cert-get-put.service) =~ --network[\ =]none ]] || fail "the container would have a network"
    systemctl start cert-get-put.service || fail "the job: $(journalctl -u cert-get-put.service -n 5 -o cat)"
    [[ $(journalctl -u cert-get-put.service --since "-60s" -o cat) == *"web: not due"* ]] && ok "the job says of its certificate: not due" || fail "the job said something else"
}

case "$1" in
old)
    install -d -m 0700 "$state/production" "$state/installed"
    echo "a target's previous files" > "$state/installed/previous"
    cd "$state/production" && install -d -m 0700 archive archive/web live live/web renewal
    openssl req -x509 -newkey rsa:2048 -nodes -days 60 -subj /CN=web.lab.example.net -addext subjectAltName=DNS:web.lab.example.net \
        -keyout archive/web/privkey1.pem -out archive/web/cert1.pem 2>/dev/null || fail "openssl"
    chmod 0600 archive/web/privkey1.pem
    for name in cert privkey; do ln --symbolic --relative --force "archive/web/${name}1.pem" "live/web/$name.pem"; done
    echo 'archive_dir = /etc/letsencrypt/archive/web' > renewal/web.conf
    sums "$state/production" > /root/rehearsal.sums
    modes /etc/cert_get_put/credentials "$state" "$state/production" "$state/timer" > /root/rehearsal.modes
    grep -q "^Volume=$state/production:" "$quadlet" && ok "the job is in the old place" || fail "the quadlet: $(grep ^Volume "$quadlet")"
    run_job "$state/timer"
    cp "$quadlet" /root/rehearsal.quadlet ;;
stopped)
    same_store "$state/production"
    cmp -s "$quadlet" /root/rehearsal.quadlet && ok "its units are as before" || fail "the quadlet has changed"
    [[ ! -e $new/secrets/credentials && ! -e $new/secrets/store && ! -e $new/config/timer ]] && ok "nothing was written in the new place" || fail "something is in the new place"
    systemctl is-active -q cert-get-put.timer && ok "its timer goes on" || fail "the timer"
    [[ $("$move" needed cert-get-put) == *"make pod-move-in SERVICE=cert-get-put"* ]] && ok "and the program names the command" || fail "needed" ;;
in)
    "$move" in cert-get-put --check || fail "the preview"
    "$move" in cert-get-put || fail "the move"
    same_store "$store"
    same_store "$state/production"
    [[ $(modes "$new/secrets/credentials" "$new/secrets/store/production/archive/web/privkey1.pem" "$state/production" /etc/cert_get_put/credentials) == "root:root 600 root:root 600 root:root 700 root:root 600" ]] \
        && ok "keys and token are root's alone, in both places" || fail "modes"
    systemctl is-active -q cert-get-put.timer && fail "the timer runs before its new units are there" || ok "the timer waits for the new units" ;;
new)
    grep -q "^Volume=$store:" "$quadlet" && ! grep -q "$state\|/etc/cert_get_put" "$quadlet" && ok "the units name the new place only" || fail "the quadlet: $(grep ^Volume "$quadlet")"
    systemctl is-active -q cert-get-put.timer && ok "the timer is on" || fail "the timer"
    run_job "$new/config/timer"
    same_store "$store"
    [[ $("$move" needed cert-get-put; echo $?) == 0 ]] && ok "nothing needs a move" || fail "needed" ;;
back)
    "$move" back cert-get-put || fail "the way back"
    same_store "$state/production"
    [[ $(modes /etc/cert_get_put/credentials "$state" "$state/production" "$state/timer") == "$(cat /root/rehearsal.modes)" ]] && ok "owners and modes are as they were" || fail "modes"
    cmp -s "$quadlet" /root/rehearsal.quadlet && ok "the old units are back" || fail "the quadlet"
    systemctl is-active -q cert-get-put.timer && ok "the timer is on" || fail "the timer"
    run_job "$state/timer"
    [[ $("$move" needed cert-get-put; echo $?) == *3 ]] && ok "and the next converge stops again" || fail "needed" ;;
remove)
    said=$("$move" remove cert-get-put 2>&1) && fail "the old store was deleted before a renewal"
    [[ $said == *"not yet: the first certificate that was renewed in the new place is installed"* ]] && ok "the old store stays until a renewal is installed" || fail "$said"
    "$move" proven cert-get-put 2>/dev/null && fail "it noted a renewal that never was" || ok "and nothing can be noted before there is one"
    # What a renewal leaves in the store: a second pair, and the links on it. Invented here, too.
    next=2; while [[ -e $store/archive/web/cert$next.pem ]]; do next=$((next + 1)); done
    for name in cert privkey; do
        cp "$store/archive/web/${name}1.pem" "$store/archive/web/$name$next.pem"
        ln --symbolic --relative --force "$store/archive/web/$name$next.pem" "$store/live/web/$name.pem"
    done
    sums "$store" > /root/rehearsal.sums
    "$move" proven cert-get-put || fail "proven"
    "$move" remove cert-get-put || fail "remove"
    [[ ! -e /etc/cert_get_put && $(ls -A "$state") == installed && -s $state/installed/previous ]] && ok "only the target's previous files are left" || fail "left: $(ls -A "$state" /etc/cert_get_put 2>&1)"
    [[ $(ls -A "$new/secrets/store") == production ]] && ok "nothing that a move put aside is left" || fail "aside: $(ls -A "$new/secrets/store")"
    same_store "$store"
    run_job "$new/config/timer" ;;
esac
