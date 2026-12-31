#!/usr/bin/env bash
# Grant agent-rw passwordless sudo on this host for a limited time, or revoke it.
#
# Run as root on the host, normally through `make agent-access-sudo-grant` from
# the operator's machine (scripts/agent-access-sudo), which needs no agent
# credential. It writes the same files as the agent_access Ansible role, byte for
# byte (tests/test_agent_access_sudo.py compares them), so the role and this
# script replace each other's grants. Every run is an elevated-access grant:
# docs/specifications/access-specification.md#elevated-access.
#
# sudo never exists without an end: an earlier grant is removed first, and the
# new one is installed only once its persistent expiry timer is running.
set -euo pipefail
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
umask 077

PROGRAM=agent-access-sudo-grant.sh
AGENT_USER=agent-rw
MAX_HOURS=72
SUDOERS_DIR=/etc/sudoers.d
UNIT_DIR=/etc/systemd/system
SUDOERS_FILE="${SUDOERS_DIR}/90-grumpylab-${AGENT_USER}"
EXPIRY_UNIT="grumpylab-${AGENT_USER}-sudo-expiry"

ACTION=grant
HOURS=""
DRY_RUN=0
GRANTING=0
TMP_FILE=""

usage() {
  cat <<EOF
Usage: $PROGRAM --hours N [--dry-run]
       $PROGRAM --revoke [--dry-run]

  --hours N   Grant $AGENT_USER passwordless sudo for N hours (1-$MAX_HOURS, no default)
  --revoke    Remove the grant and its expiry timer now
  --dry-run   Check everything and print the changes without making them
EOF
}

say() { printf '%s\n' "$*"; }
die() { printf '%s: ERROR: %s\n' "$PROGRAM" "$*" >&2; exit 1; }

run() {
  if ((DRY_RUN)); then
    say "[dry-run] $*"
  else
    "$@"
  fi
}

# Write CONTENT to PATH with MODE, atomically. sudo ignores names containing a
# dot, so a leftover temporary file never grants anything.
put_file() {
  local path="$1" mode="$2" content="$3"
  if ((DRY_RUN)); then
    say "[dry-run] write $path (mode $mode, root:root):"
    say "$content"
    return
  fi
  TMP_FILE="$(mktemp "$(dirname "$path")/.${PROGRAM}.XXXXXX")"
  printf '%s\n' "$content" >"$TMP_FILE"
  chmod "$mode" "$TMP_FILE"
  if [[ "$path" == "$SUDOERS_FILE" ]]; then
    visudo -cf "$TMP_FILE" >/dev/null || die "the sudoers file failed validation"
  fi
  mv -f "$TMP_FILE" "$path"
  TMP_FILE=""
}

# A grant that stops part-way leaves no sudo behind.
cleanup() {
  local status=$?
  trap - EXIT
  [[ -z "$TMP_FILE" ]] || rm -f "$TMP_FILE"
  if ((GRANTING)); then
    rm -f "$SUDOERS_FILE"
    printf '%s: the grant did not complete; %s has no sudo on this host\n' "$PROGRAM" "$AGENT_USER" >&2
  fi
  exit "$status"
}

grant() {
  local expires expires_zone sudoers service timer next host

  if [[ ! "$HOURS" =~ ^[1-9][0-9]?$ ]] || ((HOURS > MAX_HOURS)); then
    die "--hours must be a whole number from 1 to $MAX_HOURS"
  fi
  # The local account only: a directory entry of the same name is not enough.
  getent -s files passwd "$AGENT_USER" >/dev/null \
    || die "no local account $AGENT_USER on this host; this script never creates it (see the agent_access role)"
  command -v visudo >/dev/null || die "sudo is not installed on this host"

  expires="$(date -d "+${HOURS} hours" '+%Y-%m-%d %H:%M:%S')"
  expires_zone="$(date -d "$expires" '+%Z (UTC%:z)')"

  sudoers="# Managed by Ansible role agent_access
# Expires ${expires} via ${EXPIRY_UNIT}.timer
Defaults:${AGENT_USER} !requiretty
${AGENT_USER} ALL=(ALL:ALL) NOPASSWD: ALL"
  service="# Managed by Ansible role agent_access
[Unit]
Description=Remove temporary grumpyLab sudo grant for ${AGENT_USER}

[Service]
Type=oneshot
ExecStart=/bin/rm -f ${SUDOERS_FILE}"
  timer="# Managed by Ansible role agent_access
[Unit]
Description=Expire temporary grumpyLab sudo grant for ${AGENT_USER}

[Timer]
OnCalendar=${expires}
Persistent=true
AccuracySec=1min

[Install]
WantedBy=timers.target"

  # Nothing has changed yet when this fails.
  printf '%s\n' "$sudoers" | visudo -cf - >/dev/null || die "the sudoers file failed validation"

  if ! ((DRY_RUN)); then
    GRANTING=1
  fi
  run rm -f "$SUDOERS_FILE"
  put_file "${UNIT_DIR}/${EXPIRY_UNIT}.service" 0644 "$service"
  put_file "${UNIT_DIR}/${EXPIRY_UNIT}.timer" 0644 "$timer"
  run systemctl daemon-reload
  run systemctl enable "${EXPIRY_UNIT}.timer"
  run systemctl restart "${EXPIRY_UNIT}.timer"
  if ! ((DRY_RUN)); then
    next="$(systemctl show --property=NextElapseUSecRealtime --value "${EXPIRY_UNIT}.timer")"
    if [[ -z "$next" ]] || ! systemctl is-active --quiet "${EXPIRY_UNIT}.timer"; then
      die "the expiry timer is not running"
    fi
  fi
  put_file "$SUDOERS_FILE" 0440 "$sudoers"
  GRANTING=0

  host="$(hostname -f 2>/dev/null || hostname)"
  say "host:    $host"
  if ((DRY_RUN)); then
    say "result:  dry run, nothing changed; $AGENT_USER would get sudo for $HOURS h"
  else
    say "result:  $AGENT_USER has passwordless sudo for $HOURS h"
  fi
  say "expires: $expires $expires_zone"
  say "revoke:  make agent-access-sudo-revoke AGENT_SUDO_HOSTS=$host"
  say "         or here, as root: rm -f $SUDOERS_FILE; systemctl disable --now ${EXPIRY_UNIT}.timer"
}

revoke() {
  run rm -f "$SUDOERS_FILE"
  if ((DRY_RUN)) || [[ -e "${UNIT_DIR}/${EXPIRY_UNIT}.timer" ]]; then
    run systemctl disable --now "${EXPIRY_UNIT}.timer"
  fi
  run rm -f "${UNIT_DIR}/${EXPIRY_UNIT}.timer" "${UNIT_DIR}/${EXPIRY_UNIT}.service"
  run systemctl daemon-reload
  say "host:    $(hostname -f 2>/dev/null || hostname)"
  if ((DRY_RUN)); then
    say "result:  dry run, nothing changed; $AGENT_USER would lose sudo"
  else
    say "result:  $AGENT_USER has no sudo grant (root shells already open stay open)"
  fi
}

main() {
  while (($#)); do
    case "$1" in
      --hours) HOURS="${2:-}"; shift; (($# == 0)) || shift ;;
      --revoke) ACTION=revoke; shift ;;
      --dry-run) DRY_RUN=1; shift ;;
      -h|--help) usage; exit 0 ;;
      *) usage >&2; die "unknown option: $1" ;;
    esac
  done
  if [[ "$ACTION" == revoke && -n "$HOURS" ]]; then
    die "give --hours or --revoke, not both"
  fi
  [[ "$(id -u)" == 0 ]] || die "run as root"
  trap cleanup EXIT
  trap 'exit 129' HUP
  trap 'exit 130' INT
  trap 'exit 143' TERM
  "$ACTION"
}

main "$@"
