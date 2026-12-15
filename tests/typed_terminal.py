"""A real pseudo-terminal for tests of typed confirmations (scripts/typed_confirmation.py)."""

from __future__ import annotations

import contextlib
import os
import pty
import select
import sys
import threading
import time
from unittest import mock


class Terminal:
    """The person's side of a pty whose other side is the script's stdin and stdout."""

    def __init__(self, master: int):
        self.master = master
        self.shown = ""

    def type(self, text: str) -> None:
        os.write(self.master, text.encode())

    def type_early(self, line: str) -> None:
        """Type a line before anything asks, and wait until the terminal holds it."""
        self.type(line)
        self.wait_for(line.rstrip("\n"))

    def wait_for(self, text: str, timeout: float = 10.0) -> bool:
        """Read what the terminal shows until text appears; False when the time is up."""
        deadline = time.monotonic() + timeout
        while text not in self.shown:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.master], [], [], remaining)[0]:
                return False
            self.shown += os.read(self.master, 4096).decode(errors="replace")
        return True


@contextlib.contextmanager
def terminal():
    """sys.stdin and sys.stdout on a fresh pty, for code run in a thread with run_in_thread."""
    master, slave = pty.openpty()
    stdin = open(slave, "r", encoding="utf-8", closefd=False)
    stdout = open(slave, "w", encoding="utf-8", closefd=False)
    try:
        with mock.patch.object(sys, "stdin", stdin), mock.patch.object(sys, "stdout", stdout):
            yield Terminal(master)
    finally:
        stdin.close()
        stdout.close()
        os.close(master)
        os.close(slave)


def run_in_thread(function, *args, **kwargs):
    """Start function; the result is {"value": ...} or {"error": ...} once it has returned."""
    result: dict = {}

    def target():
        try:
            result["value"] = function(*args, **kwargs)
        except BaseException as exc:  # noqa: BLE001 - handed back to the test
            result["error"] = exc

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread, result
