#!/usr/bin/env python3
"""Where each secret that a Make target declares would come from, without any value (core#118).

  make secrets-check        the operator's, in a terminal

For every key in the Makefile's GRUMPYLAB_SECRETS declarations, it reports the
first source that holds it, in the order the targets use (docs/specifications/technical-specification.md#runtime-retrieval):
the environment, .env, the agent host's fetched set, Secrets Manager. It also
lists the names in .env that are not settings. The proof that .env needs only
settings and the read token is a run that reports no key from .env, none
missing, and no name left in .env.

It never prints a value, a length or a hash. Of Secrets Manager it only asks
which keys exist, from the list of secrets, which holds no values.

It reads .env, so it is the operator's to run. Without a terminal, as when an
agent runs it, it refuses and reads nothing.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
from pathlib import Path
import re
import sys
from typing import Callable, Mapping, TextIO

sys.path.insert(0, str(Path(__file__).resolve().parent))

from agent_secrets import FetchedSet  # noqa: E402
from checkout_paths import tree  # noqa: E402
from operator_env import SETTINGS, SETTING_PREFIXES, TOKEN, present, read_env  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
# Whole declarations, with their continuation lines.
DECLARATION = re.compile(r"(?m)^([^\s#:][^:\n]*):\s*private export GRUMPYLAB_SECRETS\s*[:+?]?=((?:.*\\\n)*.*)$")
REFERENCE = re.compile(r"\$[({][A-Za-z0-9_.-]+[)}]")
WORD = re.compile(r"(?<![A-Za-z0-9_])([A-Z][A-Z0-9_]*\*?)(?:@[A-Z][A-Z0-9_]*)?(?![A-Za-z0-9_])")
# Settings that pick a project, not secrets (secrets_manager_catalog.PROJECT_SETTINGS).
PROJECT_SETTINGS = ("BWS_PROJECT_ID", "BWS_PROJECT_ID_AGENTS")
REFUSAL = ("secrets-check is the operator's to run, in a terminal: it reads .env, "
           "which agents don't read. Nothing was read.")


def declarations(makefile: str) -> dict[str, set[str]]:
    """Each declared key or prefix (ending in "*"), with the targets that declare it.

    Make's own references, such as $(ANSIBLE_CHECK) in a condition, are no keys.
    A key in a condition counts as declared, since some run of the target needs it.
    """
    keys: dict[str, set[str]] = {}
    for targets, text in DECLARATION.findall(makefile):
        text = REFERENCE.sub(" ", text.replace("\\\n", " "))
        for key in WORD.findall(text):
            for target in targets.split():
                keys.setdefault(key, set()).add(target)
    return keys


def expand(keys: dict[str, set[str]], catalog: Mapping[str, str]) -> dict[str, set[str]]:
    """Prefixes replaced by the catalog's names that start with them, and the token left out."""
    expanded: dict[str, set[str]] = {}
    for key, targets in keys.items():
        if key == TOKEN:
            continue
        names = [name for name in catalog if name.startswith(key[:-1])] if key.endswith("*") else [key]
        for name in names or [key]:
            expanded.setdefault(name, set()).update(targets)
    return expanded


def leftovers(file_values: Mapping[str, str]) -> list[str]:
    """The names in .env that hold a value and are neither a setting nor the read token."""
    return sorted(name for name, value in file_values.items()
                  if present(value) and name not in SETTINGS and name != TOKEN
                  and name not in PROJECT_SETTINGS and not name.startswith(SETTING_PREFIXES))


def report(keys: dict[str, set[str]], environ: Mapping[str, str], file_values: Mapping[str, str],
           fetched: FetchedSet, catalog: Mapping[str, str],
           holders: Callable[[list[str]], dict[str, list[str]]] | None) -> tuple[list[str], bool]:
    """The lines to print, and whether the proof holds. No line holds a value."""
    sources: dict[str, str] = {}
    usable = fetched.usable()
    for key in keys:
        in_file = present(file_values.get(key, ""))
        # macOS's make 3.81 hands every recipe all of .env: the same value in both came from .env.
        if present(environ.get(key, "")) and not (in_file and environ[key] == file_values[key]):
            sources[key] = "environment"
        elif in_file:
            sources[key] = ".env"
        elif usable and (fetched.folder / key).is_file():
            sources[key] = "agent set"
        elif key.endswith("*"):
            sources[key] = "missing: a prefix that names no catalog key"
        elif key not in catalog:
            sources[key] = "missing: not in the secrets catalog"
    asked = [key for key in keys if key not in sources]
    if asked:
        if holders is None:
            for key in asked:
                sources[key] = f"missing: {TOKEN} is not set, so Secrets Manager wasn't asked"
        else:
            found = holders(asked)
            for key in asked:
                projects = found.get(key, [])
                if len(projects) == 1:
                    sources[key] = f"Secrets Manager ({projects[0]})"
                elif projects:
                    sources[key] = f"missing: in Secrets Manager {len(projects)} times ({', '.join(projects)})"
                else:
                    sources[key] = f"missing: not in Secrets Manager (catalog: {catalog[key]})"
    width = max((len(key) for key in keys), default=0)
    lines = [f"{key:<{width}}  {sources[key]}  [{', '.join(sorted(keys[key]))}]" for key in sorted(keys)]
    left = leftovers(file_values)
    if left:
        lines.append("still in .env, not a setting: " + ", ".join(left))
    holds = not left and not any(source == ".env" or source.startswith("missing") for source in sources.values())
    lines.append("secrets-check: every declared secret resolves without .env" if holds
                 else "secrets-check: not yet; see the lines above")
    return lines, holds


def _helper():
    path = Path(__file__).resolve().parent / "secrets-manager-env.py"
    loader = importlib.machinery.SourceFileLoader("secrets_manager_env", str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def main(stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout) -> int:
    if not (stdin.isatty() and stdout.isatty()):
        print(REFUSAL, file=sys.stderr)
        return 2
    from secrets_manager_catalog import catalog_projects, project_ids

    try:
        file_values = read_env(Path(os.environ.get("GRUMPYLAB_ENV_FILE", ".env")))
        catalog = catalog_projects(tree() / "metadata/config/shared/secrets-manager-catalog.yaml")
        keys = expand(declarations((ROOT / "Makefile").read_text()), catalog)
        settings = {**{k: v for k, v in file_values.items() if present(v)},
                    **{k: v for k, v in os.environ.items() if present(v)}}
        holders = None
        if present(settings.get(TOKEN, "")):
            helper = _helper()

            def holders(names: list[str]) -> dict[str, list[str]]:
                return helper.holders(names, settings[TOKEN].strip(), project_ids(settings, environ={}))
        lines, holds = report(keys, os.environ, file_values, FetchedSet.here(settings), catalog, holders)
    except (OSError, ValueError, RuntimeError) as exc:
        # The messages here name keys, settings and files, never values.
        print(f"secrets-check: {exc}", file=sys.stderr)
        return 1
    for line in lines:
        print(line, file=stdout)
    return 0 if holds else 1


if __name__ == "__main__":
    raise SystemExit(main())
