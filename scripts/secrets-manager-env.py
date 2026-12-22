#!/usr/bin/env python3
"""Resolve cataloged Secrets Manager keys for local workflows."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shlex
import sys
import tempfile
from uuid import UUID

from checkout_paths import tree
from operator_env import read_env
from secrets_manager_catalog import (
    PROJECT_SETTINGS,
    ProjectUnreadable,
    catalog_projects,
    find_secrets,
    present,
    project_ids,
    require_success,
    setting,
)

ROOT = Path(__file__).resolve().parents[1]
CATALOG = tree() / "metadata/config/shared/secrets-manager-catalog.yaml"
valid = present
UNNAMED = "a project that BWS_PROJECT_ID and BWS_PROJECT_ID_AGENTS don't name"


def retrieve(catalog: dict[str, str], token: str, projects: dict[str, UUID]) -> dict[str, str]:
    """The value of every key in catalog (key -> project), from whichever configured project holds it."""
    if not valid(token):
        raise ValueError("BWS_ACCESS_TOKEN must be supplied in the environment or .env")

    from bitwarden_sdk import BitwardenClient, DeviceType, client_settings_from_dict

    try:
        client = BitwardenClient(
            client_settings_from_dict(
                {
                    "apiUrl": "https://api.bitwarden.com",
                    "deviceType": DeviceType.SDK,
                    "identityUrl": "https://identity.bitwarden.com",
                    "userAgent": "grumpyLab",
                }
            )
        )
        require_success(client.auth().login_access_token(token))
        _, found = find_secrets(client, projects)
        values = {
            key: require_success(client.secrets().get(str(found[key][0][1].id))).value
            for key in catalog
            if len(found.get(key, [])) == 1
        }
    except ProjectUnreadable:
        raise
    except Exception:
        # SDK exceptions can contain secret-bearing request details.
        raise RuntimeError("Secrets Manager retrieval failed") from None

    holders = {key: [project for project, _ in found.get(key, [])] for key in catalog}
    missing = [key for key in catalog if not holders[key]]
    problems = {
        "missing": missing,
        "in more than one project": [key for key in catalog if len(set(holders[key])) > 1],
        "more than once in one project": [key for key in catalog if len(holders[key]) > len(set(holders[key]))],
        "empty": [key for key in values if not valid(values[key])],
    }
    if any(problems.values()):
        message = "Secrets Manager key(s) " + "; ".join(
            f"{problem}: {', '.join(sorted(keys))}" for problem, keys in problems.items() if keys
        )
        unset = {catalog[key] for key in missing} - set(projects)
        if unset:
            message += "; if they have moved, set " + ", ".join(PROJECT_SETTINGS[project] for project in sorted(unset))
        raise ValueError(message)
    for key, project in catalog.items():
        # Without that project's setting there is only one place to look, so nothing to warn about.
        if project in projects and holders[key] != [project]:
            print(f"Warning: {key} is in the {holders[key][0]} project; the catalog says {project}", file=sys.stderr)
    return values


def holders(keys: list[str], token: str, projects: dict[str, UUID]) -> dict[str, list[str]]:
    """For each key, the configured projects that hold it: from the list of secrets, which holds no values.

    Used by scripts/secrets_check.py, which only asks whether a key exists.
    """
    if not valid(token):
        raise ValueError("BWS_ACCESS_TOKEN must be supplied in the environment or .env")

    from bitwarden_sdk import BitwardenClient, DeviceType, client_settings_from_dict

    try:
        client = BitwardenClient(
            client_settings_from_dict(
                {
                    "apiUrl": "https://api.bitwarden.com",
                    "deviceType": DeviceType.SDK,
                    "identityUrl": "https://identity.bitwarden.com",
                    "userAgent": "grumpyLab",
                }
            )
        )
        require_success(client.auth().login_access_token(token))
        _, found = find_secrets(client, projects)
    except ProjectUnreadable:
        raise
    except Exception:
        # SDK exceptions can contain secret-bearing request details.
        raise RuntimeError("Secrets Manager listing failed") from None
    return {key: [project for project, _ in found.get(key, [])] for key in keys}


def everywhere(keys: list[str], token: str, projects: dict[str, UUID]) -> dict[str, list[tuple[str, str]]]:
    """Every copy of each key that the token can read: (where, value), also in projects that no setting names.

    For scripts/env_set.py ansible-key, which must not overlook a key that exists.
    """
    if not valid(token):
        raise ValueError("BWS_ACCESS_TOKEN must be supplied in the environment or .env")

    from bitwarden_sdk import BitwardenClient, DeviceType, client_settings_from_dict

    names = {project_id: name for name, project_id in projects.items()}
    try:
        client = BitwardenClient(client_settings_from_dict({
            "apiUrl": "https://api.bitwarden.com", "deviceType": DeviceType.SDK,
            "identityUrl": "https://identity.bitwarden.com", "userAgent": "grumpyLab"}))
        require_success(client.auth().login_access_token(token))
        organization, _ = find_secrets(client, projects)
        copies: dict[str, list[tuple[str, str]]] = {key: [] for key in keys}
        for item in require_success(client.secrets().list(str(organization))).data:
            if item.key in copies:
                where = [names[project] for project in item.project_ids if project in names]
                copies[item.key].append((" and ".join(where) or UNNAMED,
                                         require_success(client.secrets().get(str(item.id))).value))
        return copies
    except ProjectUnreadable:
        raise
    except Exception:
        # SDK exceptions can contain secret-bearing request details.
        raise RuntimeError("Secrets Manager listing failed") from None


def resolve(env_file: Path, catalog: dict[str, str]) -> dict[str, str]:
    file_values = read_env(env_file)
    environment = {key: value for key, value in os.environ.items() if key in catalog and valid(value)}
    local = {key: value for key, value in file_values.items() if key in catalog and valid(value)}
    missing = {key: project for key, project in catalog.items() if key not in environment and key not in local}
    if not missing:
        return {**local, **environment}
    return {**retrieve_with_settings(file_values, missing), **local, **environment}


def retrieve_with_settings(file_values: dict[str, str], catalog: dict[str, str]) -> dict[str, str]:
    try:
        return retrieve(catalog, setting("BWS_ACCESS_TOKEN", file_values), project_ids(file_values))
    except ValueError:
        raise
    except Exception:
        raise RuntimeError("Secrets Manager retrieval failed") from None


def write_env(path: Path, values: dict[str, str], keys: list[str]) -> None:
    existing = read_env(path)
    additions = {
        key: values[key]
        for key in keys
        if not valid(existing.get(key, "")) and valid(values.get(key, ""))
    }
    multiline = [key for key, value in additions.items() if "\n" in value or "\r" in value]
    if multiline:
        raise ValueError("Cannot write multiline env value(s): " + ", ".join(multiline))
    original = path.read_text() if path.exists() else ""
    lines = original.splitlines(keepends=True)
    remaining = dict(additions)
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("export "):
            stripped = stripped[7:].lstrip()
        name, separator, _ = stripped.partition("=")
        name = name.strip()
        if separator and name in remaining:
            lines[index] = f"{name}={shlex.quote(remaining.pop(name))}\n"
    if remaining:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.extend(f"{key}={shlex.quote(value)}\n" for key, value in remaining.items())
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent, text=True)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.writelines(lines)
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env")
    parser.add_argument("--catalog", type=Path, default=CATALOG)
    parser.add_argument("--write-env", type=Path)
    parser.add_argument("--only", action="append", default=[], metavar="KEY")
    parser.add_argument("--check", action="store_true",
                        help="retrieve every selected key, whatever is set locally, and report names only")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    try:
        catalog = catalog_projects(args.catalog)
        if args.only:
            unknown = set(args.only) - set(catalog)
            if unknown:
                raise ValueError("Unknown catalog key(s): " + ", ".join(sorted(unknown)))
            catalog = {key: project for key, project in catalog.items() if key in args.only}
        if args.check:
            if args.command or args.write_env:
                raise ValueError("--check takes no command and no --write-env")
            retrieve_with_settings(read_env(args.env_file), catalog)
            print("Found once, with a value: " + ", ".join(catalog))
            return 0
        keys = list(catalog)
        values = resolve(args.env_file, catalog)
        if args.write_env:
            write_env(args.write_env, values, keys)
        if args.command:
            command = args.command[1:] if args.command[0] == "--" else args.command
            if not command:
                raise ValueError("A command is required after --")
            child_env = dict(os.environ)
            child_env.update(values)
            file_values = read_env(args.env_file)
            for name in PROJECT_SETTINGS.values():
                if valid(setting(name, file_values)):
                    child_env[name] = setting(name, file_values)
            os.execvpe(command[0], command, child_env)
        missing = [key for key in keys if not valid(values.get(key, ""))]
        for key in missing:
            print(f"Missing secret key: {key}", file=sys.stderr)
        if missing:
            return 1
        if args.write_env:
            print(f"Updated {args.write_env} with available values.")
        return 0
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
