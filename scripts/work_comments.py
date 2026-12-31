"""What the comments of a ticket say: who holds it, and whether the operator has answered.

Shared by work_next.py and work_ticket.py; plain functions of what GitHub
returned, without access to it. The rules are in docs/specifications/work-priority-specification.md.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterable
import unicodedata

COMMENT_FIELDS = "id databaseId url createdAt lastEditedAt body author { login __typename } editor { login __typename }"

CLAIMED = re.compile(r"Claimed by: (\S.*)")
ENDED = re.compile(r"Claim ended\b")
ASKED = re.compile(r"Claim ended, blocked\b")
LIFTED = re.compile(r"Block lifted\b")
SIGNED = re.compile(r"Written by: (\S.*)")
# On any line, also in bold. Not in a quoted line: who answers with "Quote reply"
# repeats the question, and with it the signature of the agent that asked.
SIGNATURE = re.compile(r"^[\s*_`~-]*written\s+by[\s*_`]*:", re.I | re.M)

NO_QUESTION = "blocked, but its comments hold no question"
FOREIGN_EDIT = "the operator's answer doesn't count: someone else edited it"
QUESTION_EDITED = "the operator's answer doesn't count: the question was edited after it"
FIELD_CHANGED = "the operator's answer doesn't count: the field Blocked was changed after the question"


def clean(text: object) -> str:
    """Text by others, safe to print: no control or format characters, one line."""
    kept = "".join(" " if c.isspace() else c for c in str(text)
                   if c.isspace() or unicodedata.category(c) not in ("Cc", "Cf", "Co", "Cs"))
    return re.sub(r"\s+", " ", kept).strip()


@dataclass(frozen=True)
class Comment:
    id: str
    order: tuple[str, int]  # time of writing, then GitHub's number
    account: str
    body: str
    url: str = ""
    edited: str | None = None  # when last
    editor: str | None = None  # and by which account

    @property
    def first(self) -> str:
        return self.body.strip().splitlines()[0].strip() if self.body.strip() else ""

    @property
    def claimer(self) -> str | None:
        match = CLAIMED.fullmatch(self.first)
        return clean(match[1]) if match else None

    @property
    def signer(self) -> str | None:
        match = SIGNED.fullmatch(self.body.strip().splitlines()[-1].strip()) if self.body.strip() else None
        return self.claimer or (clean(match[1]) if match else None)

    @property
    def from_a_session(self) -> bool:
        """Signed, or written by one of the commands: not the operator's own words."""
        return bool(SIGNATURE.search(self.body) or any(p.match(self.first) for p in (CLAIMED, ENDED, LIFTED)))

    @property
    def edited_by_another(self) -> bool:
        return self.edited is not None and self.editor != self.account


@dataclass(frozen=True)
class Verdict:
    """The newest question on a blocked ticket, and the answer that counts."""
    question: Comment | None = None
    answer: Comment | None = None
    problem: str | None = None


def account_of(actor: dict | None) -> str:
    login = (actor or {}).get("login") or ""
    if (actor or {}).get("__typename") == "Bot" and not login.endswith("[bot]"):
        login += "[bot]"  # a person can't have this ending, so an App's name can't be imitated
    return login


def comment_of(node: dict) -> Comment:
    return Comment(node["id"], (node["createdAt"], node["databaseId"]), account_of(node.get("author")),
                   node.get("body") or "", node.get("url") or "", node.get("lastEditedAt"),
                   account_of(node.get("editor")) or None)


def comments_of(nodes: Iterable[dict]) -> list[Comment]:
    return sorted((comment_of(n) for n in nodes if n), key=lambda c: c.order)


def open_claims(comments: list[Comment], accounts: list[str]) -> list[Comment]:
    """The open claims by the configured accounts, earliest first."""
    found: list[Comment] = []
    for comment in comments:
        if comment.account not in accounts:
            continue
        if ENDED.match(comment.first):
            found = []
        elif comment.claimer:
            found.append(comment)
    return found


def judge(comments: list[Comment], accounts: list[str], operator: str | None, asked_at: str | None) -> Verdict:
    """Has the operator answered the newest question? `asked_at`: when the field Blocked was last set.

    The newest comment by the operator decides. If it doesn't count, an earlier
    one doesn't either: the operator may have changed their mind in the newer one.
    """
    question = next((c for c in reversed(comments) if c.account in accounts and ASKED.match(c.first)), None)
    if question is None:
        return Verdict(problem=NO_QUESTION)
    answers = [c for c in comments if operator and c.account == operator and c.order > question.order
               and (c.edited_by_another or c.body.strip() and not c.from_a_session)]
    if not answers:
        return Verdict(question)
    answer = answers[-1]
    if answer.edited_by_another:
        return Verdict(question, problem=FOREIGN_EDIT)
    if question.edited and question.edited >= answer.order[0]:
        return Verdict(question, problem=QUESTION_EDITED)
    # work-block sets the field first and asks after it. A newer field is another
    # question, whose comment isn't there yet, or a change by hand.
    if not asked_at or asked_at > question.order[0]:
        return Verdict(question, problem=FIELD_CHANGED)
    return Verdict(question, answer)
