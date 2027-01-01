"""The core and configuration folders for Ansible, from scripts/checkout_paths.py.

Shared by the grumpylab_path lookup, the grumpylab_config inventory plugin and the
grumpylab_settings vars plugin, so that every play finds its configuration one way
(docs/specifications/data-specification.md#configuration-tree).
"""

from __future__ import annotations

import configparser
from pathlib import Path
import sys

from ansible import constants, context
from ansible.errors import AnsibleError

CORE = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(CORE / "scripts"))

import checkout_paths  # noqa: E402

# Runs that read the playbooks and the inventory but contact no host.
OFFLINE_OPTIONS = ("syntax", "listhosts", "listtasks", "listtags", "list", "host", "graph")


def offline() -> bool:
    args = context.CLIARGS
    return any(args.get(option) for option in OFFLINE_OPTIONS)


def require_loader() -> None:
    """Stop a run that wouldn't get its settings: an exported variable wins over ansible.cfg, and Ansible says nothing."""
    def said(name):
        return constants.config.get_config_value(name)

    ours = configparser.ConfigParser(interpolation=None)
    ours.read(CORE / "orchestration/ansible/ansible.cfg")
    order = [word.strip() for word in ours["defaults"]["precedence"].split(",")]
    for name, right in (
            ("ANSIBLE_VARS_ENABLED", "grumpylab_settings" in said("VARIABLE_PLUGINS_ENABLED")),
            ("ANSIBLE_VARS_PLUGINS", str(CORE / "orchestration/ansible/plugins/vars") in map(str, said("DEFAULT_VARS_PLUGIN_PATH"))),
            ("ANSIBLE_PRECEDENCE", list(said("VARIABLE_PRECEDENCE")) == order)):
        if not right:
            raise AnsibleError(f"The settings of the configuration would be missing or in the wrong order: this run's Ansible doesn't use "
                               f"what orchestration/ansible/ansible.cfg of this checkout says. Is {name} or ANSIBLE_CONFIG set? Unset it. Nothing was changed.")


def tree() -> checkout_paths.Tree:
    """This core and its configuration tree. A run that may contact a host gets no example, and never goes on without the loader."""
    try:
        config = checkout_paths.config_dir()
        if not offline():
            checkout_paths.require_live(config)
            require_loader()
    except checkout_paths.ConfigError as exc:
        raise AnsibleError(str(exc.code)) from None
    return checkout_paths.Tree(CORE, config)


def keys() -> str:
    """The configuration's key folder (checkout_paths.secrets_dir), its main checkout's."""
    tree()  # the same refusals as for a path
    try:
        return str(checkout_paths.secrets_dir(CORE))
    except checkout_paths.ConfigError as exc:
        raise AnsibleError(str(exc.code)) from None


def path(relative: str) -> str:
    """A repository path in the tree it belongs to (checkout_paths.Tree); a link that leads out of the configuration is refused."""
    try:
        checkout_paths.side(relative)  # a repository path: not absolute, not across both sides
        return str(tree() / relative)
    except ValueError as exc:
        raise AnsibleError(str(exc)) from None
    except checkout_paths.ConfigError as exc:
        raise AnsibleError(str(exc.code)) from None
