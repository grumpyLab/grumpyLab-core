"""Tickets from outside: which ones agents only triage, and which ones need an approver's word first.

Shared by work_next.py and work_ticket.py; plain functions of what GitHub returned,
without access to it. The rules are in docs/specifications/ai-pdlc-specification.md#outside-tickets.

A ticket by an account outside the project is for triage only. A project ticket that
comes from one (the label "outside", or a link to an outside issue) can be claimed once
an approver has approved it as it stands now. Who wrote what comes from GitHub, never
from the text, and whatever can't be told counts as outside.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Collection

from work_comments import Comment, account_of

LABEL = "outside"
# What the checks need of an issue, besides its number, repository and comments.
ISSUE_FIELDS = """author { login __typename } body lastEditedAt labels(first: 100) { nodes { name } }
      timelineItems(last: 1, itemTypes: [RENAMED_TITLE_EVENT]) { nodes { ... on RenamedTitleEvent { createdAt } } }"""

APPROVED = re.compile(r"(?:i approve|approved)[.!]?", re.I)  # the whole first line
# "From outside:" at the start of a line, also in bold, in a list, quoted, in a tag or a comment:
# whatever stands before it but a word. Strangers write these texts, so each pattern has one way
# only to match a character; with two, a row of "<>" doubles the time with each pair.
TAG = re.compile(r"</?[A-Za-z][^<>]*>")
FROM = re.compile(r"[\W\d_]*from\s+outside(?:[^\w:：]|_)*[:：](.*)", re.I)
URL = re.compile(r"github\.com/([\w.-]+)/([\w.-]+)/issues/(\d+)", re.I)
SHORT = re.compile(r"(?<![\w/.-])(?:(?:([\w.-]+)/)?([\w.-]+))?#(\d+)\b")
GH = re.compile(r"\bGH-(\d+)\b", re.I)

NO_APPROVAL = "no approver has approved it"
OTHER_WORDS = "the approver's newest comment is no approval"
WITHDRAWN = ("the approval was withdrawn by the approver's own later comment or answer; "
             'one that starts with the line "Approved" gives it again')
EDITED = "the approver's newest comment was edited, so it doesn't count"
CHANGED = "its title or text changed after the approval"


@dataclass(frozen=True)
class Gate:
    """Whether a ticket may be worked on. Neither field set: it may."""
    triage: str | None = None  # the outside account that opened it
    missing: str | None = None  # why it needs an approval, and why it has none that counts


def is_outside(actor: dict | None, settings) -> bool:
    known = {*settings.accounts, *settings.approvers, *([settings.operator] if settings.operator else [])}
    return account_of(actor) not in known


def mentioned(text: str, key: str, settings) -> set[str]:
    """The project's issues that a text names, as owner/repo#n; `key` is the ticket with the text."""
    own = key.split("#")[0].split("/", 1)[1]
    names = {name.lower(): name for name in settings.repositories}
    found = [(m[1], m[2], m[3]) for m in URL.finditer(text)]
    found += [(m[1], m[2] or own, m[3]) for m in SHORT.finditer(text)]
    found += [(None, own, m[1]) for m in GH.finditer(text)]
    return {f"{settings.owner}/{names[name.lower()]}#{int(number)}" for owner, name, number in found
            if (owner or settings.owner).lower() == settings.owner.lower() and name.lower() in names} - {key}


def from_lines(text: str) -> list[str]:
    """What stands after "From outside:" on each such line."""
    return [match[1] for line in text.splitlines() if (match := FROM.match(TAG.sub(" ", line)))]


def comes_from(text: str, key: str, settings) -> set[str]:
    """The outside tickets that this one replaces, by its lines "From outside: REPO#N"."""
    return {k for line in from_lines(text) for k in mentioned(line, key, settings)}


def why_approval(key: str, issue: dict, outside: Collection[str], settings) -> str | None:
    """Why a project ticket needs an approval, if it does. `outside`: the issues that outside accounts opened."""
    if any((label or {}).get("name", "").lower() == LABEL for label in (issue.get("labels") or {}).get("nodes") or []):
        return f"it has the label {LABEL}"
    # Whatever the line names, or nothing: a moved or mistyped ticket can't be looked up.
    if from_lines(issue.get("body") or ""):
        return 'it has a line "From outside:"'
    linked = sorted(mentioned(issue.get("body") or "", key, settings) & set(outside))
    return f"it links {linked[0].split('/', 1)[1]}, which an outside account opened" if linked else None


def changed_at(issue: dict) -> str:
    """When the title or the text last changed; empty if never."""
    renamed = [(event or {}).get("createdAt") or "" for event in (issue.get("timelineItems") or {}).get("nodes") or []]
    return max([issue.get("lastEditedAt") or "", *renamed])


def approval_problem(comments: list[Comment], approvers: Collection[str], changed: str) -> str | None:
    """Why there is no approval that counts; None if there is one.

    Only the newest comment by an approver decides, so a later one takes the approval
    back. A session's own text, signed "Written by", is nobody's approval. One that
    somebody else edited stays in the count: it may have been the withdrawal.
    """
    own = [c for c in comments if c.account in approvers and (c.edited_by_another or c.body.strip() and not c.from_a_session)]
    if not own:
        return NO_APPROVAL
    newest = own[-1]
    if newest.edited:
        return EDITED
    if not APPROVED.fullmatch(newest.first):
        return WITHDRAWN if any(APPROVED.fullmatch(c.first) and not c.edited for c in own) else OTHER_WORDS
    # The same second doesn't tell which came first.
    return CHANGED if newest.order[0] <= changed else None


def gate(key: str, issue: dict, comments: list[Comment], outside: Collection[str], settings) -> Gate:
    if is_outside(issue.get("author"), settings):
        return Gate(triage=account_of(issue.get("author")) or "an unknown account")
    why = why_approval(key, issue, outside, settings)
    problem = approval_problem(comments, settings.approvers, changed_at(issue)) if why else None
    return Gate(missing=f"{why}, and {problem}" if problem else None)
