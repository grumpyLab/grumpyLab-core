#!/usr/bin/env python3
"""Run a command, and end everything it has started when it ends or is stopped (docs/specifications/technical-specification.md#stopping-a-check).

  whole_tree.py LEASE COMMAND [ARGUMENTS...]      LEASE is a file by which the caller shows that it is there, or "-"

scripts/toolbox starts checks this way. Without it, `podman exec` ends outside only, and `make check` with all its tests
goes on in the container. Three things end the command here: a signal, its own end, and that the caller is gone, however
it went. The caller shows that it is there by a lock on LEASE, or, where the container doesn't see the host's locks
(macOS) or the host has no flock, by a number in it that goes on changing.

tests/run.py uses `Tree` for its own workers, for a run that no toolbox started.

Only for commands that change nothing outside the checkout. A change on a live system must not be cut off in the middle
because a terminal is lost: scripts/toolbox lists what comes here.

Linux only in full: programs whose parent has ended are found again because this process adopts them (PR_SET_CHILD_SUBREAPER).
Elsewhere nothing below is found, and only the command itself is ended. Standard library only.
"""

from __future__ import annotations

import ctypes
import fcntl
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

PATIENCE = 5  # seconds between asking a program to end and ending it
# The same when the command has ended by itself. What is left then is mostly multiprocessing's resource tracker, which
# ignores the request: waiting for it would make every check longer.
SHORT_PATIENCE = 0.2
STILL = 30  # looks, one a second, at a number that doesn't change, until its writer counts as gone
GONE = "gone"  # what a caller that is stopped, and can still say so, writes instead of the number
STOPS = (signal.SIGTERM, signal.SIGHUP)
MARK = "GRUMPYLAB_CHECK_RUN"  # in the environment of everything a check starts: the number and start time of its first process


def _stat(pid: int) -> list[str] | None:
    """The fields of /proc/PID/stat after the name: the state first, the parent second, the start time as the 20th."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()
    except OSError:
        return None


def started(pid: int) -> str | None:
    """With this a number is one process: numbers are used again."""
    fields = _stat(pid)
    return fields[19] if fields and fields[0] != "Z" else None


def _processes() -> list[int]:
    return [int(name) for name in os.listdir("/proc") if name.isdigit()] if os.path.isdir("/proc") else []


def below(root: int) -> dict[int, str]:
    """{number: start time} of everything that runs below a process."""
    children: dict[int, list[int]] = {}
    for pid in _processes():
        if fields := _stat(pid):
            children.setdefault(int(fields[1]), []).append(pid)
    found, queue = {}, [root]
    while queue:
        for pid in children.get(queue.pop(), []):
            queue.append(pid)
            if (start := started(pid)) is not None:
                found[pid] = start
    return found


def name(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()[:100]
    except OSError:
        return ""


def leftovers() -> list[tuple[int, str]]:
    """What a check has started whose first process is gone: (number, command)."""
    found = []
    for pid in _processes():
        try:
            environ = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
        except OSError:
            continue  # another account's, or it has just ended
        for one in environ:
            if one.startswith(MARK.encode() + b"="):
                first, _, start = one.decode(errors="replace").partition("=")[2].partition(":")
                if first.isdigit() and started(int(first)) != start and started(pid):
                    found.append((pid, name(pid)))
    return found


class Tree:
    """This process and everything below it."""

    def __init__(self) -> None:
        if sys.platform == "linux":
            ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0)  # PR_SET_CHILD_SUBREAPER: orphans below come here
        os.environ.setdefault(MARK, f"{os.getpid()}:{started(os.getpid())}")

    def end(self, patience: float = PATIENCE) -> list[str]:
        """End all that is below this process; says what it was."""
        said: dict[int, str] = {}
        limit = time.monotonic() + patience
        while there := below(os.getpid()):
            late = time.monotonic() > limit
            for pid, start in there.items():
                if (pid not in said or late) and started(pid) == start:
                    said.setdefault(pid, name(pid))
                    try:
                        os.kill(pid, signal.SIGKILL if late else signal.SIGTERM)
                    except ProcessLookupError:
                        pass
            if late and time.monotonic() > limit + PATIENCE:
                break  # a process that even this doesn't end hangs in the kernel
            self.reap()
            time.sleep(0.05)
        self.reap()
        return [words for words in said.values() if words]

    @staticmethod
    def reap() -> None:
        """Take leave of the programs below that have ended."""
        try:
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass
        except ChildProcessError:
            pass


def held(lease) -> bool:
    """Whether somebody else holds the lock on this open file."""
    try:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    fcntl.flock(lease, fcntl.LOCK_UN)
    return False


class Lock:
    """The caller holds a lock on the file."""

    def __init__(self, path: str) -> None:
        self.file = open(path)

    def gone(self) -> bool:
        return not held(self.file)


class Number:
    """The caller writes a new number into the file every 2 seconds.

    It is gone after STILL looks at the same number. Looks are counted, not the time, neither the clock's nor the file's:
    when the machine sleeps, nobody looks and nobody writes, and on waking the writer has all the looks that are left.
    Until the number has changed once, it says nothing: the container may not see the change at all.
    """

    def __init__(self, path: str) -> None:
        self.path = Path(path)
        self.last, self.same, self.seen = self.read(), 0, False

    def read(self) -> str:
        try:
            return self.path.read_text().strip()
        except (OSError, UnicodeDecodeError):
            return ""

    def gone(self) -> bool:
        now = self.read()
        if now == GONE:
            return True
        if now and now != self.last:  # empty: just being written
            self.last, self.same, self.seen = now, 0, True
        else:
            self.same += 1
        return self.seen and self.same >= STILL


def caller(path: str) -> Lock | Number | None:
    """How the caller shows that it is there; None when it doesn't."""
    if path == "-" or not os.path.exists(path):
        return None
    lock = Lock(path)
    if not lock.gone():
        return lock
    lock.file.close()
    number = Number(path)
    # A lock that nobody holds at the beginning, on a file without a number, says nothing.
    return number if number.last.isdigit() or number.last == GONE else None


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    path, command = argv[0], argv[1:]
    tree, stops = Tree(), []
    # Ctrl-C at a terminal reaches the command as well, which may then end by itself.
    for number in (*STOPS, signal.SIGINT):
        signal.signal(number, lambda got, _: stops.append(got))
    lease = caller(path)
    process = subprocess.Popen(command)
    code = None
    while code is None and not stops:
        try:
            code = process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            if lease and lease.gone():
                stops.append(signal.SIGHUP)
    if code is None and stops[0] == signal.SIGINT:
        try:
            code = process.wait(timeout=PATIENCE)
        except subprocess.TimeoutExpired:
            pass
    if code is None:
        process.terminate()
    ended = tree.end(PATIENCE if stops else SHORT_PATIENCE)
    if path != "-":
        Path(path).unlink(missing_ok=True)
    if stops:
        print(f"whole_tree: stopped; {len(ended)} programs were still running and were ended", file=sys.stderr)
        return 128 + stops[0]
    for words in ended:
        print(f"whole_tree: still running after the command had ended, and ended now: {words}", file=sys.stderr)
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
