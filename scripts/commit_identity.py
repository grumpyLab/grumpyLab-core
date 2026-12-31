#!/usr/bin/env python3
"""Check a branch against the identity rule (docs/specifications/ai-pdlc-specification.md#identity).

  commit_identity.py [--branch NAME] [--head REV] [--base REV ...]

Without options it checks the current branch against origin/main. Which rules
it uses depends on the checkout (checkout_paths.own_configuration):

- With a configuration of its own, the installation's list in
  metadata/config/private/commit-identity.yaml: a branch name or a commit
  message, its trailers included, that holds one of its names fails, and so
  does an author or committer it doesn't list. A missing or empty list is an
  error, never a reason to check less.
- In a core alone, the general rules for everyone who opens a pull request:
  the names in metadata/naming/ai-names.yaml, in branch names and commit
  messages. Authors aren't checked. The core is public, so a branch name or a
  commit message there also may not name or link a private repository's ticket
  (`<repo>-private#N`, `.../<repo>-private/issues/N`): the private ticket links
  to the pull request instead (docs/specifications/ai-pdlc-specification.md#where-a-ticket-lives).

An installation may list retired addresses with the last day they count
(identities.retired, {person, until}), so that branches made before a change of
address pass until then; after that day they are findings like any other.

Commits that a base already has are not checked. It can't tell whether the
operator or an agent made a commit that carries the operator's name.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
import re
import subprocess
import sys

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from checkout_paths import own_configuration, path  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = "metadata/config/private/commit-identity.yaml"
GENERAL = "metadata/naming/ai-names.yaml"  # the core's own list, for a core alone
MAIN = "origin/main"
PERSON = re.compile(r"[^<>\s][^<>]* <[^<>@\s]+@[^<>@\s]+>")
TOKEN_ENDS = re.compile(r"[\s`'\"(),;<>\[\]]+")
# A private repository's ticket or pull request, by reference or by link.
PRIVATE_TICKET = re.compile(r"[\w.-]*-private(?:#\d+|/(?:issues|pull)/\d+)", re.I)


class IdentityError(Exception):
    """The check can't be made: settings or commits can't be read."""


@dataclass(frozen=True)
class Commit:
    sha: str
    author: str  # Name <address>
    committer: str
    message: str


@dataclass(frozen=True)
class Rules:
    people: frozenset[str] | None  # None: the general rules, which check no author
    merge_committers: frozenset[str]
    names: re.Pattern
    tool_files: frozenset[str]
    source: str = SETTINGS
    retired: dict[str, date] = field(default_factory=dict)  # person -> the last day they count
    public: bool = False  # a public repository: no private ticket may be named

    def listed(self, person: str, today: date) -> bool:
        return person in self.people or today <= self.retired.get(person, date.min)

    def found(self, text: str) -> list[str]:
        """The listed names in a text, as written there."""
        return sorted({match.group(0) for match in self.names.finditer(text)})

    def found_in_message(self, message: str) -> list[str]:
        """The same, without the paths of files that a tool needs under its own name."""
        words = [word for word in TOKEN_ENDS.split(message)
                 if self.tool_files.isdisjoint(word.rstrip(".:!?").split("/"))]
        return self.found(" ".join(words))


def _texts(doc: dict, key: str) -> list[str]:
    values = doc.get(key)
    if not isinstance(values, list) or not values or not all(isinstance(v, str) and v.strip() for v in values):
        raise IdentityError(f"{SETTINGS}: {key} must be a list of texts, and not empty")
    return values


def _people(identities: dict, key: str) -> frozenset[str]:
    people = frozenset(_texts(identities, key))
    if wrong := sorted(person for person in people if not PERSON.fullmatch(person)):
        raise IdentityError(f"{SETTINGS}: {key}: write {wrong[0]!r} as Name <address>")
    return people


def _retired(identities: dict) -> dict[str, date]:
    """identities.retired, optional: [{person: "Name <address>", until: YYYY-MM-DD}]."""
    entries = identities.get("retired") or []
    if not isinstance(entries, list):
        raise IdentityError(f"{SETTINGS}: retired must be a list of {{person, until}}")
    result = {}
    for entry in entries:
        person = entry.get("person") if isinstance(entry, dict) else None
        until = entry.get("until") if isinstance(entry, dict) else None
        if isinstance(until, str):
            try:
                until = date.fromisoformat(until)
            except ValueError:
                until = None
        if not isinstance(person, str) or not PERSON.fullmatch(person) or not isinstance(until, date):
            raise IdentityError(f"{SETTINGS}: retired: write {entry!r} as {{person: Name <address>, until: YYYY-MM-DD}}")
        result[person] = until
    return result


def _any_of(names: list[str]) -> str:
    return "|".join(r"[\s_-]?".join(map(re.escape, name.split())) for name in names)


def _names(doc: dict) -> re.Pattern:
    plain, versioned = _any_of(_texts(doc, "names")), _any_of(_texts(doc, "names_with_version"))
    return re.compile(rf"(?<![a-z])(?:(?:{plain})(?![a-z])|(?:{versioned})[\s._-]?v?\d[\d.]*)", re.I)


def build_rules(doc) -> Rules:
    if not isinstance(doc, dict):
        raise IdentityError(f"{SETTINGS} holds no settings")
    identities = doc.get("identities")
    if not isinstance(identities, dict):
        raise IdentityError(f"{SETTINGS}: identities is missing")
    return Rules(
        people=_people(identities, "agents") | _people(identities, "operator"),
        merge_committers=_people(identities, "merge_committers"),
        names=_names(doc),
        tool_files=frozenset(_texts(doc, "tool_files")),
        retired=_retired(identities),
    )


def build_general_rules(doc) -> Rules:
    """The rules for everyone: names only, no list of people."""
    if not isinstance(doc, dict):
        raise IdentityError(f"{GENERAL} holds no settings")
    return Rules(people=None, merge_committers=frozenset(), names=_names(doc),
                 tool_files=frozenset(_texts(doc, "tool_files")), source=GENERAL, public=True)


def private_tickets(rules: Rules, text: str) -> list[str]:
    """The private tickets a text names, where the repository is public."""
    return sorted({match.group(0) for match in PRIVATE_TICKET.finditer(text)}) if rules.public else []


def load_rules(file: Path | None = None) -> Rules:
    file = path(SETTINGS) if file is None else file
    try:
        return build_rules(yaml.safe_load(file.read_text()))
    except (OSError, yaml.YAMLError) as error:
        raise IdentityError(f"{SETTINGS} can't be read: {error}") from error


def load_general_rules(root: Path = ROOT) -> Rules:
    try:
        return build_general_rules(yaml.safe_load((root / GENERAL).read_text()))
    except (OSError, yaml.YAMLError) as error:
        raise IdentityError(f"{GENERAL} can't be read: {error}") from error


def rules_for(root: Path = ROOT) -> Rules:
    """The installation's list where the checkout has a configuration of its own, else the general rules."""
    return load_rules() if own_configuration(root) else load_general_rules(root)


def identity_of(person: str, file: Path | None = None, today: date | None = None) -> str | None:
    """The name under which `person`, "Name <address>", works: an agent's name, "operator", or None.

    A retired agent address counts until its last day."""
    file = path(SETTINGS) if file is None else file
    try:
        doc = yaml.safe_load(file.read_text())
    except (OSError, yaml.YAMLError) as error:
        raise IdentityError(f"{SETTINGS} can't be read: {error}") from error
    identities = doc.get("identities") if isinstance(doc, dict) else None
    if not isinstance(identities, dict):
        raise IdentityError(f"{SETTINGS}: identities is missing")
    if person in _people(identities, "operator"):
        return "operator"
    retired = _retired(identities)
    if person in _people(identities, "agents") or (today or date.today()) <= retired.get(person, date.min):
        return person.split(" <")[0]
    return None


def git(root: Path, *arguments: str) -> str:
    # In CI the checkout belongs to another user than the container's.
    result = subprocess.run(["git", "-c", f"safe.directory={root}", "-C", str(root), *arguments],
                            capture_output=True, check=False)
    if result.returncode:
        raise IdentityError(f"git {arguments[0]} failed: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout.decode(errors="replace")


def read_commits(root: Path, head: str, bases: list[str]) -> list[Commit]:
    """The commits of `head` that no base has."""
    # Checked one by one first, so that a text that starts with "-" can't become an option.
    revisions = [git(root, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{name}^{{commit}}").strip()
                 for name in (head, *bases)]
    text = git(root, "log", "-z", "--format=%H%x00%an <%ae>%x00%cn <%ce>%x00%B", revisions[0],
               "--not", *revisions[1:])
    fields = text.split("\0")[:-1]
    if len(fields) % 4:
        raise IdentityError("git log gave an answer that can't be read")
    return [Commit(*fields[i:i + 4]) for i in range(0, len(fields), 4)]


def problems(branch: str, commits: list[Commit], rules: Rules, today: date | None = None) -> list[str]:
    today = today or date.today()
    result = []
    if names := rules.found(branch):
        result.append(f"branch {branch!r} names {', '.join(names)}")
    if tickets := private_tickets(rules, branch):
        result.append(f"branch {branch!r} names a private ticket: {', '.join(tickets)}")
    for commit in commits:
        short = commit.sha[:8]
        if names := rules.found_in_message(commit.message):
            result.append(f"commit {short}: the message names {', '.join(names)}")
        if tickets := private_tickets(rules, commit.message):
            result.append(f"commit {short}: the message names a private ticket: {', '.join(tickets)}"
                          " (say the work in role words; the private ticket links to the pull request)")
        if rules.people is None:
            continue  # the general rules: anyone may author a commit
        if not rules.listed(commit.author, today):
            result.append(f"commit {short}: author {commit.author!r} is not a listed identity{_retired_note(rules, commit.author)}")
        if not (rules.listed(commit.committer, today) or commit.committer in rules.merge_committers):
            result.append(f"commit {short}: committer {commit.committer!r} is not a listed identity{_retired_note(rules, commit.committer)}")
    return result


def _retired_note(rules: Rules, person: str) -> str:
    until = rules.retired.get(person)
    return f" (retired; it counted until {until}: commit again under the current address)" if until else ""


def which(rules: Rules) -> str:
    if rules.people is None:
        return f"general rules, {rules.source}: names, and no private tickets"
    return f"this installation's list, {rules.source}: names and people"


def main(argv: list[str] | None = None, root: Path = ROOT, rules: Rules | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--branch", help="the branch's name (default: the current branch)")
    parser.add_argument("--head", default="HEAD", help="its last commit")
    parser.add_argument("--base", action="append", help=f"commits to leave out; may be repeated (default: {MAIN})")
    args = parser.parse_args(argv)
    try:
        rules = rules_for(root) if rules is None else rules
        branch = git(root, "branch", "--show-current").strip() if args.branch is None else args.branch
        commits = read_commits(root, args.head, args.base or [MAIN])
    except IdentityError as error:
        print(f"Identity check: {error}", file=sys.stderr)
        return 2
    found = problems(branch, commits, rules)
    if found:
        print(f"Identity check failed ({which(rules)}; docs/specifications/ai-pdlc-specification.md#identity):", file=sys.stderr)
        for line in found:
            print(f" - {line}", file=sys.stderr)
        return 1
    print(f"Identity check passed ({which(rules)}): branch {branch or '(none)'}, {len(commits)} commits.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
