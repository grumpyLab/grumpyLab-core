#!/usr/bin/env python3
"""Run the unit tests in tests/, each module in a process of its own.

The same tests as `python3 -m unittest discover -s tests`, in parallel: most of
them wait on subprocesses (make, ansible-playbook, shell scripts). Each module
gets a fresh process, which ends with it, so modules share no state. The output of a module is
printed only when it fails; the totals match unittest's.

The tests never get the operator's Secrets Manager settings, which Make and the
toolbox pass on, nor an agent host's fetched set: a test that misses a key must
fail, not fetch the real one.

Usage: tests/run.py [-j JOBS] [--slowest N] [--changed] [--skip-slow] [--part N/COUNT] [PATTERN]

--changed runs only the modules related to what changed since the branch left
origin/main (committed or not): a module that changed itself, or whose text names
a changed file by its path or file name. --skip-slow leaves out the modules
marked SLOW_MARK, and says which. `make check-fast` uses both; `make check` neither.
--part runs one of COUNT parts of about the same length, for as many machines side by side. Together they run each test once.
"""
from __future__ import annotations

import argparse
import subprocess
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
import io
import multiprocessing
import os
from pathlib import Path
import re
import signal
import sys
import time
from typing import MutableMapping
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import whole_tree  # noqa: E402
sys.path.pop(0)  # a test module finds its own way to scripts/

TESTS = ROOT / "tests"
# A module that takes more than a minute on an agent host with four CPUs says so with this line and its seconds, so that
# `make check-fast` can leave it out and `make check`, which always runs it, starts the longest ones first.
SLOW_MARK = "# check-fast: slow"
MARKED_SECONDS = re.compile(re.escape(SLOW_MARK) + r" \((\d+) s\)")
# With --part a module that takes longer than this is divided, so that no part waits for one module. Into one piece for each part at the
# most: what its tests share is made anew in each piece.
PIECE_SECONDS, UNMARKED_SECONDS = 40, 5


def lines_below_the_ceiling() -> int:
    """How far tests/*.py is below the number in tests/ceiling.txt; test_ceiling.py fails when it is above."""
    return int((TESTS / "ceiling.txt").read_text().split("\n", 1)[0]) - sum(len(path.read_bytes().splitlines()) for path in TESTS.glob("*.py"))


class GitError(Exception):
    """git could not answer; the message says what it said."""


def git(*args: str) -> str:
    # safe.directory: in CI's toolbox, root reads a checkout that another user owns.
    run = subprocess.run(["git", "-c", f"safe.directory={ROOT}", "-C", str(ROOT), *args],
                         capture_output=True, text=True, check=False)
    if run.returncode:
        raise GitError(f"git {' '.join(args)} failed ({run.returncode}): {run.stderr.strip() or 'no message'}")
    return run.stdout


def changed_files(base: str = "origin/main") -> list[str]:
    """The files changed since the branch left base, committed, staged or not, and new ones."""
    fork = git("merge-base", base, "HEAD").strip()
    names = set(git("diff", "--name-only", fork).split())
    names |= set(git("ls-files", "--others", "--exclude-standard").split())
    return sorted(names)


def names_for(changed: list[str], tracked: list[str] | None = None) -> set[str]:
    """What a test module would name a changed file by: its path, its file name when
    no other file has it, a script's module name, and a role's name. `tracked` is the
    repository's file list, from git unless given."""
    counts: dict[str, int] = {}
    for name in (git("ls-files").split() if tracked is None else tracked):
        counts[Path(name).name] = counts.get(Path(name).name, 0) + 1
    names = set()
    for path in changed:
        parts = Path(path).parts
        names.add(path)
        if counts.get(Path(path).name, 0) <= 1:
            names.add(Path(path).name)
        if parts[0] == "scripts" and path.endswith(".py"):
            names.add(Path(path).stem)
        if "roles" in parts[:-1]:
            names.add(parts[parts.index("roles") + 1])
    return names


def longest_first(module: Path) -> tuple[int, int, str]:
    """By the seconds in its mark, then the largest file: a long module that starts last would run alone in the end."""
    marked = MARKED_SECONDS.match(module.read_text(errors="replace"))
    return (-int(marked[1]) if marked else 0, -module.stat().st_size, module.name)


def seconds(module: Path) -> int:
    marked = MARKED_SECONDS.match(module.read_text(errors="replace"))
    return int(marked[1]) if marked else UNMARKED_SECONDS


def parts(modules: list[Path], count: int) -> list[list[tuple[str, int, int]]]:
    """Every module in pieces (module, number, of how many), the longest first, each to the part that has the least so far."""
    pieces = [(seconds(module) / of, (str(module), number, of)) for module in modules
              for of in [min(count, -(-seconds(module) // PIECE_SECONDS))] for number in range(of)]
    found, load = [[] for _ in range(count)], [0.0] * count
    for length, piece in sorted(pieces, key=lambda one: (-one[0], one[1])):
        least = load.index(min(load))
        found[least].append(piece)
        load[least] += length
    return found


def each_test(suite) -> list:
    return [test for one in suite for test in each_test(one)] if isinstance(suite, unittest.TestSuite) else [suite]


def related(module: Path, changed: list[str], names: set[str]) -> bool:
    """Whether a test module changed itself or names one of the changed files."""
    if f"tests/{module.name}" in changed:
        return True
    text = module.read_text(errors="replace")
    return any(name in text for name in names)


def drop_operator_settings(environ: MutableMapping[str, str]) -> None:
    """Remove the Secrets Manager settings, and keep a test's own `make` from reading them in .env."""
    for name in [name for name in environ if name.startswith("BWS_")]:
        del environ[name]
    environ["GRUMPYLAB_ENV_FILE"] = os.devnull
    # Nor an agent host's fetched set (scripts/agent_secrets.py): a folder that can't exist.
    environ["GRUMPYLAB_AGENT_SECRETS"] = os.path.join(os.devnull, "grumpylab-agent-secrets")


def run_module(piece: tuple[str, int, int]) -> tuple[str, int, int, int, int, float, str]:
    path, number, of = piece
    start = time.perf_counter()
    stream = io.StringIO()
    suite = unittest.defaultTestLoader.discover(str(TESTS), pattern=Path(path).name)
    if of > 1:
        suite = unittest.TestSuite(each_test(suite)[number::of])
    result = unittest.TextTestRunner(stream=stream, verbosity=1).run(suite)
    return (
        Path(path).stem + (f" ({number + 1} of {of})" if of > 1 else ""),
        result.testsRun,
        len(result.failures) + len(result.unexpectedSuccesses),
        len(result.errors),
        len(result.skipped),
        time.perf_counter() - start,
        stream.getvalue(),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    # The CPUs this process may use; macOS has no affinity call.
    cpus = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1
    # With more than four CPUs two more: there the tests wait much of the time (277 s to 224 s with seven). Four slow ones are busy anyway.
    parser.add_argument("-j", "--jobs", type=int, default=cpus + 2 if cpus > 4 else cpus)
    parser.add_argument("--slowest", type=int, default=0, metavar="N",
                        help="then list the N slowest modules with their seconds")
    parser.add_argument("--changed", action="store_true", help="only the modules related to what changed")
    parser.add_argument("--skip-slow", action="store_true", help=f"leave out modules marked {SLOW_MARK!r}")
    parser.add_argument("--part", default="1/1", metavar="N/COUNT", help="only this one of COUNT parts of about the same length")
    parser.add_argument("pattern", nargs="?", default="test*.py")
    args = parser.parse_args()
    wanted = re.fullmatch(r"([1-9]\d*)/([1-9]\d*)", args.part)
    if not wanted or int(wanted[1]) > int(wanted[2]):
        parser.error(f"--part {args.part}: write it as 2/3, the second of three parts")

    modules = sorted(TESTS.glob(args.pattern), key=longest_first)
    if args.changed:
        try:
            changed = changed_files()
            names = names_for(changed)
        except GitError as exc:
            print(f"tests/run.py: --changed needs git to list the changed files, and it couldn't: {exc}. "
                  "Run `make check` instead.", file=sys.stderr)
            return 2
        modules = [module for module in modules if related(module, changed, names)]
        if not modules:
            print(f"No test module is related to the {len(changed)} changed files; `make check` runs them all.")
            return 0
    if args.skip_slow:
        slow = [module.stem for module in modules if SLOW_MARK in module.read_text(errors="replace")]
        modules = [module for module in modules if module.stem not in slow]
        if slow:
            print(f"Left out as slow, run by `make check`: {', '.join(sorted(slow))}")
        if not modules:
            return 0
    if not modules:
        print(f"no test modules match {args.pattern}", file=sys.stderr)
        return 1

    pieces = [(str(module), 0, 1) for module in modules] if args.part == "1/1" else parts(modules, int(wanted[2]))[int(wanted[1]) - 1]
    drop_operator_settings(os.environ)
    # Outside the toolbox make refuses every target that reaches the lab (HOST_TARGETS); the tests run such targets with
    # stand-ins. tests/test_toolbox_only.py takes it out again for the refusal itself.
    os.environ["GRUMPYLAB_TOOLBOX"] = "1"
    # A test that runs a role by itself gives it every value, so it gets no configuration's settings. The loader would also
    # refuse the test data, an example. A test with a configuration of its own turns the loader on again (grumpylab_settings).
    os.environ["ANSIBLE_VARS_ENABLED"] = "host_group_vars"
    start = time.perf_counter()
    sys.path.insert(0, str(TESTS))
    # A new interpreter for each module: a worker that took a second one would hand on what the first one left in memory.
    # Unlike multiprocessing.Pool, this fails when a worker dies, and does not wait forever.
    try:
        with ProcessPoolExecutor(max(1, args.jobs), mp_context=multiprocessing.get_context("spawn"), max_tasks_per_child=1) as pool:
            results = list(pool.map(run_module, pieces))
    except BrokenProcessPool:
        print("FAILED: a test process died before it reported. Run the modules one by one (-j 1 PATTERN) to find it.")
        return 1
    elapsed = time.perf_counter() - start

    ran = failures = errors = skipped = 0
    failed = []
    for name, count, failed_count, error_count, skip_count, _, output in results:
        ran += count
        failures += failed_count
        errors += error_count
        skipped += skip_count
        if failed_count or error_count:
            failed.append(name)
            print(f"===== {name}\n{output}", file=sys.stderr)

    if args.slowest:
        print(f"The {args.slowest} slowest modules:")
        for name, count, _, _, _, seconds, _ in sorted(results, key=lambda r: -r[5])[:args.slowest]:
            print(f"  {seconds:7.1f} s  {name} ({count} tests)")
    print(f"Ran {ran} tests in {elapsed:.3f}s ({len(pieces)} modules, {args.jobs} jobs)" + (f", part {args.part}" if args.part != "1/1" else ""))
    if failed:
        print(f"FAILED (failures={failures}, errors={errors}): {', '.join(failed)}")
        return 1
    if ran == 0:
        print("FAILED: no tests ran")
        return 1
    print(f"OK (skipped={skipped})" if skipped else "OK")
    if (TESTS / "ceiling.txt").exists() and (room := lines_below_the_ceiling()) >= 500:
        print(f"The tests are {room} lines below the number in tests/ceiling.txt: lower it, in a change of its own.")
    return 0


def whole_run() -> int:
    """main(), and in the end nothing of it goes on: neither a worker nor what a test has started."""
    for pid, words in whole_tree.leftovers():
        print(f"tests/run.py: left over from an earlier check, and slows this one: process {pid}: {words}", file=sys.stderr)
    tree = whole_tree.Tree()

    def stopped(number, _frame) -> None:
        tree.end()
        os._exit(128 + number)  # not an exception: leaving the pool would wait for the workers first

    for number in (*whole_tree.STOPS, signal.SIGINT):
        signal.signal(number, stopped)
    try:
        return main()
    finally:
        tree.end(whole_tree.SHORT_PATIENCE)


if __name__ == "__main__":
    raise SystemExit(whole_run())
