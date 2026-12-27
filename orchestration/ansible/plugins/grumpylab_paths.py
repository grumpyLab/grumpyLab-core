"""The core and configuration folders for Ansible, from scripts/checkout_paths.py.

Shared by the grumpylab_path lookup and the grumpylab_config inventory plugin,
so that every play finds its configuration one way
(docs/data-specification.md#configuration-tree).
"""

from __future__ import annotations

from pathlib import Path
import sys

from ansible import context
from ansible.errors import AnsibleError

CORE = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(CORE / "scripts"))

import checkout_paths  # noqa: E402

# Runs that read the playbooks and the inventory but contact no host.
OFFLINE_OPTIONS = ("syntax", "listhosts", "listtasks", "listtags", "list", "host", "graph")


def offline() -> bool:
    args = context.CLIARGS
    return any(args.get(option) for option in OFFLINE_OPTIONS)


def tree() -> checkout_paths.Tree:
    """This core and its configuration tree; an example only for a run that contacts no host."""
    try:
        config = checkout_paths.config_dir()
        if not offline():
            checkout_paths.require_live(config)
    except checkout_paths.ConfigError as exc:
        raise AnsibleError(str(exc.code)) from None
    return checkout_paths.Tree(CORE, config)


def path(relative: str) -> str:
    """A repository path in the tree it belongs to (checkout_paths.side).

    One of the configuration's leads to one of its files, links followed, as in every check (checkout_paths.outside_links).
    """
    try:
        side = checkout_paths.side(relative)  # a repository path: not absolute, not across both sides
        both = tree()
        found = both / relative
    except ValueError as exc:
        raise AnsibleError(str(exc)) from None
    if side == "config":
        target = checkout_paths.link_target(both.config, found)
        if target is None or not checkout_paths.of_the_configuration(target) or target.suffix != Path(relative).suffix:
            raise AnsibleError(f"{relative} is a link that doesn't lead to one of the configuration's files")
    return str(found)
