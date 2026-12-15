#!/usr/bin/env bash
set -euo pipefail

CORE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# Reads the live zone, so an example configuration is refused (scripts/checkout_paths.py).
CONFIG_DIR="$(python3 "$CORE_DIR/scripts/checkout_paths.py" live-config-dir)"
CONFIG_FILE="${1:-$CONFIG_DIR/services/dns/config.yaml}"
OUTPUT_DIR="${2:-$CONFIG_DIR/services/dns/zones}"
# The public zone and its provider, from the configuration's service defaults.
DEFAULTS="$CONFIG_DIR/metadata/config/shared/defaults/services.yaml"
read -r ZONE PROVIDER < <(python3 -c 'import sys, yaml
d = yaml.safe_load(open(sys.argv[1]))["defaults"]
print(d["public_domain"], d["dns_provider_public"])' "$DEFAULTS")

if [[ -z "${GRUMPYLAB_TOOLBOX:-}" && -x "$CORE_DIR/.venv/bin/octodns-dump" ]]; then
  "$CORE_DIR/.venv/bin/octodns-dump" --config-file "$CONFIG_FILE" --output-dir="$OUTPUT_DIR" "$ZONE." "$PROVIDER" || true
elif command -v octodns-dump >/dev/null 2>&1; then
  octodns-dump --config-file "$CONFIG_FILE" --output-dir="$OUTPUT_DIR" "$ZONE." "$PROVIDER" || true
else
  echo "octodns-dump not found. Install dependencies from services/dns/requirements.txt first." >&2
  exit 1
fi

cat <<'EOF'
Review the dumped records carefully before planning or applying changes.
EOF
