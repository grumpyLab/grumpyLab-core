#!/usr/bin/env python3
"""Run the unit tests in tests/, one module per worker process.

The same tests as `python3 -m unittest discover -s tests`, in parallel: most of
them wait on subprocesses (make, ansible-playbook, shell scripts). Each module
runs in its own process, so modules share no state. The output of a module is
printed only when it fails; the totals match unittest's.

The tests never get the operator's Secrets Manager settings, which Make and the
toolbox pass on, nor an agent host's fetched set: a test that misses a key must
fail, not fetch the real one.

Usage: scripts/run-tests.py [-j JOBS] [PATTERN]
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
import io
import os
from pathlib import Path
import sys
import time
from typing import MutableMapping
import unittest

TESTS = Path(__file__).resolve().parents[1] / "tests"


def drop_operator_settings(environ: MutableMapping[str, str]) -> None:
    """Remove the Secrets Manager settings, and keep a test's own `make` from reading them in .env."""
    for name in [name for name in environ if name.startswith("BWS_")]:
        del environ[name]
    environ["GRUMPYLAB_ENV_FILE"] = os.devnull
    # Nor an agent host's fetched set (scripts/agent_secrets.py): a folder that can't exist.
    environ["GRUMPYLAB_AGENT_SECRETS"] = os.path.join(os.devnull, "grumpylab-agent-secrets")


def run_module(path: str) -> tuple[str, int, int, int, int, float, str]:
    start = time.perf_counter()
    stream = io.StringIO()
    suite = unittest.defaultTestLoader.discover(str(TESTS), pattern=Path(path).name)
    result = unittest.TextTestRunner(stream=stream, verbosity=1).run(suite)
    return (
        Path(path).stem,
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
    parser.add_argument("-j", "--jobs", type=int, default=cpus)
    parser.add_argument("pattern", nargs="?", default="test*.py")
    args = parser.parse_args()

    # Largest files first: they hold the slowest modules, which then start early.
    modules = sorted(TESTS.glob(args.pattern), key=lambda p: (-p.stat().st_size, p.name))
    if not modules:
        print(f"no test modules match {args.pattern}", file=sys.stderr)
        return 1

    drop_operator_settings(os.environ)
    start = time.perf_counter()
    sys.path.insert(0, str(TESTS))
    # Unlike multiprocessing.Pool, this fails when a worker dies, and does not wait forever.
    try:
        with ProcessPoolExecutor(max(1, args.jobs)) as pool:
            results = list(pool.map(run_module, [str(p) for p in modules]))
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

    print(f"Ran {ran} tests in {elapsed:.3f}s ({len(modules)} modules, {args.jobs} jobs)")
    if failed:
        print(f"FAILED (failures={failures}, errors={errors}): {', '.join(failed)}")
        return 1
    if ran == 0:
        print("FAILED: no tests ran")
        return 1
    print(f"OK (skipped={skipped})" if skipped else "OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
