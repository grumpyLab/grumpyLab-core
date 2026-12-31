"""Fetch a catalog secret at the moment a tool needs it (docs/specifications/technical-specification.md#runtime-retrieval).

A value set in the environment, or in .env, always wins. A key that is in
neither comes from the agent host's fetched set if there is one
(agent_secrets.py), and otherwise from Secrets Manager, with the token in
BWS_ACCESS_TOKEN (the read token is enough), from whichever configured
project the catalog names for it. So: environment, .env, the fetched set,
Secrets Manager. Values stay in memory: nothing is written to disk, and
nothing here prints a value.

Two callers: scripts/operator_env.py, for the keys a Make target declares in
GRUMPYLAB_SECRETS, and proxmox_config.token_secret(), for the one token a
Proxmox tool asks for. Without a set that holds the key or a token, or for a
key that is not in the catalog, it fails and names what is missing, and on an
agent host the command that shows the set's status.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
from pathlib import Path
from typing import Mapping

from agent_secrets import STATUS_COMMAND, FetchedSet
from checkout_paths import tree
from operator_env import present

SCRIPTS = Path(__file__).resolve().parent
TOKEN = "BWS_ACCESS_TOKEN"


class SecretsUnavailable(ValueError):
    """A secret could not be fetched; the message names keys and settings, never values."""


def _helper():
    """scripts/secrets-manager-env.py, which holds the Bitwarden retrieval."""
    path = SCRIPTS / "secrets-manager-env.py"
    loader = importlib.machinery.SourceFileLoader("secrets_manager_env", str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def _has_token(settings: Mapping[str, str]) -> bool:
    return present(settings.get(TOKEN, ""))


def can_fetch(settings: Mapping[str, str]) -> bool:
    """Whether there is a fetched set or a token to fetch with; without either, callers keep their usual message."""
    return _has_token(settings) or FetchedSet.here(settings).exists()


def fetch(names: list[str], settings: Mapping[str, str], *, catalog: Path | None = None,
          retrieve=None) -> dict[str, str]:
    """The value of each name, from the fetched set or else from Secrets Manager.

    settings holds the token and the project settings (the environment merged
    with .env), and GRUMPYLAB_AGENT_SECRETS if the set is somewhere else.
    retrieve is the helper's retrieve(), replaceable in tests.
    """
    from secrets_manager_catalog import catalog_projects, project_ids

    names = list(dict.fromkeys(names))
    if not names:
        return {}
    projects = catalog_projects(catalog or tree() / "metadata/config/shared/secrets-manager-catalog.yaml")
    unknown = [name for name in names if name not in projects]
    if unknown:
        raise SecretsUnavailable(f"not set, and not in the secrets catalog: {', '.join(unknown)}")
    fetched = FetchedSet.here(settings)
    values, names = fetched.values(names)
    if not names:
        return values
    if not _has_token(settings):
        if fetched.exists():
            why = fetched.problem() or f"the fetched set at {fetched.folder} lacks them"
            raise SecretsUnavailable(f"not set: {', '.join(names)}; {why}, and {TOKEN} is not set; "
                                     f"see {STATUS_COMMAND}")
        raise SecretsUnavailable(f"not set: {', '.join(names)}; {TOKEN} is not set either, so they can't be fetched")
    try:
        if retrieve is None:
            retrieve = _helper().retrieve
        values.update(retrieve({name: projects[name] for name in names}, settings[TOKEN].strip(),
                               project_ids(dict(settings), environ={})))
        return values
    except ImportError:
        raise SecretsUnavailable(f"not set: {', '.join(names)}; the Bitwarden SDK is not installed here "
                                 "(run this in the toolbox)") from None
    except (ValueError, RuntimeError) as exc:
        # The helper's messages name keys and settings only.
        raise SecretsUnavailable(f"could not fetch {', '.join(names)}: {exc}") from None
