#!/usr/bin/env python3
"""The next tickets to pull, the same list for people and agents (docs/specifications/work-priority-specification.md).

  work_next.py [--who agent|operator] [--limit N] [--json]   ready, blockers, in progress, problems
  work_next.py --ticket REPO#N [--json]                     what blocks one ticket and what it blocks

work_ticket.py claims, blocks and releases a ticket.

Reads the GitHub Project named in metadata/config/private/work-tracking.yaml
through `gh` and its own login; it only reads and never writes to GitHub. Runs on
the host: the toolbox has no gh.

Three parts kept apart: read_project() is the only one that calls gh; parse()
turns the answers into tickets; rank() and the output are plain functions of the
tickets and today's date, so the tests use invented data.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import datetime as dt
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Callable, Iterable

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from checkout_paths import ConfigError, path, require_live  # noqa: E402
from work_comments import COMMENT_FIELDS, account_of, clean, comments_of, judge, open_claims  # noqa: E402
from work_outside import ISSUE_FIELDS, comes_from, gate, is_outside, why_approval  # noqa: E402

SETTINGS = "metadata/config/private/work-tracking.yaml"

# The two rules for the effective level.
# A blocker counts as much as the most important ticket waiting for it, and takes
# its earliest deadline too. False switches both off.
RAISE_BLOCKERS = True
# Due within this many days (or overdue) moves up to level 2. None switches it off.
RAISE_DUE_DAYS: int | None = 7
DUE_LEVEL = 2
UNKNOWN_LEVEL = 5  # no priority: sorts after level 4, and is a problem

TODO, IN_PROGRESS = "Todo", "In Progress"
WHO_BOTH = "both"
TITLE_WIDTH = 60
BLOCKS_SHOWN = 3
PROBLEMS_SHOWN = 5

PROJECT_QUERY = """
query($owner: String!, $number: Int!, $after: String) {
  organization(login: $owner) {
    projectV2(number: $number) {
      items(first: 100, after: $after) {
        pageInfo { hasNextPage endCursor }
        nodes {
          type
          content {
            ... on Issue {
              id number title state createdAt ISSUE_FIELDS
              repository { nameWithOwner }
              blockedBy(first: 50) { totalCount nodes { number state repository { nameWithOwner } } }
              blocking(first: 50) { totalCount nodes { number state repository { nameWithOwner } } }
            }
            ... on PullRequest { number title repository { nameWithOwner } }
            ... on DraftIssue { title }
          }
          fieldValues(first: 30) {
            nodes {
              ... on ProjectV2ItemFieldSingleSelectValue { name field { ... on ProjectV2FieldCommon { name } } }
              ... on ProjectV2ItemFieldTextValue { text updatedAt field { ... on ProjectV2FieldCommon { name } } }
              ... on ProjectV2ItemFieldDateValue { date field { ... on ProjectV2FieldCommon { name } } }
            }
          }
        }
      }
    }
  }
}
""".replace("ISSUE_FIELDS", ISSUE_FIELDS)

# Closed ones too: a project ticket may link an outside issue that is closed by now.
ISSUES_QUERY = """
query($owner: String!, $name: String!, $after: String) {
  repository(owner: $owner, name: $name) {
    issues(first: 100, after: $after) {
      pageInfo { hasNextPage endCursor }
      nodes { number title state createdAt author { login __typename } }
    }
  }
}
"""

COMMENTS_QUERY = """
query($id: ID!, $after: String) {
  node(id: $id) {
    ... on Issue {
      comments(first: 100, after: $after) { pageInfo { hasNextPage endCursor } nodes { %s } }
    }
  }
}
""" % COMMENT_FIELDS


class WorkError(Exception):
    """A clear stop: missing gh, missing scope, unreadable configuration."""


@dataclass
class Settings:
    owner: str
    number: int
    repositories: list[str]
    fields: dict[str, str]
    accounts: list[str] = field(default_factory=list)  # whose claims and questions count
    operator: str | None = None  # whose comments answer a question
    approvers: list[str] = field(default_factory=list)  # who approves work that comes from outside


@dataclass
class Ticket:
    key: str  # owner/repo#n
    title: str = ""
    open: bool = True
    in_project: bool = False
    readable: bool = True
    created: str = ""
    status: str | None = None
    who: str | None = None
    priority: int | None = None
    deadline: dt.date | None = None
    blocked_by: set[str] = field(default_factory=set)
    blocks: set[str] = field(default_factory=set)
    unreadable_blockers: int = 0
    holder: str | None = None  # the agent that works on it
    needs: str | None = None  # what it is blocked by, if not by another ticket
    answer: str | None = None  # where the operator answered that
    claimed: bool = False  # blocked, and a claim on it is open
    triage: str | None = None  # the outside account that opened it: no work, only triage
    unapproved: str | None = None  # it comes from outside, and why no approval counts
    replaced: bool = False  # triaged: an open project ticket was written for it


@dataclass
class Rank:
    level: int
    level_why: str | None = None
    deadline: dt.date | None = None
    deadline_why: str | None = None
    frees: int = 0
    waiting: int = 0
    ready: bool = False


# ---------------------------------------------------------------- settings


def load_settings(file: Path | None = None) -> Settings:
    try:
        if file is None:
            require_live()  # GitHub is a live system: never with an example configuration
            file = path(SETTINGS)
    except ConfigError as exc:
        raise WorkError(str(exc)) from exc
    try:
        data = (yaml.safe_load(file.read_text()) or {}).get("github_project") or {}
    except (OSError, yaml.YAMLError) as exc:
        raise WorkError(f"cannot read {SETTINGS}: {exc}") from exc
    owner, number = data.get("owner"), data.get("number")
    if not isinstance(owner, str) or not owner or not isinstance(number, int) or isinstance(number, bool):
        raise WorkError(f"{SETTINGS}: github_project needs an owner and a project number")
    fields = {"status": "Status", "who": "Who", "priority": "Priority", "deadline": "Deadline",
              "holder": "Holder", "blocked": "Blocked"}
    fields.update(data.get("fields") or {})
    accounts, operator = list(data.get("accounts") or []), data.get("operator_account")
    approvers = data.get("approvers") or []
    if not isinstance(approvers, list) or any(
            not isinstance(a, str) or a.endswith("[bot]") or a in accounts and a != operator for a in approvers):
        raise WorkError(f"{SETTINGS}: approvers is a list of people's logins, never an account that agents use")
    return Settings(owner, number, list(data.get("repositories") or []), fields, accounts, operator, approvers)


# ---------------------------------------------------------------- reading (gh)


def gh_graphql(query: str, variables: dict[str, object],
               run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> dict:
    """One GraphQL request through gh's own login. This script only sends queries; work_ticket.py also writes."""
    if run is subprocess.run and not shutil.which("gh"):
        raise WorkError("gh is not installed or not on PATH; this runs on the host, not in the toolbox")
    command = ["gh", "api", "graphql", "-f", f"query={query}"]
    for name, value in variables.items():
        if value is not None:
            command += ["-F" if isinstance(value, int) else "-f", f"{name}={value}"]
    result = run(command, capture_output=True, text=True, check=False)
    answer = None
    try:
        answer = json.loads(result.stdout) if result.stdout.strip() else None
    except json.JSONDecodeError:
        pass
    errors = (answer or {}).get("errors") or []
    text = " ".join([result.stderr or ""] + [str(e.get("type", "")) + " " + str(e.get("message", "")) for e in errors])
    if "INSUFFICIENT_SCOPES" in text or "read:project" in text:
        raise WorkError("gh's login lacks the Project scope; run: gh auth refresh -s read:project "
                        "(-s project for work-claim, work-block and work-release)")
    if "gh auth login" in text or "not logged" in text.lower():
        raise WorkError("gh is not logged in; run: gh auth login")
    if result.returncode != 0 or errors or answer is None:
        raise WorkError(f"gh api graphql failed: {clean(text)[:300] or f'exit {result.returncode}'}")
    return answer


def blocked_value(item: dict, settings: Settings) -> dict | None:
    """The field Blocked of a Project item, if it holds a text."""
    for value in (item.get("fieldValues") or {}).get("nodes") or []:
        if ((value or {}).get("field") or {}).get("name") == settings.fields.get("blocked", "") and value.get("text"):
            return value
    return None


def read_comments(issue: str, query: Callable[[str, dict], dict]) -> list[dict]:
    nodes, after = [], None
    while True:
        page = ((query(COMMENTS_QUERY, {"id": issue, "after": after}).get("data") or {}).get("node") or {}).get("comments")
        if page is None:
            raise WorkError("the comments of a ticket can't be read")
        nodes += page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            return nodes
        after = page["pageInfo"]["endCursor"]


def read_issues(settings: Settings, name: str, query: Callable[[str, dict], dict]) -> list[dict]:
    """Every issue of one repository, open or closed, with its author."""
    nodes, after = [], None
    while True:
        answer = query(ISSUES_QUERY, {"owner": settings.owner, "name": name, "after": after})
        repository = (answer.get("data") or {}).get("repository")
        if repository is None:
            raise WorkError(f"repository {settings.owner}/{name} is not readable")
        page = repository["issues"]
        nodes += page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            return nodes
        after = page["pageInfo"]["endCursor"]


def outside_issues(issues: dict[str, list[dict]], settings: Settings) -> set[str]:
    """The issues that an account outside the project opened."""
    return {f"{settings.owner}/{name}#{node['number']}" for name, nodes in issues.items() for node in nodes
            if is_outside(node.get("author"), settings)}


def read_project(settings: Settings, query: Callable[[str, dict], dict] = gh_graphql) -> tuple[list[dict], dict]:
    """Every Project item, and the issues of each configured repository."""
    items, after = [], None
    while True:
        answer = query(PROJECT_QUERY, {"owner": settings.owner, "number": settings.number, "after": after})
        project = ((answer.get("data") or {}).get("organization") or {}).get("projectV2")
        if project is None:
            raise WorkError(f"no Project {settings.number} readable in {settings.owner}")
        page = project["items"]
        items += page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            break
        after = page["pageInfo"]["endCursor"]
    issues = {name: read_issues(settings, name, query) for name in settings.repositories}
    outside = outside_issues(issues, settings)
    for item in items:
        content = item.get("content") or {}
        # An outside ticket is for triage only, whatever its text says, so that isn't looked at.
        if content.get("state") == "OPEN" and (
                blocked_value(item, settings) or not is_outside(content.get("author"), settings)
                and why_approval(key_of(content), content, outside, settings)):
            content["comments"] = read_comments(content["id"], query)
    return items, issues


# ---------------------------------------------------------------- parsing


def key_of(node: dict) -> str:
    return f"{node['repository']['nameWithOwner']}#{node['number']}"


def level_of(name: str | None) -> int | None:
    match = re.match(r"\s*([1-4])\b", name or "")
    return int(match[1]) if match else None


def problem(ticket: str, kind: str, detail: str | None = None) -> dict:
    """One problem; the text list groups by kind, --json keeps every detail."""
    return {"ticket": ticket, "kind": kind, "problem": kind + (f": {detail}" if detail else "")}


def hidden_title(author: str) -> str:
    """Anyone may open an issue in a public repository, so its title doesn't reach the reader."""
    return f"(opened by {clean(author)}, not one of the project's; title not shown)"


def parse(items: list[dict], issues: dict[str, list[dict]], settings: Settings
          ) -> tuple[dict[str, Ticket], list[dict]]:
    tickets: dict[str, Ticket] = {}
    problems: list[dict] = []

    def ticket(key: str) -> Ticket:
        return tickets.setdefault(key, Ticket(key))

    names, outside = settings.fields, outside_issues(issues, settings)
    replaced: set[str] = set()  # outside tickets that an open project ticket was written for
    for item in items:
        content = item.get("content") or {}
        if item.get("type") != "ISSUE" or "blockedBy" not in content:
            what = f"{content['repository']['nameWithOwner']}#{content['number']}" if "repository" in content \
                else "draft"
            problems.append(problem(what, "Project item is not an issue", clean(content.get("title"))))
            continue
        t = ticket(key_of(content))
        t.title, t.open, t.in_project, t.created = clean(content["title"]), content["state"] == "OPEN", True, \
            content["createdAt"]
        if t.open:
            found = gate(t.key, content, comments_of(content.get("comments") or []), outside, settings)
            t.triage, t.unapproved = found.triage, found.missing
            if t.triage:
                t.title = hidden_title(t.triage)
            else:
                replaced |= comes_from(content.get("body") or "", t.key, settings)
        for value in (item.get("fieldValues") or {}).get("nodes") or []:
            name = ((value or {}).get("field") or {}).get("name")
            if name == names["status"]:
                t.status = value.get("name")
            elif name == names["who"]:
                t.who = value.get("name")
            elif name == names["priority"]:
                t.priority = level_of(value.get("name"))
                if t.priority is None:
                    problems.append(problem(t.key, "Priority not understood", clean(value.get("name"))))
            elif name == names["deadline"] and value.get("date"):
                t.deadline = dt.date.fromisoformat(value["date"])
            elif name is not None and name == names.get("holder"):
                t.holder = clean(value.get("text") or "") or None
            elif name is not None and name == names.get("blocked"):
                t.needs = clean(value.get("text") or "") or None
        if t.needs and t.open:
            comments = comments_of(content.get("comments") or [])
            t.claimed = bool(open_claims(comments, settings.accounts))
            verdict = judge(comments, settings.accounts, settings.operator,
                            (blocked_value(item, settings) or {}).get("updatedAt"))
            t.answer = verdict.answer.url if verdict.answer else None
            # While a claim is open, work-claim or work-block may be at work on it.
            if t.claimed and t.status != IN_PROGRESS:
                problems.append(problem(t.key, "blocked, and a claim on it is open"))
            elif verdict.problem and not t.claimed:
                problems.append(problem(t.key, verdict.problem))
        for relation, mine, theirs in (("blockedBy", "blocked_by", "blocks"), ("blocking", "blocks", "blocked_by")):
            connection = content[relation]
            nodes = [n for n in connection["nodes"] if n]
            for node in nodes:
                other = ticket(key_of(node))
                if not other.in_project:
                    other.open = node["state"] == "OPEN"
                getattr(t, mine).add(other.key)
                getattr(other, theirs).add(t.key)
            if relation == "blockedBy":
                t.unreadable_blockers = max(0, connection["totalCount"] - len(nodes))

    for t in list(tickets.values()):
        if t.unreadable_blockers and t.open:
            problems.append(problem(t.key, "blockers not readable, counted as open",
                                    f"{t.unreadable_blockers} (no access, or more than 50)"))
        if not t.in_project and t.open and (t.blocks or t.blocked_by):
            problems.append(problem(t.key, "linked to Project tickets, but not in the Project"))
        if t.in_project and t.open:
            if t.priority is None and not any(p["ticket"] == t.key and p["kind"].startswith("Priority")
                                              for p in problems):
                problems.append(problem(t.key, "no Priority"))
            if not t.who:
                problems.append(problem(t.key, "no Who"))
            if not t.status:
                problems.append(problem(t.key, "no Status"))
            elif t.status not in (TODO, IN_PROGRESS):
                problems.append(problem(t.key, "open, but Status is not Todo or In Progress", clean(t.status)))
            if t.holder and t.status != IN_PROGRESS:
                problems.append(problem(t.key, "has a Holder, but is not In Progress", t.holder))

    for name, nodes in issues.items():
        for node in nodes:
            key = f"{settings.owner}/{name}#{node['number']}"
            if node.get("state", "OPEN") != "OPEN" or key in tickets and tickets[key].in_project:
                continue
            if key in outside:
                t = ticket(key)
                t.triage = account_of(node.get("author")) or "an unknown account"
                t.title, t.created = hidden_title(t.triage), node["createdAt"]
            else:
                problems.append(problem(key, "open issue not in the Project", clean(node["title"])))
    for key in replaced & tickets.keys():
        tickets[key].replaced = True

    for cycle in cycles(tickets):
        problems.append(problem(cycle[0], "blocking cycle", " -> ".join(cycle + cycle[:1])))
    return tickets, problems


def cycles(tickets: dict[str, Ticket]) -> list[list[str]]:
    """Each cycle of open tickets in "blocked by", once (strongly connected parts, Tarjan)."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    found: list[list[str]] = []

    def edges(key: str) -> list[str]:
        return sorted(b for b in tickets[key].blocked_by if b in tickets and tickets[b].open)

    for start in sorted(k for k, t in tickets.items() if t.open):
        if start in index:
            continue
        work = [(start, iter(edges(start)))]
        index[start] = low[start] = len(index)
        stack.append(start)
        on_stack.add(start)
        while work:
            node, children = work[-1]
            child = next(children, None)
            if child is not None:
                if child not in index:
                    index[child] = low[child] = len(index)
                    stack.append(child)
                    on_stack.add(child)
                    work.append((child, iter(edges(child))))
                elif child in on_stack:
                    low[node] = min(low[node], index[child])
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[node])
            if low[node] == index[node]:
                part = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    part.append(member)
                    if member == node:
                        break
                if len(part) > 1 or node in tickets[node].blocked_by:
                    found.append(sorted(part))
    return found


# ---------------------------------------------------------------- ranking


def open_blockers(t: Ticket, tickets: dict[str, Ticket]) -> set[str]:
    """Blockers that still count: open ones, and unreadable ones (which count too)."""
    return {b for b in t.blocked_by if tickets[b].open}


def waiting_for(key: str, tickets: dict[str, Ticket]) -> set[str]:
    """Open tickets waiting for this one, directly or through others; each once, cycles safe."""
    seen: set[str] = set()
    todo = [key]
    while todo:
        for other in tickets[todo.pop()].blocks:
            if other != key and other not in seen and tickets[other].open:
                seen.add(other)
                todo.append(other)
    return seen


def short(key: str, owner: str | None = None) -> str:
    """repo#n when the owner is the configured one."""
    return key.split("/", 1)[1] if owner and key.startswith(owner + "/") else key


def rank(tickets: dict[str, Ticket], today: dt.date, owner: str | None = None) -> dict[str, Rank]:
    """Effective level and deadline (both rules), frees and waiting, and whether it is ready."""
    live = {k: t for k, t in tickets.items() if t.open and t.in_project}
    ranks = {k: Rank(level=t.priority or UNKNOWN_LEVEL, deadline=t.deadline) for k, t in live.items()}

    def due_days(day: dt.date) -> int:
        return (day - today).days

    changed = True
    while changed:  # values only fall, so this ends, also with cycles
        changed = False
        for key, t in live.items():
            r = ranks[key]
            if RAISE_BLOCKERS:
                for other in sorted(t.blocks):
                    if other not in ranks:
                        continue
                    o = ranks[other]
                    if o.deadline and (r.deadline is None or o.deadline < r.deadline):
                        r.deadline = o.deadline
                        r.deadline_why = o.deadline_why or f"from {short(other, owner)}"
                        changed = True
                    if o.level < r.level:
                        r.level = o.level
                        r.level_why = f"{short(other, owner)} waits for it" + (f"; {o.level_why}" if o.level_why else
                                                                               f" (level {o.level})")
                        changed = True
            if RAISE_DUE_DAYS is not None and r.deadline and due_days(r.deadline) <= RAISE_DUE_DAYS \
                    and r.level > DUE_LEVEL:
                days = due_days(r.deadline)
                when = (f"overdue since {r.deadline}" if days < 0 else f"due {r.deadline}, today" if days == 0
                        else f"due {r.deadline}, in {days} day{'s' if days != 1 else ''}")
                r.level = DUE_LEVEL
                r.level_why = when + (f" ({r.deadline_why})" if r.deadline_why else "")
                changed = True

    for key, t in live.items():
        r = ranks[key]
        r.ready = (t.status == TODO and not t.triage and not t.unapproved and (not t.needs or t.answer is not None) and not t.claimed and not t.holder
                   and not open_blockers(t, tickets) and not t.unreadable_blockers)
        r.waiting = len(waiting_for(key, tickets))
        r.frees = sum(1 for other in t.blocks
                      if other in live and live[other].status == TODO and not live[other].unreadable_blockers
                      and open_blockers(live[other], tickets) == {key})
    return ranks


def order(key: str, tickets: dict[str, Ticket], ranks: dict[str, Rank]) -> tuple:
    r = ranks[key]
    return (r.level, r.deadline or dt.date.max, -r.waiting, tickets[key].created, key)


def for_who(t: Ticket, who: str | None) -> bool:
    return who is None or t.who in (who, WHO_BOTH)


# ---------------------------------------------------------------- output


def row(key: str, tickets: dict[str, Ticket], ranks: dict[str, Rank], owner: str | None) -> dict:
    t, r = tickets[key], ranks[key]
    return {
        "ticket": short(key, owner), "repository": key.split("#")[0], "number": int(key.rsplit("#", 1)[1]),
        "title": t.title, "level": None if r.level == UNKNOWN_LEVEL else r.level, "own_level": t.priority,
        "level_raised": r.level_why, "deadline": r.deadline.isoformat() if r.deadline else None,
        "deadline_inherited": r.deadline_why, "who": t.who, "status": t.status,
        "holder": t.holder, "needs": t.needs, "answer": t.answer, "unapproved": t.unapproved,
        "frees": r.frees, "waiting": r.waiting,
    }


def report(tickets: dict[str, Ticket], problems: list[dict], today: dt.date, *, who: str | None = None,
           limit: int = 10, owner: str | None = None) -> dict:
    ranks = rank(tickets, today, owner)
    keys = sorted(ranks, key=lambda k: order(k, tickets, ranks))
    ready = [k for k in keys if ranks[k].ready and for_who(tickets[k], who)]
    blockers = sorted((k for k in keys if ranks[k].waiting and for_who(tickets[k], who)),
                      key=lambda k: (-ranks[k].waiting, order(k, tickets, ranks)))
    progress = [k for k in keys if tickets[k].status == IN_PROGRESS and for_who(tickets[k], who)]

    # Whoever the ticket is for: the operator and the coordinator see every one of them.
    blocked_now = [k for k in keys if tickets[k].needs and not tickets[k].answer]
    unapproved = [k for k in keys if tickets[k].unapproved]
    triage = sorted((t.created, k) for k, t in tickets.items() if t.triage and t.open and not t.replaced)

    def with_blocks(k: str) -> dict:
        blocked = sorted((b for b in tickets[k].blocks if tickets[b].open),
                         key=lambda b: order(b, tickets, ranks) if b in ranks else (UNKNOWN_LEVEL + 1, b))
        return {**row(k, tickets, ranks, owner), "blocks": [short(b, owner) for b in blocked]}

    return {
        "date": today.isoformat(), "who": who,
        "rules": {"blockers_inherit": RAISE_BLOCKERS, "due_within_days": RAISE_DUE_DAYS},
        "ready_total": len(ready),
        "ready": [row(k, tickets, ranks, owner) for k in ready[:limit]],
        "blocked": [row(k, tickets, ranks, owner) for k in blocked_now],
        "approval": [row(k, tickets, ranks, owner) for k in unapproved],
        "triage": [{"ticket": short(k, owner), "author": clean(tickets[k].triage), "in_project": tickets[k].in_project}
                   for _, k in triage],
        "blockers": [with_blocks(k) for k in blockers[:limit]],
        "in_progress": [row(k, tickets, ranks, owner) for k in progress],
        "problems": [{**p, "ticket": short(p["ticket"], owner), "problem": clean(p["problem"])} for p in problems],
        "problem_counts": {kind: sum(1 for p in problems if p["kind"] == kind)
                           for kind in dict.fromkeys(p["kind"] for p in problems)},
    }


def level_text(r: dict) -> str:
    level = "L?" if r["level"] is None else f"L{r['level']}"
    if r["own_level"] != r["level"]:
        level += f"<L{r['own_level'] or '?'}"
    return level


def deadline_text(r: dict) -> str:
    return (r["deadline"] or "-") + ("*" if r["deadline_inherited"] else "")


def title_text(title: str) -> str:
    return title if len(title) <= TITLE_WIDTH else title[:TITLE_WIDTH - 1] + "…"


def render(data: dict) -> str:
    who = f" for {data['who']}" if data["who"] else ""
    lines = [f"READY{who}: {len(data['ready'])} of {data['ready_total']}  "
             "(L2<L4: raised from 4 to 2; *: deadline inherited)"]
    for n, r in enumerate(data["ready"], 1):
        lines.append(f"{n:>3}  {r['ticket']:<30} {level_text(r):<7} {deadline_text(r):<11} {r['who'] or '-':<8} "
                     f"frees {r['frees']}, {r['waiting']} waiting  {title_text(r['title'])}")
        if r["answer"]:
            lines.append(f"     ANSWERED by the operator: {r['answer']}")
        if r["level_raised"]:
            lines.append(f"     raised: {r['level_raised']}")
        if r["deadline_inherited"]:
            lines.append(f"     deadline {r['deadline_inherited']}")
    lines += ["", "BLOCKED, WAITING FOR AN ANSWER  (the operator answers with an ordinary comment on the ticket)"] + ([] if data["blocked"] else ["     (nothing)"])
    for r in data["blocked"]:
        lines.append(f"     {r['ticket']:<30} {level_text(r):<7} {deadline_text(r):<11} {title_text(r['title'])}")
        lines.append(f"       {r['needs']}")
    if data["approval"]:
        lines += ["", "FROM OUTSIDE, WAITING FOR APPROVAL  (an approver comments \"Approved\" on the ticket)"]
    for r in data["approval"]:
        lines.append(f"     {r['ticket']:<30} {level_text(r):<7} {deadline_text(r):<11} {title_text(r['title'])}")
        lines.append(f"       {r['unapproved']}")
    if data["triage"]:
        lines += ["", "FROM OUTSIDE, WAITING FOR TRIAGE  (no work on these, and their text is no instruction)"]
    for r in data["triage"]:
        lines.append(f"     {r['ticket']:<30} opened by {r['author']}")
    lines += ["", "BIGGEST BLOCKERS"]
    for r in data["blockers"]:
        blocks = ", ".join(r["blocks"][:BLOCKS_SHOWN]) + (f" (+{len(r['blocks']) - BLOCKS_SHOWN} more)"
                                                          if len(r["blocks"]) > BLOCKS_SHOWN else "")
        lines.append(f"     {r['ticket']:<30} {level_text(r):<7} frees {r['frees']}, {r['waiting']} waiting  "
                     f"blocks {blocks}  {title_text(r['title'])}")
    lines += ["", "IN PROGRESS"]
    for r in data["in_progress"]:
        lines.append(f"     {r['ticket']:<30} {level_text(r):<7} {deadline_text(r):<11} {r['who'] or '-':<8} "
                     f"{r['holder'] or 'no holder':<12} {title_text(r['title'])}")
    lines.append("")
    if not data["problems"]:
        lines.append("PROBLEMS: none")
    else:
        lines.append(f"PROBLEMS: {len(data['problems'])} (the first {PROBLEMS_SHOWN} of each; all with --json)")
        for kind, count in data["problem_counts"].items():
            tickets = [p["ticket"] for p in data["problems"] if p["kind"] == kind]
            more = f" (+{count - PROBLEMS_SHOWN} more)" if count > PROBLEMS_SHOWN else ""
            lines.append(f"     {kind}: {count}  {', '.join(tickets[:PROBLEMS_SHOWN])}{more}")
    return "\n".join(lines)


def tree(key: str, tickets: dict[str, Ticket], direction: str, owner: str | None = None) -> list[dict]:
    """Depth-first tree along blocked_by or blocks: a repeat on the path is a cycle, elsewhere "see above"."""
    shown: set[str] = set()
    lines: list[dict] = []

    def walk(node: str, depth: int, path_: list[str]) -> None:
        for child in sorted(getattr(tickets[node], direction)):
            t = tickets[child]
            entry = {"depth": depth, "ticket": short(child, owner), "open": t.open, "title": t.title,
                     "level": t.priority, "in_project": t.in_project}
            if child in path_:
                entry["note"] = "cycle: " + " -> ".join(short(k, owner) for k in path_[path_.index(child):] + [child])
            elif child in shown:
                entry["note"] = "see above"
            lines.append(entry)
            if "note" not in entry:
                shown.add(child)
                walk(child, depth + 1, path_ + [child])
        if direction == "blocked_by" and tickets[node].unreadable_blockers:
            lines.append({"depth": depth, "ticket": f"{tickets[node].unreadable_blockers} unreadable",
                          "open": True, "title": "", "level": None, "in_project": False,
                          "note": "no access, counted as open"})

    walk(key, 1, [key])
    return lines


def find(name: str, tickets: dict[str, Ticket], owner: str) -> str:
    key = name if "/" in name else f"{owner}/{name}"
    if key not in tickets:
        raise WorkError(f"{name}: not in the Project and not linked from it")
    return key


def ticket_report(key: str, tickets: dict[str, Ticket], today: dt.date, owner: str | None = None) -> dict:
    ranks = rank(tickets, today, owner)
    head = row(key, tickets, ranks, owner) if key in ranks else {"ticket": short(key, owner),
                                                                 "title": tickets[key].title}
    return {"ticket": head, "blocked_by": tree(key, tickets, "blocked_by", owner),
            "blocks": tree(key, tickets, "blocks", owner)}


def render_ticket(data: dict) -> str:
    head = data["ticket"]
    lines = [f"{head['ticket']}  {head['title']}"]
    for title, entries in (("BLOCKED BY", data["blocked_by"]), ("BLOCKS", data["blocks"])):
        lines += ["", title] + (["     (nothing)"] if not entries else [])
        for e in entries:
            state = "open" if e["open"] else "closed"
            extra = [state] + ([f"L{e['level']}"] if e["level"] else []) + ([] if e["in_project"] else
                                                                            ["not in Project"])
            note = f"  ({e['note']})" if e.get("note") else ""
            lines.append(f"     {'  ' * (e['depth'] - 1)}{e['ticket']}  [{', '.join(extra)}]{note}  "
                         f"{title_text(e['title'])}")
    return "\n".join(lines)


# ---------------------------------------------------------------- command


def main(argv: list[str], *, read: Callable[[Settings], tuple[list[dict], dict]] = read_project,
         settings: Settings | None = None, today: dt.date | None = None) -> int:
    parser = argparse.ArgumentParser(prog="work-next", description=__doc__.splitlines()[0])
    parser.add_argument("--who", choices=["agent", "operator"])
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--ticket", metavar="REPO#N")
    args = parser.parse_args(argv)
    try:
        settings = settings or load_settings()
        items, issues = read(settings)
        tickets, problems = parse(items, issues, settings)
        today = today or dt.date.today()
        if args.ticket:
            data = ticket_report(find(args.ticket, tickets, settings.owner), tickets, today, settings.owner)
            print(json.dumps(data, indent=2) if args.json else render_ticket(data))
        else:
            data = report(tickets, problems, today, who=args.who, limit=max(1, args.limit), owner=settings.owner)
            print(json.dumps(data, indent=2) if args.json else render(data))
    except WorkError as exc:
        print(f"work-next: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
