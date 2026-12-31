#!/usr/bin/env python3
"""The level of each bootstrap step, tactical or mature (docs/specifications/bootstrap-order-specification.md#levels).

  python3 scripts/bootstrap_levels.py    the configuration's own record (part of make config-check)

read() takes the levels and the shortcut table out of a document. problems() says where
the core's levels and shortcuts don't fit together (make check, tests/test_bootstrap_levels.py),
record_problems() does the same for an installation's record, which is optional, and
ticket_problems() compares the levels with the linked tickets' state (make github-check).
Nothing here connects to anything.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
import sys
from typing import Callable

from checkout_paths import CORE, config_dir

DOCUMENT = CORE / "docs/specifications/bootstrap-order-specification.md"
RECORD = "docs/decisions/accepted-risks.md"
REPOSITORY = "grumpyLab/grumpyLab-core"
LEVELS = ("Mature", "Tactical")
SHORTCUTS = ["Step", "Shortcut and risk", "Ticket"]
TICKET = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/issues/(\d+)")


@dataclass
class Steps:
    levels: dict[int, str] = field(default_factory=dict)
    linked: dict[int, list[str]] = field(default_factory=dict)  # the tickets in a step's own row, as owner/repo#n
    risks: dict[int, str] = field(default_factory=dict)  # of the shortcuts
    tickets: dict[int, list[str]] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)  # what can't be read


def tickets_in(text: str) -> list[str]:
    return [f"{repository}#{number}" for repository, number in TICKET.findall(text)]


def read(text: str) -> Steps:
    steps, head = Steps(), None
    for line in text.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")] if line.startswith("|") else None
        if cells is None:
            head = None
        elif cells[0] == "Step":
            head = cells
            if "Level" not in head and head != SHORTCUTS:
                steps.problems.append(f"a table of steps has no Level column: {', '.join(head)}")
                head = None
        elif head and cells[0].isdigit():
            number = int(cells[0])
            if len(cells) != len(head):
                steps.problems.append(f"step {number}: {len(cells)} cells under {len(head)} headings")
                continue
            row = dict(zip(head, cells))
            if number in (steps.levels if "Level" in row else steps.risks):
                steps.problems.append(f"step {number} is in the {'steps' if 'Level' in row else 'shortcuts'} twice")
            if "Level" in row:
                steps.levels[number], steps.linked[number] = row["Level"], tickets_in(line)
            else:
                steps.risks[number], steps.tickets[number] = row["Shortcut and risk"], tickets_in(row["Ticket"])
    return steps


def problems(steps: Steps) -> list[str]:
    """Where the core's levels, risks and tickets don't fit together."""
    found = list(steps.problems)
    if not steps.levels or sorted(steps.levels) != list(range(1, max(steps.levels) + 1)):
        found.append(f"the steps are not numbered from 1 without a gap: {sorted(steps.levels)}")
    for number, level in sorted(steps.levels.items()):
        if level not in LEVELS:
            found.append(f"step {number}: the level is {level or 'empty'}, not {' or '.join(LEVELS)}")
        elif level == "Tactical" and not steps.risks.get(number):
            found.append(f"step {number} is tactical and has no shortcut and risk")
        elif level == "Tactical" and not steps.tickets[number]:
            found.append(f"step {number} is tactical and links no ticket")
        elif level == "Mature" and number in steps.risks:
            found.append(f"step {number} is mature, but is among the shortcuts")
    # The core is public: its shortcuts never point at another repository's tickets.
    found += [f"step {number} links {ticket}, which is no ticket of {REPOSITORY}"
              for number, tickets in sorted(steps.tickets.items()) for ticket in tickets if not ticket.startswith(REPOSITORY + "#")]
    return found + unknown(steps, steps.levels)


def record_problems(record: Steps, core: Steps) -> list[str]:
    """The same for an installation's record: only shortcuts, each at a step of the core, with a risk and a ticket."""
    found = list(record.problems)
    if not record.risks and not found:
        found.append(f"no table with the headings {', '.join(SHORTCUTS)}")
    for number, risk in sorted(record.risks.items()):
        if not risk:
            found.append(f"step {number} has no shortcut and risk")
        if not record.tickets[number]:
            found.append(f"step {number} links no ticket")
    return found + unknown(record, core.levels)


def unknown(steps: Steps, levels: dict[int, str]) -> list[str]:
    return [f"step {number} has a shortcut, but there is no such step" for number in sorted(steps.risks.keys() - levels.keys())]


def ticket_problems(steps: Steps, state: Callable[[str], str | None]) -> list[str]:
    """A shortcut whose ticket isn't open, and a mature step that links one that is.

    `state` gives a ticket's state, or None if it can't be read.
    """
    mature = {number: tickets for number, tickets in steps.linked.items() if steps.levels.get(number) == "Mature"}
    states = {ticket: state(ticket) for ticket in
              sorted({t for tickets in (*steps.tickets.values(), *mature.values()) for t in tickets})}
    found = [f"bootstrap step {number}: its ticket {ticket} is {states[ticket] or 'not readable'}, not open"
             for number, tickets in sorted(steps.tickets.items()) for ticket in tickets if states[ticket] != "open"]
    return found + [f"bootstrap step {number} is mature, but links the open ticket {ticket}"
                    for number, tickets in sorted(mature.items()) for ticket in tickets if states[ticket] == "open"]


def main(folder: Path | None = None) -> int:
    record = (folder or config_dir()) / RECORD
    if not record.is_file():
        print(f"bootstrap-levels: no {RECORD}, so no shortcuts of the installation's own")
        return 0
    found = record_problems(read(record.read_text()), read(DOCUMENT.read_text()))
    for line in found:
        print(f"bootstrap-levels: {RECORD}: {line}", file=sys.stderr)
    if not found:
        print(f"bootstrap-levels: {RECORD} is complete")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
