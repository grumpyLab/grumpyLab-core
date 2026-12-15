#!/usr/bin/env bash
# Seed (or remove) a temporary root login for the agent-rw key on hypervisors,
# using the jump host's existing root SSH trust.
#
# Requires the agent-rw account on the jump host with an active sudo grant
# (scripts/bootstrap-agent-jump-host.sh --role rw --sudo-hours N). The seeded key is
# accepted only from the jump host and expires after --expiry; the
# bootstrap-agent-access.yml playbook removes it when it finishes.
set -euo pipefail

SCRIPT_NAME="$(basename "$0")"
KEY_FILE=""
JUMP=""
JUMP_ADDRESS=""
HOSTS=()
EXPIRY=""
MODE="add"
KNOWN_HOSTS=""

usage() {
  cat <<EOF
Usage: $SCRIPT_NAME --key PRIVATE_KEY --jump USER@HOST --jump-address ADDR --host ADDR [--host ADDR ...] [options]

  --key FILE            agent-rw private key; FILE.pub must exist
  --jump USER@HOST      Jump host login (the agent-rw account)
  --jump-address ADDR   Jump host address as seen by targets (sshd from=)
  --host ADDR           Target hypervisor address (repeatable)
  --known-hosts FILE    Pinned host keys for the jump host (strict checking);
                        the jump host's root known_hosts pins the targets
  --expiry YYYYMMDD     Root key expiry (default: tomorrow, UTC)
  --remove              Remove the seeded key instead of adding it
EOF
}

die() { printf '[%s] ERROR: %s\n' "$SCRIPT_NAME" "$*" >&2; exit 1; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --key) KEY_FILE="${2:-}"; shift 2 ;;
    --jump) JUMP="${2:-}"; shift 2 ;;
    --jump-address) JUMP_ADDRESS="${2:-}"; shift 2 ;;
    --host) HOSTS+=("${2:-}"); shift 2 ;;
    --expiry) EXPIRY="${2:-}"; shift 2 ;;
    --remove) MODE="remove"; shift ;;
    --known-hosts) KNOWN_HOSTS="${2:-}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown option: $1" ;;
  esac
done

[[ -r "$KEY_FILE" && -r "${KEY_FILE}.pub" ]] || die "--key must name a readable private key with a .pub file"
[[ "$JUMP" =~ ^[a-z_][a-z0-9_-]*@[A-Za-z0-9.-]+$ ]] || die "--jump must be USER@HOST"
[[ "$JUMP_ADDRESS" =~ ^[0-9A-Fa-f:.]+$ ]] || die "--jump-address must be an IP address"
[[ ${#HOSTS[@]} -gt 0 ]] || die "at least one --host is required"
[[ -r "$KNOWN_HOSTS" ]] || die "--known-hosts must name a readable known_hosts file"
for host in "${HOSTS[@]}"; do
  [[ "$host" =~ ^[A-Za-z0-9.:-]+$ ]] || die "invalid --host: $host"
done
if [[ -z "$EXPIRY" ]]; then
  EXPIRY="$(date -u -d '+1 day' +%Y%m%d 2>/dev/null || date -u -v+1d +%Y%m%d)"
fi
[[ "$EXPIRY" =~ ^[0-9]{8}$ ]] || die "--expiry must be YYYYMMDD"

read -r key_type key_body _ <"${KEY_FILE}.pub"
[[ "$key_type" =~ ^(ssh-ed25519|ecdsa-sha2-nistp(256|384|521)|ssh-rsa)$ && "$key_body" =~ ^[A-Za-z0-9+/=]+$ ]] \
  || die "${KEY_FILE}.pub is not a public key"
line="from=\"${JUMP_ADDRESS}\",expiry-time=\"${EXPIRY}\",no-agent-forwarding,no-X11-forwarding ${key_type} ${key_body} agent-rw@grumpylab-root-bootstrap"
target_file="/root/.ssh/authorized_keys"

# Commands run as root on the target. Proxmox links authorized_keys into
# /etc/pve, so edit the file in place rather than replacing it.
if [[ "$MODE" == "add" ]]; then
  node_cmd="umask 077; mkdir -p /root/.ssh; touch $target_file; if grep -qF -- $(printf %q "$key_body") $target_file; then echo present; else printf '%s\n' $(printf %q "$line") >> $target_file && echo added; fi"
else
  node_cmd="if grep -qF -- $(printf %q "$key_body") $target_file; then t=\$(mktemp) && grep -vF -- $(printf %q "$key_body") $target_file > \"\$t\"; cat \"\$t\" > $target_file; rm -f \"\$t\"; echo removed; else echo absent; fi"
fi

ssh_opts=(-i "$KEY_FILE" -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes
  -o UserKnownHostsFile="$KNOWN_HOSTS" -o GlobalKnownHostsFile=/dev/null)
for host in "${HOSTS[@]}"; do
  jump_cmd="sudo -n ssh -o BatchMode=yes -o StrictHostKeyChecking=yes root@$(printf %q "$host") $(printf %q "$node_cmd")"
  printf '[%s] %s %s: ' "$SCRIPT_NAME" "$MODE" "$host"
  # The command is quoted here on purpose and runs on the jump host.
  # shellcheck disable=SC2029
  ssh "${ssh_opts[@]}" "$JUMP" "$jump_cmd"
done
