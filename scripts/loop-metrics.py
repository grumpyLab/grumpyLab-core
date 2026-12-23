#!/usr/bin/env python3
"""Count the two loops: pull request timing and session-record stops (docs/ai-methodology.md#measuring-the-loops).

  scripts/loop-metrics.py prs --repo OWNER/NAME --since 2026-12-06 --until 2026-12-13
  scripts/loop-metrics.py sessions [FOLDER] --since 2026-12-06 --until 2026-12-13

`prs` reads pull requests opened in the period through `gh api` (read only):
time from the first commit to opening, from opening to merging, commits and
CI runs per pull request.

`sessions` reads Claude Code's session records (FOLDER, default
~/.claude/projects) on the machine that holds them. They hold private text and
may hold secrets, so this counts only: it reads the type, time and status
fields of each entry and the names of the tools, and never prints, stores or
returns any text, command or file name. Per stretch between two operator
messages: how long it ran, its tool calls, and its build and test rounds; and
every stop by cause, with how long it waited:
  prompt     a permission prompt a person answered
  refused    a hook or rule refused a call (no wait: the agent goes on)
  question   the agent ended its turn on a question and the operator answered
  report     the agent ended its turn otherwise and the operator wrote again
The record format is Claude Code's and changes between versions; entries this
script can't place are counted as `unplaced`, not guessed.

The output is JSON with totals and medians only: no names, branches, titles,
texts or paths. Standard library only.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys
from typing import Callable, Iterable

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
# A test round is a command that runs the checks; only the match is used, never the command.
# run-tests.py is the name of tests/run.py in older sessions.
TEST_COMMAND = re.compile(r"\bmake\s+(?:[\w-]+=\S+\s+)*(?:check|test)\b|(?:run-tests|tests/run)\.py|\bpytest\b|\bunittest\b")


def _time(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _day(value: str) -> dt.date:
    return dt.date.fromisoformat(value)


def _in_period(moment: dt.datetime | None, since: dt.date, until: dt.date) -> bool:
    return moment is not None and since <= moment.date() <= until


def summary(values: list[float]) -> dict:
    """Count, median and 90th percentile; no single value."""
    if not values:
        return {"count": 0}
    ordered = sorted(values)
    return {"count": len(ordered), "median": round(statistics.median(ordered), 1),
            "p90": round(ordered[min(len(ordered) - 1, int(0.9 * len(ordered)))], 1)}


# Pull requests ---------------------------------------------------------------

def gh_items(path: str, select: str = ".[]") -> list:
    """Every item `select` picks from each page of a `gh api` read; older gh has no --slurp."""
    run = subprocess.run(["gh", "api", "--paginate", path, "--jq", select], capture_output=True, text=True)
    if run.returncode != 0:
        raise SystemExit(f"loop-metrics: gh api failed for {path.split('?')[0]}: {run.stderr.strip()[:200]}")
    return [json.loads(line) for line in run.stdout.splitlines() if line.strip()]


def pr_metrics(repo: str, since: dt.date, until: dt.date, api: Callable[..., list] = gh_items) -> dict:
    pulls = [pull for pull in api(f"repos/{repo}/pulls?state=all&per_page=100")
             if _in_period(_time(pull.get("created_at")), since, until)]
    first_to_open, open_to_merge, commits, runs = [], [], [], []
    merged = 0
    for pull in pulls:
        opened = _time(pull["created_at"])
        listed = api(f"repos/{repo}/pulls/{pull['number']}/commits?per_page=100")
        commits.append(len(listed))
        dates = [_time(item.get("commit", {}).get("author", {}).get("date")) for item in listed]
        dates = [date for date in dates if date]
        if dates:
            first_to_open.append(max(0.0, (opened - min(dates)).total_seconds() / 60))
        if pull.get("merged_at"):
            merged += 1
            open_to_merge.append((_time(pull["merged_at"]) - opened).total_seconds() / 60)
        branch = pull.get("head", {}).get("ref", "")
        runs.append(len(api(f"repos/{repo}/actions/runs?event=pull_request&branch={branch}&per_page=100",
                            ".workflow_runs[]")))
    return {"period": [since.isoformat(), until.isoformat()], "pull_requests": len(pulls), "merged": merged,
            "minutes_first_commit_to_open": summary(first_to_open),
            "minutes_open_to_merge": summary(open_to_merge),
            "commits_per_pr": summary(commits), "ci_runs_per_pr": summary(runs)}


# Session records -------------------------------------------------------------

def _entries(path: Path) -> Iterable[dict]:
    with path.open(errors="replace") as stream:
        for line in stream:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict):
                yield entry


def _parts(entry: dict) -> list[dict]:
    content = (entry.get("message") or {}).get("content")
    return [part for part in content if isinstance(part, dict)] if isinstance(content, list) else []


def _kind(entry: dict) -> str:
    """What a user entry is: operator, peer, notice, result, meta, or unplaced."""
    if entry.get("isMeta") or entry.get("isCompactSummary"):
        return "meta"
    origin = entry.get("origin")
    if isinstance(origin, dict) and origin.get("kind"):
        return {"human": "operator", "peer": "peer"}.get(origin["kind"], "notice")
    if any(part.get("type") == "tool_result" for part in _parts(entry)):
        return "result"
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str) or any(part.get("type") == "text" for part in _parts(entry)):
        text = content if isinstance(content, str) else ""
        # Older records have no origin: a plain message is the operator's.
        return "notice" if text.lstrip().startswith("<") else "operator"
    return "unplaced"


def _ends_on_question(entry: dict) -> bool:
    texts = [part.get("text", "") for part in _parts(entry) if part.get("type") == "text"]
    return bool(texts) and texts[-1].rstrip().endswith("?")


class Session:
    def __init__(self):
        self.stretches: list[dict] = []
        self.stops: dict[str, list[float]] = {"prompt": [], "refused": [], "question": [], "report": []}
        self.counts = {"operator": 0, "peer": 0, "notice": 0, "unplaced": 0}
        self.current: dict | None = None
        self.tool_started: dict[str, dt.datetime] = {}
        self.last_assistant: dict | None = None
        self.edited = False

    def _open(self, moment):
        self.current = {"start": moment, "end": moment, "tool_calls": 0, "test_rounds": 0, "build_rounds": 0}

    def _close(self):
        if self.current:
            self.stretches.append(self.current)
        self.current = None

    def add(self, entry: dict) -> None:
        kind, moment = entry.get("type"), _time(entry.get("timestamp"))
        if entry.get("isSidechain") or moment is None:
            return
        if kind == "user":
            what = _kind(entry)
            if what in self.counts:
                self.counts[what] += 1
            if what == "operator":
                if self.last_assistant is not None and self.current is not None:
                    waited = (moment - _time(self.last_assistant["timestamp"])).total_seconds() / 60
                    cause = "question" if _ends_on_question(self.last_assistant) else "report"
                    self.stops[cause].append(waited)
                self._close()
                self._open(moment)
                self.last_assistant = None
            elif what == "result":
                decision = entry.get("permissionDecision") or {}
                for part in _parts(entry):
                    started = self.tool_started.pop(part.get("tool_use_id", ""), None)
                    if decision.get("decision") == "reject" or entry.get("toolDenialKind"):
                        self.stops["refused"].append(0.0)
                    elif str(decision.get("source", "")).startswith("user") and started:
                        self.stops["prompt"].append((moment - started).total_seconds() / 60)
                if self.current:
                    self.current["end"] = moment
        elif kind == "assistant":
            if self.current is None:
                self._open(moment)
            self.current["end"] = moment
            self.last_assistant = entry
            for part in _parts(entry):
                if part.get("type") != "tool_use":
                    continue
                self.current["tool_calls"] += 1
                self.tool_started[part.get("id", "")] = moment
                name = part.get("name", "")
                command = str((part.get("input") or {}).get("command", ""))
                if name in EDIT_TOOLS:
                    self.edited = True
                elif name == "Bash" and TEST_COMMAND.search(command):
                    self.current["test_rounds"] += 1
                    if self.edited:
                        self.current["build_rounds"] += 1
                    self.edited = False

    def finish(self):
        self._close()


def session_metrics(folder: Path, since: dt.date, until: dt.date) -> dict:
    sessions, stretches = 0, []
    stops: dict[str, list[float]] = {"prompt": [], "refused": [], "question": [], "report": []}
    counts = {"operator": 0, "peer": 0, "notice": 0, "unplaced": 0}
    for path in sorted(folder.glob("*/*.jsonl")):
        session = Session()
        for entry in _entries(path):
            if _in_period(_time(entry.get("timestamp")), since, until):
                session.add(entry)
        session.finish()
        if not session.stretches:
            continue
        sessions += 1
        stretches += session.stretches
        for cause, waits in session.stops.items():
            stops[cause] += waits
        for name, value in session.counts.items():
            counts[name] += value
    minutes = [(stretch["end"] - stretch["start"]).total_seconds() / 60 for stretch in stretches]
    return {"period": [since.isoformat(), until.isoformat()], "sessions": sessions, "messages": counts,
            "stretches": len(stretches), "stretch_minutes": summary(minutes),
            "tool_calls_per_stretch": summary([s["tool_calls"] for s in stretches]),
            "test_rounds_per_stretch": summary([s["test_rounds"] for s in stretches]),
            "build_rounds_per_stretch": summary([s["build_rounds"] for s in stretches]),
            "stops": {cause: {"count": len(waits), "minutes_waited": summary(waits) if cause != "refused" else None}
                      for cause, waits in stops.items()}}


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="loop-metrics", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    prs = commands.add_parser("prs")
    prs.add_argument("--repo", required=True)
    sessions = commands.add_parser("sessions")
    sessions.add_argument("folder", nargs="?", type=Path, default=Path(os.path.expanduser("~/.claude/projects")))
    for command in (prs, sessions):
        command.add_argument("--since", type=_day, required=True)
        command.add_argument("--until", type=_day, required=True)
    args = parser.parse_args(argv)
    if args.command == "prs":
        result = pr_metrics(args.repo, args.since, args.until)
    else:
        if not args.folder.is_dir():
            print(f"loop-metrics: no session records at {args.folder}", file=sys.stderr)
            return 1
        result = session_metrics(args.folder, args.since, args.until)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
