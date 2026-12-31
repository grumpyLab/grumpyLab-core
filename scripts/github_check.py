#!/usr/bin/env python3
"""Compare the GitHub setup recorded in the configuration with what GitHub shows.

  python3 scripts/github_check.py        (make github-check)

grumpyLab-core#122. The configuration records the organization in
metadata/config/private/github.yaml; the rules are in the technical
specification (#the-github-organization). In the toolbox it reads GitHub with a
token of its own, for reading only and revoked at the end (scripts/command_token.py);
elsewhere, as on an agent host, through gh's own login. It changes nothing: REST
requests are GETs and the GraphQL request is a query. It prints each difference and exits 1
if there is one. What the file marks `unread`, which an App can't read, is not
compared. It also checks that the tickets of the bootstrap's tactical steps are
open, and that a mature step links none that is (docs/specifications/bootstrap-order-specification.md#levels).
"""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Callable, Iterator

import yaml

import bootstrap_levels
from checkout_paths import require_live, tree

CONFIG = tree() / "metadata/config/private/github.yaml"
UNREAD = "unread"
# GitHub's own labels in a new repository; the file records only the others.
DEFAULT_LABELS = frozenset({"accessibility", "bug", "documentation", "duplicate", "enhancement",
                            "good first issue", "help wanted", "invalid", "question", "wontfix"})
PROJECT_QUERY = """
query($org: String!, $number: Int!) {
  organization(login: $org) {
    projectV2(number: $number) {
      title public
      fields(first: 50) { nodes {
        ... on ProjectV2Field { name dataType }
        ... on ProjectV2SingleSelectField { name dataType options { name } }
        ... on ProjectV2IterationField { name dataType } } }
      views(first: 30) { nodes { name layout filter } }
      workflows(first: 30) { nodes { name enabled } }
    }
  }
}"""


class CheckError(Exception):
    pass


def gh(args: list[str], run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> object:
    """The JSON answer of one gh api call; a list is paged, one item per line. A 403 or 404 gives None."""
    if run is subprocess.run and not shutil.which("gh"):
        raise CheckError("gh is not installed or not on PATH")
    listing = args[0] == "--paginate"
    command = ["gh", "api", *args, *(["--jq", ".[]"] if listing else [])]
    result = run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        if "(HTTP 403)" in result.stderr or "(HTTP 404)" in result.stderr:
            return None
        raise CheckError(f"gh api {args[-1].split('?')[0]}: {(result.stderr or result.stdout).strip()[:200]}")
    if listing:
        return [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    return json.loads(result.stdout) if result.stdout.strip() else None


def read_github(wanted: dict, call: Callable[[list[str]], object] = gh) -> dict:
    """What GitHub shows, in the file's shape."""
    org = wanted["organization"]["slug"]
    actual: dict = {"repositories": {}, "rulesets": {}, "labels": {}, "project": {}, "apps": {}}
    for listed in call(["--paginate", f"orgs/{org}/repos?per_page=100"]) or []:
        name = listed["name"]
        # The list leaves out the merge settings; the repository itself has them.
        repo = call([f"repos/{org}/{name}"]) or listed
        actual["repositories"][name] = {
            "visibility": repo.get("visibility"), "issues": repo.get("has_issues"), "wiki": repo.get("has_wiki"),
            "discussions": repo.get("has_discussions"), "default_branch": repo.get("default_branch"),
            "merge": {"squash": repo.get("allow_squash_merge"), "merge_commit": repo.get("allow_merge_commit"),
                      "rebase": repo.get("allow_rebase_merge"), "auto_merge": repo.get("allow_auto_merge")},
            "delete_branch_on_merge": repo.get("delete_branch_on_merge")}
        rulesets = []
        for summary in call(["--paginate", f"repos/{org}/{name}/rulesets"]) or []:
            detail = call([f"repos/{org}/{name}/rulesets/{summary['id']}"]) or {}
            rulesets.append({
                "title": detail.get("name"), "target": detail.get("target"),
                "branches": ((detail.get("conditions") or {}).get("ref_name") or {}).get("include"),
                "enforcement": detail.get("enforcement"), "rules": sorted(r["type"] for r in detail.get("rules") or [])})
        actual["rulesets"][name] = rulesets
        actual["labels"][name] = sorted(label["name"] for label in call(["--paginate", f"repos/{org}/{name}/labels"]) or [])
    number = wanted["project"]["number"]
    answer = call(["graphql", "-f", f"query={PROJECT_QUERY}", "-f", f"org={org}", "-F", f"number={number}"]) or {}
    project = ((answer.get("data") or {}).get("organization") or {}).get("projectV2") or {}
    actual["project"] = {
        "title": project.get("title"), "public": project.get("public"),
        "fields": {f["name"]: {"type": f["dataType"].lower(), **({"options": [o["name"] for o in f["options"]]}
                                                                 if f.get("options") else {})}
                   for f in (project.get("fields") or {}).get("nodes", []) if f},
        "views": {v["name"]: {"layout": v["layout"].removesuffix("_LAYOUT").lower(), "filter": v["filter"]}
                  for v in (project.get("views") or {}).get("nodes", [])},
        "workflows": sorted(w["name"] for w in (project.get("workflows") or {}).get("nodes", []) if w["enabled"])}
    for app in wanted["apps"]["names"]:
        detail = call([f"apps/{app}"]) or {}
        actual["apps"][app] = {"permissions": detail.get("permissions"), "events": detail.get("events") or []}
    return actual


def expected_settings(spec: dict, common: dict) -> dict:
    """What the file says of a repository, without what it leaves out or marks unread."""
    expected = {"default_branch": common.get("default_branch"), "merge": common.get("merge"),
                "delete_branch_on_merge": common.get("delete_branch_on_merge"), **spec}
    return {key: expected[key] for key in ("visibility", "issues", "wiki", "discussions", "default_branch", "merge",
                                           "delete_branch_on_merge") if expected.get(key) not in (None, UNREAD)}


def not_shown(wanted: dict, actual: dict) -> list[str]:
    """What the file says of a repository and GitHub leaves out, so that nothing compares it.

    GitHub shows a repository's merge settings only to a login that may write to it. This
    command never asks for that, so in the toolbox they stay out of the comparison.
    """
    out = []
    common = wanted["repositories"].get("all") or {}
    for name, have in actual["repositories"].items():
        expected = expected_settings(wanted["repositories"].get(name) or {}, common) if name in wanted["repositories"] else {}
        missing = [key for key in expected if key != "merge" and have[key] is None]
        missing += [f"merge.{part}" for part in expected.get("merge") or {} if have["merge"].get(part) is None]
        if missing:
            out.append(f"repository {name}: {', '.join(sorted(missing))}")
    return out


def compare(wanted: dict, actual: dict) -> list[str]:
    """Each difference between the file and GitHub, as one line. What GitHub doesn't show is none (not_shown)."""
    out: list[str] = []
    repos = {name: spec for name, spec in wanted["repositories"].items() if name != "all"}
    common = wanted["repositories"].get("all") or {}
    for name in sorted(set(repos) ^ set(actual["repositories"])):
        out.append(f"repository {name}: {'only in the file' if name in repos else 'not in the file'}")
    for name, spec in repos.items():
        have = actual["repositories"].get(name)
        if have is None:
            continue
        expected = expected_settings(spec, common)
        for key, want in expected.items():
            shown = have[key]
            if key == "merge":
                # Only what GitHub shows; the rest is named by not_shown.
                shown = {part: value for part, value in shown.items() if value is not None}
                want = {part: value for part, value in want.items() if part in shown or part not in have[key]}
            if shown is not None and want != shown:
                out.append(f"repository {name}: {key} is {shown!r}, the file says {want!r}")
        ruleset = spec.get("ruleset", "none")
        rulesets = actual["rulesets"].get(name) or []
        if ruleset == "none":
            if rulesets:
                out.append(f"repository {name}: has rulesets {[r['title'] for r in rulesets]}, the file says none")
        else:
            want = wanted["rulesets"][ruleset]
            match = next((r for r in rulesets if r["title"] == want["title"]), None)
            if match is None:
                out.append(f"repository {name}: no ruleset {want['title']!r}")
            else:
                for key in ("target", "branches", "enforcement", "rules"):
                    value = sorted(want[key]) if key == "rules" else want[key]
                    if match[key] != value:
                        out.append(f"repository {name}: ruleset {key} is {match[key]!r}, the file says {value!r}")
    recorded = wanted.get("labels") or {}
    for name, labels in actual["labels"].items():
        for label in sorted(set(labels) - DEFAULT_LABELS - set(recorded)):
            out.append(f"repository {name}: label {label!r} is not in the file")
    for label, where in recorded.items():
        have = sorted(name for name, labels in actual["labels"].items() if label in labels)
        if have != sorted(where):
            out.append(f"label {label!r} is on {have}, the file says {sorted(where)}")
    project, want = actual["project"], wanted["project"]
    for key in ("title", "public"):
        if project.get(key) != want.get(key):
            out.append(f"project: {key} is {project.get(key)!r}, the file says {want.get(key)!r}")
    for field, spec in (want.get("fields") or {}).items():
        have = project["fields"].get(field)
        if have is None:
            out.append(f"project: no field {field!r}")
        elif have != spec:
            out.append(f"project: field {field!r} is {have}, the file says {spec}")
    if (want.get("views") or {}) != project["views"]:
        out.append(f"project: views are {project['views']}, the file says {want.get('views')}")
    if sorted(want.get("workflows") or []) != project["workflows"]:
        out.append(f"project: enabled workflows are {project['workflows']}, the file says {sorted(want.get('workflows') or [])}")
    for app, have in actual["apps"].items():
        if have["permissions"] != wanted["apps"]["permissions"]:
            out.append(f"app {app}: permissions are {have['permissions']}, the file says {wanted['apps']['permissions']}")
        if have["events"] and wanted["apps"].get("events") == "none":
            out.append(f"app {app}: subscribes to {have['events']}, the file says none")
    return out


def ticket_state(ticket: str, call: Callable[[list[str]], object] = gh) -> str | None:
    """open or closed, for owner/repo#n; None if it can't be read."""
    repository, number = ticket.split("#")
    return (call([f"repos/{repository}/issues/{number}"]) or {}).get("state")


@contextlib.contextmanager
def reader() -> Iterator[Callable[[list[str]], object]]:
    """What reads GitHub: gh's own login, or in the toolbox a token for this command alone.

    The token has every right that the App has, lowered to reading, and is revoked at the end.
    """
    if os.environ.get("GRUMPYLAB_TOOLBOX") != "1":
        yield gh
        return
    import command_token
    import coordinator_github

    if not shutil.which("gh"):
        raise CheckError("gh is not in this toolbox: recreate it (docs/runbooks/set-up-the-toolbox.md#recreate-it)")
    rights = {name: "read" for name in coordinator_github.app_settings()["permissions"]}
    with command_token.command_token(command_token.EVERY_REPOSITORY, rights) as github:
        yield lambda args: gh(args, run=lambda command, **_: github.gh(command[1:]))


def main(argv: list[str]) -> int:
    from coordinator_github import CoordinatorError

    if argv:
        print(__doc__, file=sys.stderr)
        return 2
    require_live()  # GitHub is a live system
    try:
        wanted = yaml.safe_load(Path(CONFIG).read_text())
        levels = bootstrap_levels.read(bootstrap_levels.DOCUMENT.read_text())
        with reader() as call:
            actual = read_github(wanted, call)
            differences, hidden = compare(wanted, actual), not_shown(wanted, actual)
            steps = bootstrap_levels.ticket_problems(levels, lambda ticket: ticket_state(ticket, call))
    except (CheckError, CoordinatorError, OSError, KeyError, yaml.YAMLError) as exc:
        print(f"github-check: {exc}", file=sys.stderr)
        return 2
    for line in differences:
        print(line)
    print(f"github-check: {len(differences)} difference(s) between {CONFIG.name} and GitHub"
          if differences else f"github-check: GitHub matches {CONFIG.name}{' in all that it shows' if hidden else ''}")
    if hidden:
        print("github-check: NOT COMPARED, because GitHub shows these only to a login that may write:")
        for line in hidden:
            print(f"  {line}")
    for line in steps:
        print(line)
    print(f"github-check: {len(steps)} level(s) of docs/specifications/bootstrap-order-specification.md don't fit their tickets"
          if steps else "github-check: the bootstrap's levels fit their tickets")
    return 1 if differences or steps else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
