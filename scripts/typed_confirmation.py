"""A question only a person at a terminal answers: what was typed before it does not count.

A terminal keeps lines typed ahead, so without this a line typed (or pasted) while
the previous output scrolled by would answer a question not yet asked. Not used by
scripts/private-tf, which is a guardrail and keeps its own prompt.
"""

from __future__ import annotations

import sys
import termios
from typing import TextIO


def ask(question: str, stdin: TextIO | None = None, stdout: TextIO | None = None) -> str | None:
    """The line typed after the question; None when either side is not a terminal.

    Waiting input is dropped before the question is shown, not after: then every
    line typed once the question is visible counts, and none typed before it.
    """
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    if not (stdin.isatty() and stdout.isatty()):
        return None
    try:
        termios.tcflush(stdin.fileno(), termios.TCIFLUSH)
    except (OSError, ValueError, termios.error):
        return None
    stdout.write(question)
    stdout.flush()
    return stdin.readline()
