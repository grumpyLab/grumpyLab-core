#!/usr/bin/env python3
"""Push cataloged local values to Bitwarden Secrets Manager.

Every push asks for the write token at a hidden prompt. A stored or injected
BWS_ACCESS_TOKEN is never used for writing: it is the read token, which
hosts keep for unattended refresh.

With --prompt KEY, the one value pushed is typed in at a hidden prompt as
well, and overwrites the stored one: it never passes through .env, the
environment, a command line or the output.
"""

from __future__ import annotations

import argparse
import getpass
import os
from pathlib import Path
import re
import sys
from uuid import UUID

from checkout_paths import operator_env_file, require_core_commit, require_live, tree
import login_key
from operator_env import read_env
from secrets_manager_catalog import (
    PROJECT_SETTINGS,
    catalog_projects,
    every_copy,
    find_secrets,
    present,
    project_ids,
    require_success,
)


ROOT = Path(__file__).resolve().parents[1]
WRITE_PROMPT = "Bitwarden write token (hidden; not stored): "
# Keys that must hold a scoped API token: a Cloudflare global API key (37 hex
# digits) is refused for them (docs/specifications/technical-specification.md#certificates).
SCOPED_TOKENS = {"CERT_GET_PUT_DNS_TOKEN"}
GLOBAL_API_KEY = re.compile(r"[0-9a-fA-F]{37}")


def write_token() -> str:
    """The write token, typed in for this run. Never read from the environment or .env."""
    if not sys.stdin.isatty():
        raise ValueError("a push asks for the write token at a hidden prompt; run it in a terminal")
    token = getpass.getpass(WRITE_PROMPT)
    if not present(token):
        raise ValueError("no write token given; nothing was pushed")
    return token


def typed_value(key: str) -> str:
    """The value for key, typed in at a hidden prompt and checked; never echoed or shown."""
    if not sys.stdin.isatty():
        raise ValueError(f"--prompt asks for {key} at a hidden prompt; run it in a terminal")
    value = getpass.getpass(f"{key} (hidden; not stored locally): ")
    problem = value_problem(key, value)
    if problem:
        raise ValueError(f"{key} {problem}; nothing was pushed")
    return value


def value_problem(key: str, value: str) -> str | None:
    """Why a typed value is refused, without the value; None when it is fine."""
    if not present(value):
        return "is empty or a placeholder"
    if any(character.isspace() for character in value):
        return "contains spaces or line breaks"
    if key in SCOPED_TOKENS and GLOBAL_API_KEY.fullmatch(value):
        return "looks like a global API key (37 hex digits); give a scoped API token"
    return None


OTHER_KEY = 3  # the exit status of --login-key when another key is stored


def another_login_key(client, projects: dict[str, UUID], ours: str) -> list[str]:
    """Where this token sees a login key other than ours (its public key). It may see more than the read token."""
    others = []
    for name, copies in every_copy(client, projects, [login_key.PRIVATE, login_key.PUBLIC]).items():
        for where, value in copies:
            try:
                same = login_key.body(name, value) == ours
            except ValueError:
                same = False
            if not same:
                others.append(f"{name} in {where}")
    return others


def push(client, projects: dict[str, UUID], catalog: dict[str, str], values: dict[str, str], force: bool) -> int:
    """Push values for the keys in catalog (key -> the only project it may be created in)."""
    organization, found = find_secrets(client, projects)
    org_id = str(organization)

    failed = False
    for key, home in catalog.items():
        value = values.get(key, "")
        if not present(value):
            print(f"Skipped {key}: no populated value")
            continue
        matches = [item for _, item in found.get(key, [])]
        holders = {project for project, _ in found.get(key, [])}
        problem = None
        if len(holders) > 1:
            problem = f"{key} is in more than one project; delete the wrong copy in Bitwarden"
        elif len(matches) > 1:
            problem = f"ambiguous key {key}"
        elif home in projects and holders - {home}:
            problem = f"{key} is in the {holders.pop()} project but belongs in {home}; move it in Bitwarden first"
        elif home not in projects and not matches:
            problem = f"{key} belongs in the {home} project; set {PROJECT_SETTINGS[home]} to create it"
        if problem:
            print(f"Error: {problem}", file=sys.stderr)
            failed = True
            continue
        try:
            if not matches:
                require_success(client.secrets().create(organization, key, value, "", [projects[home]]))
                print(f"Created {key}")
                continue
            item = matches[0]
            old = require_success(client.secrets().get(str(item.id)))
            if old.value == value:
                print(f"Unchanged {key}")
            elif not force:
                print(f"Error: collision for {key}; use --force to overwrite", file=sys.stderr)
                failed = True
            else:
                require_success(client.secrets().update(
                    org_id, str(item.id), key, value, old.note, item.project_ids
                ))
                print(f"Updated {key}")
        except Exception:
            # The SDK raises generic exceptions which may contain sensitive data.
            print(f"Error: Secrets Manager operation failed for {key}", file=sys.stderr)
            failed = True
    return 1 if failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=operator_env_file(ROOT), help="default: the file that make reads")
    parser.add_argument("--catalog", type=Path, default=tree() / "metadata/config/shared/secrets-manager-catalog.yaml")
    parser.add_argument("--force", action="store_true", help="overwrite differing existing values")
    parser.add_argument("--only", action="append", default=[], metavar="KEY")
    parser.add_argument("--prompt", metavar="KEY",
                        help="push only KEY, typed in at a hidden prompt, over any stored value")
    parser.add_argument("--login-key", action="store_true",
                        help="for env-set ansible-key: push nothing, and exit with 3, when another login key is stored")
    args = parser.parse_args()
    if args.prompt and args.only:
        parser.error("--prompt pushes one key; leave out --only")
    require_live()  # it writes to the lab's Secrets Manager
    require_core_commit()  # also started without make, which asks this for its targets
    try:
        values = read_env(args.env_file)
        catalog = catalog_projects(args.catalog)
        if args.prompt:
            if args.prompt not in catalog:
                raise ValueError(f"Unknown catalog key: {args.prompt}")
            catalog = {args.prompt: catalog[args.prompt]}
            values[args.prompt] = typed_value(args.prompt)
            args.force = True
        if args.only:
            unknown = set(args.only) - set(catalog)
            if unknown:
                raise ValueError("Unknown catalog key(s): " + ", ".join(sorted(unknown)))
            catalog = {key: project for key, project in catalog.items() if key in args.only}
        for key in catalog:
            direct = os.environ.get(key, "")
            if present(direct) and not args.prompt:
                values[key] = direct
        if args.only:
            missing = [key for key in catalog if not present(values.get(key, ""))]
            if missing:
                raise ValueError("Selected keys have no populated value: " + ", ".join(missing))
        if not any(present(values.get(key, "")) for key in catalog):
            raise ValueError("No nonempty catalog values to push")
        projects = project_ids(values)
        token = write_token()
        from bitwarden_sdk import BitwardenClient, DeviceType, client_settings_from_dict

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
        if args.login_key:
            others = another_login_key(client, projects, login_key.private_body(os.environ.get(login_key.PRIVATE, "")))
            if others:
                print(f"Error: another key is stored: {', '.join(others)}; nothing was pushed", file=sys.stderr)
                return OTHER_KEY
        return push(client, projects, catalog, values, args.force)
    except (OSError, ValueError, ImportError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except Exception:
        # Authentication and SDK failures are generic and must not expose values.
        print("Error: Secrets Manager authentication or project lookup failed", file=sys.stderr)
        return 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\nInterrupted; look in Bitwarden for what was pushed before that", file=sys.stderr)
        raise SystemExit(130) from None
