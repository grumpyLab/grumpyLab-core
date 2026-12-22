"""The Secrets Manager key catalog, and the Bitwarden projects its keys live in."""

import os
from pathlib import Path
from typing import Mapping
from uuid import UUID

import yaml

from operator_env import NAME, present

# Catalog project name -> the setting that holds its Bitwarden project ID.
PROJECT_SETTINGS = {"main": "BWS_PROJECT_ID", "agents": "BWS_PROJECT_ID_AGENTS"}
DEFAULT_PROJECT = "main"


class ProjectUnreadable(ValueError):
    """A configured project could not be read; names the setting only."""


def require_success(response):
    if not response.success:
        raise RuntimeError("Secrets Manager operation failed")
    return response.data


def catalog_projects(path: Path) -> dict[str, str]:
    """Each catalog key, in order, with the project it belongs to."""
    try:
        data = yaml.safe_load(path.read_text())
    except yaml.YAMLError as exc:
        raise ValueError(f"{path}: invalid YAML") from exc
    entries = data.get("keys") if isinstance(data, dict) else None
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"{path}: top-level 'keys' must be a non-empty list")
    projects: dict[str, str] = {}
    for index, entry in enumerate(entries):
        key, project = entry, DEFAULT_PROJECT
        if isinstance(entry, dict):
            if set(entry) != {"name", "project"}:
                raise ValueError(f"{path}: keys[{index}] must be a name, or a mapping of 'name' and 'project'")
            key, project = entry["name"], entry["project"]
        if not isinstance(key, str) or not NAME.fullmatch(key):
            raise ValueError(f"{path}: keys[{index}] must be an environment variable name")
        if key == "BWS_ACCESS_TOKEN":
            raise ValueError(f"{path}: BWS_ACCESS_TOKEN must not be a catalog key")
        if key in projects:
            raise ValueError(f"{path}: duplicate key '{key}'")
        if not isinstance(project, str) or project not in PROJECT_SETTINGS:
            raise ValueError(f"{path}: {key}: project must be one of: {', '.join(PROJECT_SETTINGS)}")
        projects[key] = project
    return projects


def catalog_keys(path: Path) -> list[str]:
    return list(catalog_projects(path))


def setting(name: str, file_values: dict[str, str], environ: Mapping[str, str] | None = None) -> str:
    """The environment's value for name, or the .env one if that is empty."""
    value = (os.environ if environ is None else environ).get(name, "")
    return value if present(value) else file_values.get(name, "")


def project_ids(file_values: dict[str, str], environ: Mapping[str, str] | None = None) -> dict[str, UUID]:
    """The configured projects. Only the main one is required.

    environ replaces the process environment; pass {} when file_values is
    already merged with it.
    """
    projects: dict[str, UUID] = {}
    for project, name in PROJECT_SETTINGS.items():
        value = setting(name, file_values, environ)
        if project != DEFAULT_PROJECT and not present(value):
            continue
        try:
            projects[project] = UUID(value)
        except ValueError:
            raise ValueError(f"{name} must be a project UUID") from None
    if len(set(projects.values())) != len(projects):
        raise ValueError(" and ".join(PROJECT_SETTINGS[p] for p in projects) + " must be different projects")
    return projects


def find_secrets(client, projects: dict[str, UUID]) -> tuple[object, dict[str, list[tuple[str, object]]]]:
    """The organization ID, and for each key every (project, identifier) that holds it.

    Secrets Manager lists only what the token can read, so every configured
    project must be readable; otherwise a copy there would go unnoticed.
    """
    organization = None
    for project, project_id in projects.items():
        try:
            organization = require_success(client.projects().get(str(project_id))).organization_id
        except Exception:
            # SDK exceptions can contain secret-bearing request details.
            raise ProjectUnreadable(
                f"Cannot read the Secrets Manager project in {PROJECT_SETTINGS[project]}; "
                "check the ID, the token's access to it, and the network"
            ) from None
    found: dict[str, list[tuple[str, object]]] = {}
    for item in require_success(client.secrets().list(str(organization))).data:
        for project, project_id in projects.items():
            if project_id in item.project_ids:
                found.setdefault(item.key, []).append((project, item))
    return organization, found


UNNAMED = "a project that BWS_PROJECT_ID and BWS_PROJECT_ID_AGENTS don't name"


def every_copy(client, projects: dict[str, UUID], keys: list[str]) -> dict[str, list[tuple[str, str]]]:
    """Every copy of each key that the client's token can read: (where, value), also in projects no setting names."""
    organization, _ = find_secrets(client, projects)
    names = {project_id: name for name, project_id in projects.items()}
    copies: dict[str, list[tuple[str, str]]] = {key: [] for key in keys}
    for item in require_success(client.secrets().list(str(organization))).data:
        if item.key in copies:
            where = [names[project] for project in item.project_ids if project in names]
            copies[item.key].append((" and ".join(where) or UNNAMED,
                                     require_success(client.secrets().get(str(item.id))).value))
    return copies
