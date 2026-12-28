# check-fast: slow (over 20 s in make check; make check-fast leaves it out)
"""The toolbox fits an agent VM, and preflight checks the Podman machine on macOS only."""

from pathlib import Path
import contextlib
import os
import re
import shutil
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
COMPOSE = "services/containers/bootstrap/podman-compose/compose.yaml"

# Like podman 6.2.1 on macOS: `podman info` and `podman compose` fail while the
# machine is stopped. It runs while the file $FAKE_MACHINE_STOPPED is missing or empty.
FAKE_PODMAN = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$FAKE_PODMAN_LOG"
case "$*" in
  "machine inspect"*)
    [[ -n "$FAKE_MACHINE_MEMORY" ]] || exit 125
    if [[ "$*" != *State* ]]; then echo "$FAKE_MACHINE_MEMORY"
    elif [[ -s "$FAKE_MACHINE_STOPPED" ]]; then echo stopped
    else echo running; fi ;;
  "machine start")
    [[ -z "$FAKE_START_FAILS" ]] || exit 125
    : > "$FAKE_MACHINE_STOPPED" ;;
  info) [[ ! -s "$FAKE_MACHINE_STOPPED" ]] || exit 125 ;;
  "inspect --format {{.State.Status}}"*) echo running ;;
  "inspect --format"*) cat "$FAKE_MOUNTED" ;;
  "compose up"*) echo "$GRUMPYLAB_CONFIG_HOST_DIR" > "$FAKE_MOUNTED" ;;
  "compose version") [[ ! -s "$FAKE_MACHINE_STOPPED" && -z "$FAKE_NO_PROVIDER" ]] || exit 125 ;;
esac
"""
NO_PROVIDER = "Podman compose provider is unavailable"


import configuration  # noqa: E402  (the configuration the tests are given)

# Some targets here reach live systems: run them on a live copy, with fakes only.
_LIVE = contextlib.ExitStack()


def setUpModule():
    configuration.live_copy(_LIVE)


def tearDownModule():
    _LIVE.close()


class BootstrapPreflightTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        shutil.copyfile(ROOT / "Makefile.venv", self.root / "Makefile.venv")
        (self.root / "scripts").mkdir()
        shutil.copy(ROOT / "scripts/toolbox-up", self.root / "scripts/toolbox-up")
        (self.root / ".env.example").write_text("")
        (self.root / COMPOSE).parent.mkdir(parents=True)
        (self.root / COMPOSE).write_text("")
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.log = self.root / "podman.log"
        self.log.write_text("")
        self.stopped = self.root / "machine-stopped"

    def run_make(self, target, system, memory="", **env):
        for name, text in (("podman", FAKE_PODMAN), ("uname", f"#!/bin/sh\necho {system}\n")):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        return subprocess.run(
            ["make", "--no-print-directory", "-f", str(ROOT / "Makefile"), target],
            cwd=self.root,
            env={**configuration.child_env(), "PATH": f"{self.bin}:{os.environ['PATH']}",
                 "TMPDIR": os.environ.get("TMPDIR", str(self.root)),
                 "FAKE_PODMAN_LOG": str(self.log), "FAKE_MACHINE_MEMORY": memory,
                 "FAKE_MACHINE_STOPPED": str(self.stopped), "FAKE_MOUNTED": str(self.root / "mounted"), **env},
            capture_output=True,
            text=True,
            check=False,
        )

    def test_small_machine_warns_and_names_the_fix(self):
        result = self.run_make("bootstrap-preflight", "Darwin", "2048")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("has 2048 MiB", result.stderr)
        self.assertIn("podman machine set --cpus 4 --memory 4096", result.stderr)

    def test_machine_of_the_minimum_size_passes_quietly(self):
        result = self.run_make("bootstrap-preflight", "Darwin", "4096")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")

    def test_missing_machine_fails_on_macos(self):
        result = self.run_make("bootstrap-preflight", "Darwin")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("podman machine init --cpus 4 --memory 4096", result.stderr)

    def test_linux_needs_no_machine(self):
        result = self.run_make("bootstrap-machine-up", "Linux")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertNotIn("machine", self.log.read_text())

    def test_preflight_passes_with_a_stopped_machine(self):
        self.stopped.write_text("yes")
        result = self.run_make("bootstrap-preflight", "Darwin", "4096")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertIn("The Podman machine is not running", result.stdout)

    def test_recreate_starts_a_stopped_machine_before_it_uses_compose(self):
        self.stopped.write_text("yes")
        result = self.run_make("bootstrap-recreate", "Darwin", "4096")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [line for line in self.log.read_text().splitlines() if not line.startswith(("machine inspect", "inspect", "container exists"))]
        self.assertEqual(calls, ["machine start", "info", "compose version",
                                 "compose build", "compose up -d --force-recreate"])

    def test_missing_provider_is_named_once_the_machine_runs(self):
        self.stopped.write_text("yes")
        result = self.run_make("bootstrap-recreate", "Darwin", "4096", FAKE_NO_PROVIDER="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(NO_PROVIDER, result.stderr)
        self.assertNotIn("compose build", self.log.read_text())

    def test_missing_provider_fails_preflight(self):
        for system in ("Darwin", "Linux"):
            with self.subTest(system=system):
                result = self.run_make("bootstrap-preflight", system, "4096", FAKE_NO_PROVIDER="1")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(NO_PROVIDER, result.stderr)

    def test_a_machine_that_does_not_start_is_not_blamed_on_the_provider(self):
        self.stopped.write_text("yes")
        result = self.run_make("bootstrap-recreate", "Darwin", "4096", FAKE_START_FAILS="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Podman is not ready", result.stderr)
        self.assertNotIn(NO_PROVIDER, result.stderr)


COMPOSE_PODMAN = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$FAKE_PODMAN_LOG"
[[ "$1 $2" != "compose up" ]] || echo "$GRUMPYLAB_CONFIG_HOST_DIR" > "$FAKE_MOUNTED"
[[ "$*" != "inspect --format {{range"* ]] || { cat "$FAKE_MOUNTED"; exit 0; }
case "$1 $2" in
  "compose build") echo "building"; exit "${FAKE_BUILD_EXIT:-0}" ;;
  "container exists") [[ -s "$FAKE_MOUNTED" ]]; exit ;;
  "inspect --format") echo "${FAKE_STATE:-running}" ;;
esac
exit 0
"""


class QuickstartTests(unittest.TestCase):
    """make bootstrap-quickstart and bootstrap-recreate fail when the toolbox image does not build or does not run."""

    setUp = BootstrapPreflightTests.setUp
    TARGET, DONE, UP = "bootstrap-quickstart", "Bootstrap quick start complete.", "compose up -d"

    def quickstart(self, **env):
        (self.bin / "uname").write_text("#!/bin/sh\necho Linux\n")
        (self.bin / "uname").chmod(0o755)
        (self.bin / "podman").write_text(COMPOSE_PODMAN)
        (self.bin / "podman").chmod(0o755)
        return subprocess.run(
            ["make", "--no-print-directory", "-f", str(ROOT / "Makefile"), self.TARGET],
            cwd=self.root,
            env={**configuration.child_env(), "PATH": f"{self.bin}:{os.environ['PATH']}",
                 "TMPDIR": os.environ.get("TMPDIR", str(self.root)),
                 "FAKE_PODMAN_LOG": str(self.log), "FAKE_MOUNTED": str(self.root / "mounted"), **env},
            capture_output=True, text=True, check=False)

    def calls(self):
        """From the build on. Before it, a plain start asks whether a toolbox runs already (tests/test_toolbox_up.py)."""
        lines = [line for line in self.log.read_text().splitlines()
                 if line.startswith(("compose", "inspect")) and line != "compose version"]
        return lines[lines.index("compose build"):]

    def test_a_failed_build_fails_and_starts_nothing(self):
        result = self.quickstart(FAKE_BUILD_EXIT="3")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(self.DONE, result.stdout)
        self.assertEqual(self.calls(), ["compose build"])

    def test_a_toolbox_that_does_not_run_fails(self):
        result = self.quickstart(FAKE_STATE="exited")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("is not running", result.stderr)
        self.assertNotIn(self.DONE, result.stdout)

    def test_a_built_and_running_toolbox_completes(self):
        result = self.quickstart()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(self.DONE, result.stdout)
        self.assertEqual(self.calls()[:3], ["compose build", self.UP,
                                            "inspect --format {{.State.Status}} grumpylab-bootstrap-toolbox"])


class RecreateTests(QuickstartTests):
    """The same for a toolbox that is replaced."""

    TARGET, DONE, UP = "bootstrap-recreate", "Toolbox rebuilt and recreated.", "compose up -d --force-recreate"


class ToolboxSizeTests(unittest.TestCase):
    def test_toolbox_leaves_memory_on_an_agent_vm(self):
        toolbox = yaml.safe_load((ROOT / COMPOSE).read_text())["services"]["toolbox"]
        agents = yaml.safe_load((configuration.path("hosts/agents/agent-vms.yaml")).read_text())["agent_vms"]
        guaranteed = {vm["size_overrides"]["memory_min_mb"]["value"] for vm in agents}
        minimum = re.search(r"^MEMORY_MIB=(\d+)$", (ROOT / "scripts/toolbox-up").read_text(), re.M)
        # Every agent VM guarantees at least the Podman machine's memory.
        self.assertGreaterEqual(min(guaranteed), int(minimum[1]))
        self.assertIs(toolbox["init"], True)
        limit = re.fullmatch(r"(\d+)g", toolbox["mem_limit"])
        self.assertLessEqual(int(limit[1]) * 1024, min(guaranteed) / 2)


if __name__ == "__main__":
    unittest.main()
