# shellcheck shell=bash
# Path helpers shared by repository scripts.

# grumpylab_secrets_dir ROOT: the key folder for a checkout. A git worktree
# always uses the main checkout's; the rule is in scripts/checkout_paths.py.
grumpylab_secrets_dir() {
  python3 "$(dirname "${BASH_SOURCE[0]}")/../checkout_paths.py" secrets-dir "$1"
}

# grumpylab_agent_keys_dir ROOT: the folder of the agent SSH keys, the checkout's
# or an agent host's fetched set; it fails, with a message, for a set that can't
# be used. The rule is in scripts/checkout_paths.py.
grumpylab_agent_keys_dir() {
  python3 "$(dirname "${BASH_SOURCE[0]}")/../checkout_paths.py" agent-keys-dir "$1"
}

# grumpylab_live_config_dir: the configuration tree (GRUMPYLAB_CONFIG_DIR, or this
# checkout when unset) for a script that reaches a live system. It fails, with a
# message, for a wrong value or an example; the rule is in scripts/checkout_paths.py.
grumpylab_live_config_dir() {
  python3 "$(dirname "${BASH_SOURCE[0]}")/../checkout_paths.py" live-config-dir
}
