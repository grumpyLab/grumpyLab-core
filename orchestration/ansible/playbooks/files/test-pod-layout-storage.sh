#!/bin/bash
# The steps of test-pod-layout-storage.yml. On a sandbox guest only.
set -uo pipefail
step=$1 client=${2:-}
[[ "$step" != serve && "$step" != silent || -n "$client" ]] || { echo "FAILED: $step needs the other guest's address" >&2; exit 1; }
ok() { echo "ok: $1"; }
fail() { echo "FAILED: $1" >&2; exit 1; }
nas=/srv/nas aside=/srv/nas-aside
layout=/usr/local/sbin/pod-layout
services=(files cached harmless named)

active() { systemctl is-active -q "$1.service"; }
# What the layout has made and set, without what the services write and without anything on the shares.
fingerprint() {
    { find /etc/grumpylab /etc/systemd/system /etc/containers /usr/local/sbin /var/lib/grumpylab-pods /local /vol -xdev ! -path '*/data/log' -printf '%p %y %m %u %g %s %T@ %l\n' 2>/dev/null
      cut -d' ' -f1-3 /proc/mounts; systemctl list-units --all --plain --no-legend 'pod-layout*' 'vol-*' | awk '{print $1, $3}'; dpkg-query -W -f '${Package} ${Version}\n'; } | sort
}
# A service writes a line a second. Two looks show whether it goes on. As root of the storage server's client nobody sees the
# files, so the looks have the service's number.
size() { local number; number=$(python3 -c 'import json, sys; print(json.load(open("/etc/grumpylab/pod-layout.json"))["services"][sys.argv[1]]["uid"])' "$2"); setpriv --reuid "$number" --regid "$number" --clear-groups stat -c %s "$1" 2>/dev/null || echo 0; }
writes() { local before service; service=$(cut -d/ -f4 <<<"$1"); before=$(size "$1" "$service"); sleep 3; [ "$(size "$1" "$service")" -gt "$before" ]; }
says() { local said; said=$($layout status 2>&1); grep -qE "$1" <<<"$said" || fail "status doesn't say '$1': $said"; }

case $step in
serve)
    DEBIAN_FRONTEND=noninteractive apt-get install -y -q nfs-kernel-server nftables >/dev/null || fail "the server's packages"
    install -d -m 1777 $nas/pods $nas/scratch
    printf "$nas/%s $client(rw,sync,root_squash,no_subtree_check)\n" pods scratch > /etc/exports
    systemctl enable -q --now nfs-server && exportfs -ra && ok "two shares for $client: $(exportfs | tr -s '\t ' ' ' | tr '\n' ' ')" ;;
silent)
    nft add table inet rehearsal && nft 'add chain inet rehearsal input { type filter hook input priority -10; }'
    nft "add rule inet rehearsal input ip saddr $client tcp dport != 22 drop" && nft "add rule inet rehearsal input ip saddr $client meta l4proto udp drop" && ok "silent for $client" ;;
answers) nft delete table inet rehearsal && ok "it answers again" || fail "it wasn't silent" ;;
empty)
    [ -z "$(ls -A $aside/pods $aside/scratch 2>/dev/null | grep -v :)" ] || fail "files are aside already: full comes first"
    install -d -m 0700 $aside/pods $aside/scratch
    for share in pods scratch; do find $nas/$share -mindepth 1 -maxdepth 1 -exec mv -t $aside/$share {} + || fail "$share"; done
    [ -z "$(ls -A $nas/pods $nas/scratch | grep -v :)" ] && ok "both shares are empty" ;;
full)
    [ -n "$(ls -A $aside/pods $aside/scratch 2>/dev/null | grep -v :)" ] || fail "nothing is aside: empty comes first"
    ls -A $nas/pods $nas/scratch | sed 's/^/there meanwhile: /'
    for share in pods scratch; do find $aside/$share -mindepth 1 -maxdepth 1 -exec mv -t $nas/$share {} + || fail "$share"; done
    ok "the files are back: $(ls $nas/pods | tr '\n' ' ')" ;;
# Deleted, and not moved: a file that still exists somewhere else on the server is shown to a client for up to a minute.
no-note | unread-note | other-note)
    for one in "${services[@]}"; do [ -d "$nas/pods/$one" ] || fail "$one has no folder there"; done
    for one in $nas/pods/*/; do
        note=${one}holder
        if [ -d "$note" ]; then rmdir "$note" || fail "$note"; else rm -f "$note" || fail "$note"; fi
        case $step in
        unread-note) install -d -m 0700 "$note" || fail "$note" ;;
        other-note) echo another-host > "$note" && chown --reference="$one" "$note" || fail "$note" ;;
        esac
    done
    for one in "${services[@]}"; do
        note=$nas/pods/$one/holder
        case $step in
        no-note) [ ! -e "$note" ] ;;
        unread-note) [ -d "$note" ] ;;
        other-note) [ -f "$note" ] && [ "$(cat "$note")" = another-host ] ;;
        esac || fail "$note isn't as it should be"
    done
    ok "$step: each of ${services[*]}" ;;

mark) fingerprint > /root/mark; ok "$(wc -l < /root/mark) lines remembered" ;;
same) diff /root/mark <(fingerprint) && ok "nothing has changed" || fail "something has changed" ;;
units)
    # As on a host that cloud-init has made: the DNS has a CNAME to this host, and /etc/hosts has this host's full name at 127.0.1.1. The DNS
    # server is this guest itself, by its outside address.
    here=$(ip -4 -o addr show scope global | awk '$2 !~ /podman/ {print $4}' | cut -d/ -f1 | head -1) me=$(hostname -s).lab.example.net
    DEBIAN_FRONTEND=noninteractive apt-get install -y -q dnsmasq-base >/dev/null || fail "the DNS server's package"
    for file in /etc/hosts /etc/cloud/templates/hosts.debian.tmpl; do [ ! -f $file ] || grep -q " $me$" $file || echo "127.0.1.1 $me" >> $file; done
    printf '[Service]\nExecStart=/usr/sbin/dnsmasq -k --conf-file=/dev/null --user=root --no-resolv --no-hosts --bind-interfaces --except-interface=lo --listen-address=%s --host-record=%s,%s --cname=named.lab.example.net,%s\nRestart=always\n[Install]\nWantedBy=multi-user.target\n' \
        $here $me $here $me > /etc/systemd/system/rehearsal-dns.service
    install -d /etc/systemd/resolved.conf.d; printf '[Resolve]\nDNS=%s\nDomains=lab.example.net\n' $here > /etc/systemd/resolved.conf.d/rehearsal.conf
    systemctl daemon-reload; systemctl enable -q --now rehearsal-dns; systemctl restart systemd-resolved; sleep 2
    resolvectl query named.lab.example.net | grep -q 127.0.1.1 && ok "the host's own resolver answers the CNAME from /etc/hosts" || fail "not the form that this is about: $(resolvectl query named.lab.example.net)"
    number=70901
    for one in "${services[@]}"; do
        case $one in files) at=/vol/pods/files/data ;; cached) at=/vol/scratch/cached/cache ;; *) at=/local/pods/$one/data ;; esac
        # As a container's unit: root starts it, and it runs with the service's number.
        printf '[Service]\nExecStart=/usr/bin/setpriv --reuid %s --regid %s --clear-groups /bin/bash -c "while :; do date >> %s/log; sleep 1; done"\n[Install]\nWantedBy=multi-user.target\n' \
            $number $number $at > /etc/systemd/system/$one.service
        number=$((number + 1))
    done
    systemctl daemon-reload; systemctl enable -q --now "${services[@]}"; sleep 2
    for one in "${services[@]}"; do active $one || fail "$one doesn't run: $(systemctl status $one --no-pager | tail -3)"; done
    ok "all four run" ;;
look-well)
    for one in "${services[@]}"; do active $one || fail "$one doesn't run: $($layout status)"; done
    writes /vol/pods/files/data/log && writes /vol/scratch/cached/cache/log && writes /local/pods/harmless/data/log && writes /local/pods/named/data/log || fail "one of them doesn't write"
    says "/vol/pods: answers"; [ -z "$($layout folders)" ] || fail "there was something to make"
    ! $layout status | grep -q REPORT || fail "a report is left"
    ok "all four run and write, and nothing is to be made" ;;
look-silent)
    writes /local/pods/harmless/data/log && writes /local/pods/named/data/log && ok "what needs nothing from the storage goes on" || fail "a local service stands still"
    says "/vol/pods: NOT MOUNTED, OR NO ANSWER" && ok "status says that the share doesn't answer"
    timeout 60 systemctl restart named; active named && ok "named starts, because the DNS leads to this host" || fail "named is refused: $($layout status)"
    says "^named: .*may start: the storage doesn't answer; .*its name leads here"
    systemctl stop rehearsal-dns; echo "$(ip -4 -o addr show scope global | awk '{print $4}' | cut -d/ -f1 | head -1) named.lab.example.net" >> /etc/hosts
    says "^named: .*refused, tries again: the storage doesn't answer"; ok "without the DNS it would be refused, whatever /etc/hosts says"
    sed -i '$d' /etc/hosts; systemctl start rehearsal-dns ;;
unmount) systemctl stop files cached pod-layout-try-again.timer; systemctl stop vol-pods.mount vol-scratch.mount; ! grep -q ' /vol/' /proc/mounts && ok "both shares are unmounted" || fail "a share is mounted still" ;;
look-unmounted)
    [ -z "$(find /vol/pods /vol/scratch -mindepth 1)" ] && ok "nothing was made below the mounts" || fail "below the mounts: $(find /vol -mindepth 2)"
    active files && fail "files runs without its share"; active cached && fail "cached runs without its share"
    ok "neither service runs that needs a share"
    writes /local/pods/harmless/data/log && ok "a local one goes on" || fail "harmless stands still" ;;
look-empty)
    systemctl stop files cached; systemctl start files cached 2>/dev/null; sleep 1
    active files && fail "files started without its files"; active cached && fail "cached started without its folder"
    [ -z "$(ls -A /vol/pods /vol/scratch | grep -v :)" ] && ok "neither starts, and nothing was made" || fail "something was made: $(ls -A /vol/pods /vol/scratch)"
    says "^files: .*its folder is gone from /vol/pods"; ok "and status says that its folder is gone"
    $layout status | sed 's/^/  /' ;;
look-no-note | look-unread-note)
    for one in files cached; do systemctl stop $one; systemctl start $one; done; systemctl restart harmless named; sleep 1
    active files && fail "files started without its note"; active cached && fail "cached started without its note"
    active harmless && active named && ok "what needs nothing from there starts" || fail "a local service doesn't start: $($layout status)"
    if [ "$step" = look-no-note ]; then says "^files: .*its note is missing"; else says "^files: .*its note can't be read.*files/holder"; fi
    says "^files: .*refused, tries again" ; says "^cached: .*refused"; says "^harmless: .*may start.*REPORT: "; says "^named: .*may start.*REPORT: "
    journalctl -u harmless --since -2min --output=cat | grep -q "REPORT: " && ok "its log has the report, too" || fail "no report in the log"
    for round in 1 2 3; do $layout try-again; done; sleep 1
    active files && fail "files started after three rounds"; active cached && fail "cached started after three rounds"
    ok "the other two stay refused after three rounds"
    $layout status | sed 's/^/  /' ;;
look-other-note)
    for one in "${services[@]}"; do systemctl stop $one; systemctl start $one; done; sleep 1
    for one in "${services[@]}"; do active $one && fail "$one started, and its note names another host"; done
    for one in "${services[@]}"; do says "^$one: .*refused: the note names another-host"; done
    ok "none starts that belongs to another host" ;;
take) for one in "${services[@]}"; do $layout take $one || fail "take $one"; done; $layout try-again; sleep 2; ok "taken" ;;
*) fail "no such step" ;;
esac
