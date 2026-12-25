#!/usr/bin/env bash
set -euo pipefail

if [[ "${GRUMPYLAB_TOOLBOX:-}" != 1 ]]; then
  echo "dns-migrate.sh runs only in the toolbox. Use: scripts/toolbox make dns-migrate" >&2
  exit 1
fi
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

if ! command -v octodns-dump >/dev/null 2>&1; then
  echo "The toolbox image lacks octodns-dump; run make bootstrap-recreate on the host." >&2
  exit 1
fi
octodns-dump --config-file "$CONFIG_FILE" --output-dir="$OUTPUT_DIR" "$ZONE." "$PROVIDER" || true

cat <<'EOF'
Review the dumped records carefully before planning or applying changes.
EOF
