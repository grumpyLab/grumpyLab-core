"""The configuration the tests are given, and their fixtures for it (grumpyLab-core#10).

`make check` exports GRUMPYLAB_CONFIG_DIR: this checkout's own configuration, or
the core's test data (tests/config) in a core alone. Run directly, the tests ask
scripts/checkout_paths.py the same question, so the answer is decided in one place.

- `CONFIG` and `path()`: the configuration given, and a path in it or in the core.
- `real_configuration`: for a test that checks an installation's own configuration
  on purpose. It skips only in a core alone, never because a file is missing.
- `live_copy()`: for a test of a target that reaches a live system, run with fakes.
  Such targets refuse the test data (`example: true`); the test opts in to a
  temporary copy marked `example: false`, which disappears with the test. It also
  removes credentials from the environment and puts failing stubs first in PATH,
  so a missing fake fails instead of reaching a host.
"""

from __future__ import annotations

import atexit
import functools
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import checkout_paths  # noqa: E402

TEST_DATA = ROOT / "tests/config"
OWN = checkout_paths.own_configuration(ROOT)


def _given() -> Path:
    value = os.environ.get(checkout_paths.CONFIG_VARIABLE)
    return Path(value) if value else checkout_paths.check_config_dir(ROOT)


CONFIG = _given()

# The configuration given is an installation's own (example: false), not test data or an example.
REAL = not checkout_paths.example(CONFIG)

# Where the real programs are, before any test puts a folder of its own first in PATH.
REAL_PATH = os.environ.get("PATH")


def real_configuration(test):
    """For a test that checks an installation's own configuration on purpose.

    It runs where the configuration given is real: here in make check, and in
    make config-check for any installation. It skips only where the configuration
    given is test data or an example, never because a file is missing. The mark
    lets `python3 tests/configuration.py real-checks` find exactly these tests.
    """
    marked = unittest.skipUnless(REAL, "checks an installation's own configuration; this one is test data or an"
                                       " example (make config-check runs it on a real one)")(test)
    marked.real_configuration = True
    return marked

own_checkout = unittest.skipUnless(
    OWN, "about a checkout with a configuration of its own, where unset means this checkout; a core alone has none")


def path(relative: str | os.PathLike) -> Path:
    """A path of the core, or of the configuration the tests are given."""
    return checkout_paths.tree(ROOT, CONFIG) / relative


# Programs that can reach a host or a service. In a live-target test each one is a
# stub that fails, unless the test gives a fake for it: a missing fake fails the test
# instead of running the real program.
GUARDED = ("ssh", "scp", "sftp", "rsync", "curl", "wget", "terraform", "ansible", "ansible-playbook",
           "ansible-inventory", "bws", "gh", "octodns-sync", "octodns-validate", "podman", "pvesh", "ldapsearch",
           "ldapmodify", "nc")


def ssh_print_only() -> str:
    """A fake ssh that runs only `ssh -G`, which prints the resolved settings and connects nowhere."""
    real = shutil.which("ssh", path=REAL_PATH) or "/usr/bin/ssh"
    return (f'#!/bin/sh\nif [ "$1" = "-G" ]; then exec {real} "$@"; fi\n'
            "echo 'tests/configuration.py: this test may only print ssh settings (ssh -G)' >&2\nexit 127\n")


def passthrough(name: str) -> str:
    """The real program, for a test that needs it and reaches nothing: ssh and the others stay guarded."""
    real = shutil.which(name, path=REAL_PATH) or name
    return f'#!/bin/sh\nexec {real} "$@"\n'


def git_without_changes() -> str:
    """The real git, but the one question whether this core has changes gets "no": while somebody works on it, it has."""
    real = shutil.which("git", path=REAL_PATH) or "git"
    return (f'#!/bin/sh\ncase "$*" in *"core.fsmonitor=false"*" status --porcelain "*) exit 0 ;; esac\n'
            f'exec {real} "$@"\n')


@functools.cache
def _git_folder() -> str:
    folder = tempfile.mkdtemp(prefix="grumpylab-tests-git-")
    atexit.register(shutil.rmtree, folder, ignore_errors=True)
    stub = Path(folder) / "git"
    stub.write_text(git_without_changes())
    stub.chmod(0o755)
    return folder


def tested_core(config: Path) -> dict[str, str]:
    """For a test with a small configuration of its own: it was tested with this core. The result goes into make's environment."""
    if Path(config).resolve() != ROOT.resolve():
        (Path(config) / checkout_paths.CORE_REF).write_text(checkout_paths.core_state(ROOT)[0] + "\n")
    return {"PATH": f"{_git_folder()}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}"}


# Environment variables that may hold a credential or point to real data.
SCRUBBED_PREFIXES = ("GRUMPYLAB_", "BWS_", "AWS_", "CLOUDFLARE_", "GITHUB_", "GH_", "SSH_AUTH_SOCK", "TF_VAR_")
SCRUBBED_WORDS = ("TOKEN", "SECRET", "PASSWORD", "KEY", "CREDENTIAL")


def scrubbed(environ) -> dict[str, str]:
    """The environment without credentials and without any GRUMPYLAB_* setting."""
    return {name: value for name, value in environ.items()
            if not name.startswith(SCRUBBED_PREFIXES) and not any(word in name.upper() for word in SCRUBBED_WORDS)}


def live_copy(owner=None, fakes: dict[str, str] | None = None) -> Path:
    """The configuration for a test of a live target, which runs with fakes only.

    In a core alone it is a temporary copy of the test data marked `example: false`,
    so that the target's refusal of an example doesn't stop the test; with a
    configuration of its own, that one. For the rest of the test the environment
    holds no credential and no GRUMPYLAB_* variable except GRUMPYLAB_CONFIG_DIR, a
    harmless env file, an unusable fetched set and the word that this is the toolbox; and PATH starts with a folder
    where every program in GUARDED fails, unless `fakes` gives a script for it.

    `owner` is the test, whose end undoes it all. Without one, a module's
    setUpModule calls it, and the end of the module undoes it.
    """
    enter = owner.enterContext if owner else unittest.enterModuleContext
    folder = Path(enter(tempfile.TemporaryDirectory()))
    if OWN:
        config = CONFIG
    else:
        config = folder / "config"
        shutil.copytree(TEST_DATA, config, ignore=shutil.ignore_patterns(".terraform"))
        (config / checkout_paths.MARKER).write_text("# A temporary copy of tests/config for one test.\nexample: false\n")
        # Tested with the core as it is here. That a core with changes is refused has its own test (test_core_commit.py).
        (config / checkout_paths.CORE_REF).write_text(checkout_paths.core_state(ROOT)[0] + "\n")
    guard = folder / "bin"
    guard.mkdir()
    for name in GUARDED:
        stub = guard / name
        stub.write_text(f"#!/bin/sh\necho 'tests/configuration.py: no fake for {name} in this test' >&2\nexit 127\n")
        stub.chmod(0o755)
    for name, script in {"git": git_without_changes(), **(fakes or {})}.items():
        fake = guard / name
        fake.write_text(script)
        fake.chmod(0o755)
    environ = scrubbed(os.environ)
    environ.update({
        checkout_paths.CONFIG_VARIABLE: str(config),
        "GRUMPYLAB_ENV_FILE": os.devnull,
        "GRUMPYLAB_AGENT_SECRETS": "/dev/null/grumpylab-agent-secrets",
        "GRUMPYLAB_TOOLBOX": "1",  # outside the toolbox make refuses a live target
        "ANSIBLE_VARS_ENABLED": "grumpylab_settings",  # the plays get this configuration's settings (tests/run.py)
        "PATH": f"{guard}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
    })
    enter(mock.patch.dict(os.environ, environ, clear=True))
    return config


def child_env(**extra: str) -> dict[str, str]:
    """For a child process of a live-target test: the guarded PATH and the configuration, nothing else.

    It counts as the toolbox, also where the tests run on the host: make refuses a live target there."""
    return {"PATH": os.environ["PATH"], "GRUMPYLAB_TOOLBOX": "1", checkout_paths.CONFIG_VARIABLE: os.environ[checkout_paths.CONFIG_VARIABLE],
            **extra}


def real_checks(start: Path = ROOT / "tests") -> int:
    """make config-check: run every test marked real_configuration on the configuration given.

    It fails when a test module doesn't load, when one of the checks skips or fails, or
    when none is found, so that the checks of an installation's own values can't fall
    silent once make check no longer sees them.
    """
    if not REAL:
        print(f"real-configuration checks: skipped, {CONFIG} is an example (example: true)")
        return 0
    suite, found = unittest.TestSuite(), []

    def walk(tests):
        for test in tests:
            if isinstance(test, unittest.TestSuite):
                walk(test)
            elif getattr(getattr(test, test._testMethodName, None), "real_configuration", False):
                suite.addTest(test)
                found.append(test.id())

    loader = unittest.TestLoader()
    walk(loader.discover(str(start), top_level_dir=str(start)))
    # A module that doesn't load becomes a _FailedTest without the mark: its checks would be missing unseen.
    if loader.errors:
        for error in loader.errors:
            print(error, file=sys.stderr)
        print(f"real-configuration checks: {len(loader.errors)} test module(s) did not load", file=sys.stderr)
        return 1
    if not found:
        print("real-configuration checks: none found", file=sys.stderr)
        return 1
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    if result.skipped:
        print(f"real-configuration checks: {len(result.skipped)} skipped; every one must run here", file=sys.stderr)
        return 1
    if not result.wasSuccessful():
        print(f"real-configuration checks: {len(result.failures) + len(result.errors)} of {len(found)} failed on {CONFIG}", file=sys.stderr)
        return 1
    print(f"real-configuration checks: {len(found)} passed on {CONFIG}")
    return 0


if __name__ == "__main__":
    if sys.argv[1:] != ["real-checks"]:
        raise SystemExit("usage: tests/configuration.py real-checks")
    raise SystemExit(real_checks())
