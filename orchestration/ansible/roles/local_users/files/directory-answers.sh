#!/bin/bash
# One line for each directory that this host takes accounts from and that gives no answer.
# Nothing when all of them answer, or when the host has none. Reads only.
#
# getent can't say it: it ends the same way for "no such person" and for "no answer".
export LC_ALL=C
nsswitch="${1:-/etc/nsswitch.conf}"
sssd="${2:-/etc/sssd}"

sssd_is_set_up() {
  [ -e "$sssd/sssd.conf" ] || [ -n "$(find "$sssd/conf.d" -name '*.conf' 2>/dev/null)" ]
}

ask_sssd() {
  local domains domain answer
  # Without its service, sssctl asks whether to start it; there is nobody to answer.
  domains="$(sssctl domain-list </dev/null 2>/dev/null)" || domains=""
  [ -n "$domains" ] || echo "sssd"
  for domain in $domains; do
    # Read whole before it is searched: "grep -q" at the end of a pipe stops reading at the match, and sssctl's
    # next line would then make the pipe fail (pipefail), as if there were no answer.
    answer="$(sssctl domain-status "$domain" --online </dev/null 2>/dev/null)" || answer=""
    grep -qx 'Online status: Online' <<<"$answer" || echo "sssd, domain $domain"
  done
}

# "passwd: files [NOTFOUND=continue] sss" names files and sss.
set -o pipefail  # without its settings file nothing is known about the host
sources="$(sed -nE 's/^[[:space:]]*(passwd|group):(.*)/\2/p' "$nsswitch" | sed -E 's/\[[^]]*\]//g' | tr -s '[:space:]' '\n' | sort -u)" || exit 1
for source in $sources; do
  case "$source" in
    files | compat | db | systemd | altfiles) ;;
    # Red Hat's default names sss on every host, also where sssd isn't set up.
    sss) if sssd_is_set_up; then ask_sssd; fi ;;
    *) echo "$source, which can't be asked" ;;
  esac
done
exit 0
