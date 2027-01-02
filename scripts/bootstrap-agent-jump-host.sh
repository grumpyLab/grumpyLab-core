#!/usr/bin/env bash
# Bootstrap a grumpyLab agent account on the primary jump host.
#
# Roles: agent-ro (Tier 1, never sudo) and agent-rw (Tiers 2-3, time-boxed
# sudo). Run once per account. Creates a local account whose UID/GID match its LDAP placeholder, with its
# home under /local/home (never an NFS home), installs the agent's public key
# in a root-owned file, restricted to the agent's source address, and for rw optionally grants time-boxed
# passwordless sudo that removes itself, even across reboots.
#
# Run as root on the jump host; --dry-run prints every change without making it.
# See --help for options and docs/specifications/technical-specification.md#agent-execution-and-access.
set -euo pipefail

# Not from $0: piped to `bash -s`, that is bash.
SCRIPT_NAME="bootstrap-agent-jump-host.sh"
MANAGED_MARKER="Managed by grumpyLab ${SCRIPT_NAME}"

AGENT_ROLE=""
AGENT_USER=""
AGENT_UID=""
AGENT_GID=""
GID_SOURCE=""
PUBKEY_FILE=""
SOURCE_CIDR=""
NO_SOURCE_RESTRICTION=0
HOME_BASE="/local/home"
SHELL_PATH="/bin/bash"
KEY_EXPIRY=""
SUDO_HOURS=0
SKIP_LDAP_CHECK=0
ACTION="setup"
DRY_RUN=0
# Root-owned keys, one file per account; the same path as the agent_access role.
ROOT_KEYS_DIR="/etc/ssh/authorized_keys.d"
SSHD_CONFIG="/etc/ssh/sshd_config"

usage() {
  cat <<EOF
Usage: $SCRIPT_NAME --role ro|rw --pubkey FILE --source CIDR [options]
       $SCRIPT_NAME --role ro|rw --revoke-sudo
       $SCRIPT_NAME --role ro|rw --disable

Setup options:
  --role ro|rw             ro: read-only, system logs included, never sudo;
                           rw: may get --sudo-hours
  --user NAME              Account name (default: agent-ROLE)
  --uid N                  Expected UID; must match the LDAP placeholder when one
                           is visible. Required with --skip-ldap-check.
  --gid N                  Primary GID (default: placeholder GID, else the UID)
  --pubkey FILE            Agent SSH public key, one line; two while it is renewed
  --source CIDR[,CIDR]     Addresses allowed to use the key (sshd from= option),
                           e.g. the WireGuard peer address as seen by this host
  --no-source-restriction  Allow the key from any address (not recommended)
  --home-base DIR          Parent of local homes (default: /local/home)
  --shell PATH             Login shell (default: /bin/bash)
  --key-expiry YYYYMMDD    Key stops working after this date (OpenSSH 8.2+)
  --sudo-hours N           rw only: grant passwordless sudo for N hours (1-72), removed
                           automatically by a persistent systemd timer
  --skip-ldap-check        Proceed when no LDAP placeholder is visible via NSS
  --dry-run                Print changes without making them

Revocation:
  --revoke-sudo            Remove the sudo grant and its expiry timer now
  --disable                Remove sudo, expire the account, set a nologin shell and
                           remove its keys; the account and its UID stay
                           reserved (to enable it again: usermod --expiredate '' --shell
                           /bin/bash, then setup)
EOF
}

log() { printf '[%s] %s\n' "$SCRIPT_NAME" "$*"; }
warn() { printf '[%s] WARNING: %s\n' "$SCRIPT_NAME" "$*" >&2; }
die() { printf '[%s] ERROR: %s\n' "$SCRIPT_NAME" "$*" >&2; exit 1; }

run() {
  if ((DRY_RUN)); then
    printf '[dry-run]'
    printf ' %q' "$@"
    printf '\n'
  else
    "$@"
  fi
}

# Install CONTENT at PATH with MODE and OWNER:GROUP, atomically.
put_file() {
  local path="$1" mode="$2" owner="$3" group="$4" content="$5" tmp
  if ((DRY_RUN)); then
    printf '[dry-run] write %s (mode %s, %s:%s):\n%s\n' "$path" "$mode" "$owner" "$group" "$content"
    return
  fi
  tmp="$(mktemp "$(dirname "$path")/.${SCRIPT_NAME}.XXXXXX")"
  printf '%s\n' "$content" >"$tmp"
  chown "$owner:$group" "$tmp"
  chmod "$mode" "$tmp"
  mv -f "$tmp" "$path"
}

# Run a command as the agent account. Writes inside its home go through this, so
# that a symlink the account planted there leads nowhere it couldn't write itself.
as_agent() {
  setpriv --reuid="$AGENT_UID" --regid="$AGENT_GID" --clear-groups -- "$@"
}

# Refuse a home or .ssh that the account could have pointed elsewhere: root
# never writes through it, and an operator looks before anything changes.
check_agent_home() {
  local path
  for path in "$HOME_DIR" "$HOME_DIR/.ssh"; do
    [[ -e "$path" || -L "$path" ]] || continue
    [[ ! -L "$path" ]] || die "$path is a symlink; nothing was changed. Look at it and replace it with a directory by hand."
    [[ -d "$path" ]] || die "$path is not a directory; nothing was changed."
    [[ "$(stat -c %u "$path")" == "$AGENT_UID" ]] || die "$path is not owned by UID $AGENT_UID; nothing was changed."
  done
}

# Append LINE to an account database through vipw/vigr so the shadow-utils
# locking and backups apply. Unlike useradd/groupadd, this works when the name
# is already visible from LDAP through NSS (the placeholder convention).
append_account_line() {
  local tool="$1" flag="$2" line="$3" helper
  if ((DRY_RUN)); then
    printf '[dry-run] %s %s: append %s\n' "$tool" "$flag" "$line"
    return
  fi
  helper="$(mktemp)"
  # shellcheck disable=SC2016  # expanded by the helper, not here
  printf '#!/bin/sh\nprintf "%%s\\n" "$GRUMPYLAB_APPEND_LINE" >>"$1"\n' >"$helper"
  chmod 0700 "$helper"
  if [[ -n "$flag" ]]; then
    GRUMPYLAB_APPEND_LINE="$line" EDITOR="$helper" VISUAL="$helper" "$tool" "$flag" </dev/null >/dev/null
  else
    GRUMPYLAB_APPEND_LINE="$line" EDITOR="$helper" VISUAL="$helper" "$tool" </dev/null >/dev/null
  fi
  rm -f "$helper"
}

files_passwd() { getent -s files passwd "$1" || true; }
files_group() { getent -s files group "$1" || true; }

parse_args() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --role) AGENT_ROLE="${2:-}"; shift 2 ;;
      --user) AGENT_USER="${2:-}"; shift 2 ;;
      --uid) AGENT_UID="${2:-}"; shift 2 ;;
      --gid) AGENT_GID="${2:-}"; GID_SOURCE="argument"; shift 2 ;;
      --pubkey) PUBKEY_FILE="${2:-}"; shift 2 ;;
      --source) SOURCE_CIDR="${2:-}"; shift 2 ;;
      --no-source-restriction) NO_SOURCE_RESTRICTION=1; shift ;;
      --home-base) HOME_BASE="${2:-}"; shift 2 ;;
      --shell) SHELL_PATH="${2:-}"; shift 2 ;;
      --key-expiry) KEY_EXPIRY="${2:-}"; shift 2 ;;
      --sudo-hours) SUDO_HOURS="${2:-}"; shift 2 ;;
      --skip-ldap-check) SKIP_LDAP_CHECK=1; shift ;;
      --revoke-sudo) ACTION="revoke-sudo"; shift ;;
      --disable) ACTION="disable"; shift ;;
      --dry-run) DRY_RUN=1; shift ;;
      -h|--help) usage; exit 0 ;;
      *) die "unknown option: $1 (see --help)" ;;
    esac
  done
}

validate_common() {
  [[ $EUID -eq 0 ]] || die "run as root, for example with sudo"
  [[ "$AGENT_ROLE" == ro || "$AGENT_ROLE" == rw ]] || die "--role must be ro or rw"
  [[ -n "$AGENT_USER" ]] || AGENT_USER="agent-${AGENT_ROLE}"
  [[ "$AGENT_USER" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || die "invalid --user: $AGENT_USER"
  SUDOERS_FILE="/etc/sudoers.d/90-grumpylab-${AGENT_USER}"
  SSHD_DROPIN="/etc/ssh/sshd_config.d/10-grumpylab-agent-${AGENT_USER}.conf"
  EXPIRY_UNIT="grumpylab-${AGENT_USER}-sudo-expiry"
}

validate_setup() {
  [[ -n "$PUBKEY_FILE" ]] || die "--pubkey is required"
  [[ -r "$PUBKEY_FILE" ]] || die "cannot read public key: $PUBKEY_FILE"
  local key
  PUBKEYS=()
  while IFS= read -r key || [[ -n "$key" ]]; do
    [[ "$key" =~ [^[:space:]] ]] || continue
    [[ "$key" =~ ^(ssh-ed25519|ecdsa-sha2-nistp(256|384|521)|ssh-rsa|sk-ssh-ed25519@openssh.com)\ [A-Za-z0-9+/=]+(\ .*)?$ ]] \
      || die "public key must start with a key type; do not pass a private key or options"
    PUBKEYS+=("$key")
  done <"$PUBKEY_FILE"
  ((${#PUBKEYS[@]} == 1 || ${#PUBKEYS[@]} == 2)) || die "public key file must contain one key, or two while it is renewed"
  ssh-keygen -lf "$PUBKEY_FILE" >/dev/null 2>&1 || die "ssh-keygen cannot parse $PUBKEY_FILE"

  if ((NO_SOURCE_RESTRICTION)); then
    [[ -z "$SOURCE_CIDR" ]] || die "use either --source or --no-source-restriction"
    warn "the key will be accepted from any address"
  else
    [[ -n "$SOURCE_CIDR" ]] || die "--source is required (or --no-source-restriction)"
    [[ "$SOURCE_CIDR" =~ ^[0-9A-Fa-f:.,/]+$ ]] || die "invalid --source: $SOURCE_CIDR"
  fi

  if [[ -n "$KEY_EXPIRY" ]]; then
    [[ "$KEY_EXPIRY" =~ ^[0-9]{8}$ ]] || die "--key-expiry must be YYYYMMDD"
  fi
  if [[ ! "$SUDO_HOURS" =~ ^[0-9]+$ ]] || ((SUDO_HOURS > 72)); then
    die "--sudo-hours must be 0-72"
  fi
  [[ "$AGENT_ROLE" == rw ]] || ((SUDO_HOURS == 0)) || die "ro accounts never receive sudo"
  if ((SUDO_HOURS > 0)); then
    command -v systemctl >/dev/null 2>&1 || die "--sudo-hours needs systemd for the expiry timer"
    command -v visudo >/dev/null 2>&1 || die "--sudo-hours needs sudo (visudo not found)"
  fi
  [[ "$HOME_BASE" == /* ]] || die "--home-base must be absolute"
  [[ -x "$SHELL_PATH" ]] || die "shell not found: $SHELL_PATH"
  [[ -z "$AGENT_UID" || "$AGENT_UID" =~ ^[0-9]+$ ]] || die "--uid must be numeric"
  [[ -z "$AGENT_GID" || "$AGENT_GID" =~ ^[0-9]+$ ]] || die "--gid must be numeric"
}

# Decide UID/GID from the local entry, else the LDAP placeholder, else arguments.
resolve_identity() {
  local local_pw nss_pw uid gid
  local_pw="$(files_passwd "$AGENT_USER")"
  nss_pw="$(getent passwd "$AGENT_USER" || true)"

  if [[ -n "$local_pw" ]]; then
    IFS=: read -r _ _ uid gid _ HOME_DIR _ <<<"$local_pw"
    [[ -z "$AGENT_UID" || "$AGENT_UID" == "$uid" ]] || die "local $AGENT_USER has UID $uid, not $AGENT_UID"
    AGENT_UID="$uid"
    [[ -z "$AGENT_GID" || "$AGENT_GID" == "$gid" ]] || die "local $AGENT_USER has GID $gid, not $AGENT_GID"
    AGENT_GID="$gid"; GID_SOURCE="local"
    LOCAL_EXISTS=1
    log "local account $AGENT_USER exists (UID $AGENT_UID, GID $AGENT_GID); updating access only"
  elif [[ -n "$nss_pw" ]]; then
    IFS=: read -r _ _ uid gid _ <<<"$nss_pw"
    [[ -z "$AGENT_UID" || "$AGENT_UID" == "$uid" ]] \
      || die "LDAP placeholder $AGENT_USER has UID $uid, not $AGENT_UID; fix one of them first"
    AGENT_UID="$uid"
    if [[ -z "$AGENT_GID" ]]; then AGENT_GID="$gid"; GID_SOURCE="placeholder"; fi
    LOCAL_EXISTS=0
    log "found directory placeholder for $AGENT_USER (UID $AGENT_UID, GID $gid)"
  else
    ((SKIP_LDAP_CHECK)) || die "no LDAP placeholder for $AGENT_USER is visible via NSS. Create the placeholder first to reserve the UID, or pass --skip-ldap-check with --uid."
    [[ -n "$AGENT_UID" ]] || die "--uid is required with --skip-ldap-check"
    LOCAL_EXISTS=0
    warn "no placeholder found; using UID $AGENT_UID. Reserve it in LDAP to prevent collisions."
  fi

  if [[ -z "$AGENT_GID" ]]; then AGENT_GID="$AGENT_UID"; GID_SOURCE="default"; fi
  ((AGENT_UID >= 1000)) || die "UID $AGENT_UID is in the system range; use a reserved UID >= 1000"
  [[ "${LOCAL_EXISTS}" == 1 ]] || HOME_DIR="${HOME_BASE%/}/${AGENT_USER}"
}

check_collisions() {
  local uid_owner gid_name name_gid
  uid_owner="$(getent passwd "$AGENT_UID" | cut -d: -f1 || true)"
  [[ -z "$uid_owner" || "$uid_owner" == "$AGENT_USER" ]] || die "UID $AGENT_UID is already used by $uid_owner"

  gid_name="$(getent group "$AGENT_GID" | cut -d: -f1 || true)"
  name_gid="$(getent group "$AGENT_USER" | cut -d: -f3 || true)"
  if [[ -n "$gid_name" && "$gid_name" != "$AGENT_USER" && "$GID_SOURCE" != "placeholder" && "$GID_SOURCE" != "local" ]]; then
    die "GID $AGENT_GID is already used by group $gid_name"
  fi
  if [[ -n "$name_gid" && "$name_gid" != "$AGENT_GID" && -z "$(files_passwd "$AGENT_USER")" && "$GID_SOURCE" != "placeholder" ]]; then
    die "group $AGENT_USER already exists with GID $name_gid, not $AGENT_GID"
  fi
  PRIMARY_GROUP="${gid_name:-$AGENT_USER}"
  # Create a local group only when the GID belongs to no group or to the
  # agent's own placeholder group.
  if [[ -z "$(files_group "$AGENT_GID")" && ( -z "$gid_name" || "$gid_name" == "$AGENT_USER" ) ]]; then
    CREATE_GROUP=1
  else
    CREATE_GROUP=0
  fi
}

check_home_base() {
  local fstype
  fstype="$(findmnt -n -o FSTYPE -T "$HOME_BASE" 2>/dev/null || true)"
  [[ "$fstype" != nfs* ]] || die "$HOME_BASE is on $fstype; agent homes must be local"
}

create_account() {
  local days
  days=$(( $(date +%s) / 86400 ))
  if ((CREATE_GROUP)); then
    append_account_line vigr "" "${AGENT_USER}:x:${AGENT_GID}:"
    [[ ! -e /etc/gshadow ]] || append_account_line vigr -s "${AGENT_USER}:!::"
    log "created local group $AGENT_USER (GID $AGENT_GID)"
  fi
  if [[ "$LOCAL_EXISTS" != 1 ]]; then
    append_account_line vipw "" "${AGENT_USER}:x:${AGENT_UID}:${AGENT_GID}:grumpyLab automation agent (${AGENT_ROLE}):${HOME_DIR}:${SHELL_PATH}"
    # "*" disables password login without marking the account locked, so
    # public-key login works with or without PAM.
    append_account_line vipw -s "${AGENT_USER}:*:${days}:0:99999:7:::"
    log "created local account $AGENT_USER (UID $AGENT_UID) with home $HOME_DIR"
  fi
}

setup_home_and_key() {
  local options=() prefix
  run install -d -m 0755 -o root -g root "$HOME_BASE"
  if [[ ! -d "$HOME_DIR" ]]; then
    # Root fills the new home while root still owns it; the account gets it afterwards.
    run install -d -m 0700 -o root -g root "$HOME_DIR"
    [[ ! -d /etc/skel ]] || run cp -a /etc/skel/. "$HOME_DIR/"
    run chown -R "$AGENT_UID:$AGENT_GID" "$HOME_DIR"
    # Copying skel/. also copies its directory mode; set 0750.
    run chmod 0750 "$HOME_DIR"
  fi
  check_agent_home

  ((NO_SOURCE_RESTRICTION)) || options+=("from=\"${SOURCE_CIDR}\"")
  [[ -z "$KEY_EXPIRY" ]] || options+=("expiry-time=\"${KEY_EXPIRY}\"")
  options+=(no-agent-forwarding no-X11-forwarding)
  prefix="$(IFS=,; printf '%s' "${options[*]}") "
  install_root_keys "# ${MANAGED_MARKER}; replaced on each run
$(printf '%s\n' "${PUBKEYS[@]/#/$prefix}")"
  log "installed $(ssh-keygen -lf "$PUBKEY_FILE" | awk '{print $2}' | paste -sd ' ' -)"
}

# agent-ro reads the system logs through the host's own groups, as the agent_access
# role sets it (docs/specifications/access-specification.md#agent-access-requirements).
add_log_groups() {
  local group
  [[ "$AGENT_ROLE" == ro ]] || return 0
  for group in systemd-journal adm; do
    [[ -n "$(files_group "$group")" ]] || continue
    run usermod --append --groups "$group" "$AGENT_USER"
    log "$AGENT_USER reads logs through the group $group"
  done
}

# The keys and their options live in a root-owned file that sshd reads for this
# account alone, so the account can change neither (config-private#378). The key
# file comes first and the drop-in that points sshd at it second, checked with
# sshd -t before the reload, so no login is lost on the switch. An earlier
# ~/.ssh/authorized_keys stays where it is, unread; removing the drop-in and
# reloading sshd goes back to it.
install_root_keys() {
  local content="$1"
  local previous=""
  grep -Eq '^[[:space:]]*Include[[:space:]]+/etc/ssh/sshd_config\.d/\*\.conf' "$SSHD_CONFIG" \
    || die "$SSHD_CONFIG does not include /etc/ssh/sshd_config.d/*.conf; nothing was changed"
  [[ ! -L "$ROOT_KEYS_DIR" ]] || die "$ROOT_KEYS_DIR is a symlink; nothing was changed"
  run install -d -m 0755 -o root -g root "$ROOT_KEYS_DIR"
  put_file "$ROOT_KEYS_DIR/$AGENT_USER" 0644 root root "$content"
  [[ ! -f "$SSHD_DROPIN" ]] || previous="$(cat "$SSHD_DROPIN")"
  put_file "$SSHD_DROPIN" 0644 root root "# ${MANAGED_MARKER}
Match User ${AGENT_USER}
    AuthorizedKeysFile ${ROOT_KEYS_DIR}/%u"
  ((DRY_RUN)) && return
  if ! sshd -t; then
    if [[ -n "$previous" ]]; then
      put_file "$SSHD_DROPIN" 0644 root root "$previous"
    else
      rm -f "$SSHD_DROPIN"
    fi
    die "sshd -t refused the configuration; $SSHD_DROPIN is as it was and sshd was not reloaded"
  fi
  systemctl reload ssh 2>/dev/null || systemctl reload sshd
  log "sshd reads ${AGENT_USER}'s keys from $ROOT_KEYS_DIR/$AGENT_USER only"
}

revoke_sudo() {
  run systemctl disable --now "${EXPIRY_UNIT}.timer" 2>/dev/null || true
  run rm -f "/etc/systemd/system/${EXPIRY_UNIT}.timer" "/etc/systemd/system/${EXPIRY_UNIT}.service"
  run systemctl daemon-reload || true
  run rm -f "$SUDOERS_FILE"
  log "sudo grant for $AGENT_USER removed"
}

disable_account() {
  local entry
  entry="$(files_passwd "$AGENT_USER")"
  [[ -n "$entry" ]] || die "no local account $AGENT_USER"
  IFS=: read -r _ _ AGENT_UID AGENT_GID _ HOME_DIR _ <<<"$entry"
  # Lock the account first, whatever its home looks like, so nothing the account
  # placed there can stop it: an expired account logs in with no key, and a
  # nologin shell runs nothing.
  run usermod --expiredate 1 --shell /usr/sbin/nologin "$AGENT_USER"
  # The root-owned key file goes; the drop-in stays, so an old file in the home
  # is not read again.
  run rm -f "$ROOT_KEYS_DIR/$AGENT_USER"
  if (check_agent_home); then
    run as_agent rm -f "$HOME_DIR/.ssh/authorized_keys"
  else
    warn "$HOME_DIR/.ssh/authorized_keys was left in place (see above); sshd doesn't read it and the account is locked"
  fi
  log "$AGENT_USER disabled; account and UID remain reserved"
}

grant_sudo() {
  local expires tmp
  expires="$(date -d "+${SUDO_HOURS} hours" '+%Y-%m-%d %H:%M:%S')"
  tmp="$(mktemp)"
  printf '# %s\n# Expires %s via %s.timer\nDefaults:%s !requiretty\n%s ALL=(ALL:ALL) NOPASSWD: ALL\n' \
    "$MANAGED_MARKER" "$expires" "$EXPIRY_UNIT" "$AGENT_USER" "$AGENT_USER" >"$tmp"
  visudo -cqf "$tmp" || { rm -f "$tmp"; die "generated sudoers file failed validation"; }

  put_file "/etc/systemd/system/${EXPIRY_UNIT}.service" 0644 root root "# ${MANAGED_MARKER}
[Unit]
Description=Remove temporary grumpyLab sudo grant for ${AGENT_USER}

[Service]
Type=oneshot
ExecStart=/bin/rm -f ${SUDOERS_FILE}"
  put_file "/etc/systemd/system/${EXPIRY_UNIT}.timer" 0644 root root "# ${MANAGED_MARKER}
[Unit]
Description=Expire temporary grumpyLab sudo grant for ${AGENT_USER}

[Timer]
OnCalendar=${expires}
Persistent=true
AccuracySec=1min

[Install]
WantedBy=timers.target"
  run systemctl daemon-reload
  run systemctl enable --now "${EXPIRY_UNIT}.timer"
  # Install the grant only after its expiry timer is active.
  if ((DRY_RUN)); then
    printf '[dry-run] install %s:\n' "$SUDOERS_FILE"; cat "$tmp"
  else
    install -m 0440 -o root -g root "$tmp" "$SUDOERS_FILE"
  fi
  rm -f "$tmp"
  log "passwordless sudo for $AGENT_USER until $expires"
}

report_sshd() {
  local addr
  command -v sshd >/dev/null 2>&1 || { warn "sshd not found; skipping effective-config check"; return; }
  addr="127.0.0.1"
  ((NO_SOURCE_RESTRICTION)) || addr="${SOURCE_CIDR%%[/,]*}"
  log "effective sshd settings for $AGENT_USER from $addr:"
  sshd -T -C "user=${AGENT_USER},host=$(hostname -f 2>/dev/null || hostname),addr=${addr}" 2>/dev/null \
    | grep -Ei '^(allowtcpforwarding|allowusers|allowgroups|denyusers|denygroups|pubkeyauthentication|authorizedkeysfile|usepam) ' \
    | sed 's/^/    /' || warn "could not evaluate sshd configuration"
  if grep -qiE '^allowtcpforwarding (no|remote)$' <<<"$(sshd -T -C "user=${AGENT_USER},host=localhost,addr=${addr}" 2>/dev/null)"; then
    warn "AllowTcpForwarding blocks local forwarding; ProxyJump through this host will not work"
  fi
}

summary() {
  cat <<EOF

[$SCRIPT_NAME] Summary
  account:      $AGENT_USER ($AGENT_ROLE)  UID $AGENT_UID  GID $AGENT_GID ($PRIMARY_GROUP)
  home:         $HOME_DIR
  key source:   $( ((NO_SOURCE_RESTRICTION)) && echo any || echo "$SOURCE_CIDR")
  key expiry:   ${KEY_EXPIRY:-none}
  sudo:         $( ((SUDO_HOURS > 0)) && echo "${SUDO_HOURS}h (timer ${EXPIRY_UNIT}.timer)" || echo "not granted by this run")

To undo it, run this script again, the way you ran it now, with:
  revoke sudo:  --role $AGENT_ROLE --revoke-sudo --user $AGENT_USER
  disable:      --role $AGENT_ROLE --disable --user $AGENT_USER
EOF
}

main() {
  parse_args "$@"
  validate_common
  case "$ACTION" in
    revoke-sudo)
      revoke_sudo
      ;;
    disable)
      revoke_sudo
      disable_account
      ;;
    setup)
      validate_setup
      resolve_identity
      check_collisions
      check_home_base
      create_account
      setup_home_and_key
      add_log_groups
      if ((SUDO_HOURS > 0)); then
        grant_sudo
      elif [[ -e "$SUDOERS_FILE" ]]; then
        warn "an earlier sudo grant is still present ($SUDOERS_FILE); use --revoke-sudo to remove it now"
      fi
      report_sshd
      summary
      ;;
  esac
}

# Sourced by the tests for its functions; run, it does the work. Piped to
# `bash -s` (as the runbook does over ssh) there is no BASH_SOURCE, so $0 stands in.
if [[ "${BASH_SOURCE[0]:-$0}" == "$0" ]]; then
  main "$@"
fi
