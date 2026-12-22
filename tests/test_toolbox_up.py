"""scripts/toolbox-up: on a workstation with only Podman and sh, with the right configuration mounted, or a clear stop."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = "services/containers/bootstrap/podman-compose"
# All that a workstation has beside Podman: what POSIX asks for, and the script uses.
POSIX = ("sh", "cat", "cp", "dirname", "sed", "uname", "touch")
FAKE_PODMAN = """#!/bin/sh
echo "$*" >> "$LOG"
case "$*" in
  "compose version") [ -z "${NO_PROVIDER:-}" ] ;;
  "compose build") exit "${BUILD_EXIT:-0}" ;;
  "compose up -d --force-recreate") pwd >> "$LOG"; echo "$GRUMPYLAB_CONFIG_HOST_DIR" > "$MOUNTED" ;;
  # As compose does: a container that exists already stays as it is.
  "compose up -d") pwd >> "$LOG"; [ -s "$MOUNTED" ] || echo "$GRUMPYLAB_CONFIG_HOST_DIR" > "$MOUNTED" ;;
  *State.Running*) echo "${RUNNING:-true}" ;;
  *Mounts*) cat "$MOUNTED" ;;
esac
"""


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.core = self.tmp / "the core"  # a space, as a home folder may have
        (self.core / "scripts").mkdir(parents=True)
        shutil.copy(ROOT / "scripts/toolbox-up", self.core / "scripts/toolbox-up")
        (self.core / COMPOSE).mkdir(parents=True)
        shutil.copy(ROOT / COMPOSE / "compose.yaml", self.core / COMPOSE / "compose.yaml")
        (self.core / ".env.example").write_text("EXAMPLE=1\n")
        self.config = self.make_config("my config")
        self.log, self.mounted = self.tmp / "log", self.tmp / "mounted"
        self.log.write_text("")
        self.mounted.write_text("")
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        for name in POSIX:
            (self.bin / name).symlink_to(shutil.which(name))
        (self.bin / "podman").write_text(FAKE_PODMAN)
        (self.bin / "podman").chmod(0o755)

    def make_config(self, name):
        config = self.tmp / name
        config.mkdir()
        (config / "grumpylab-config.yaml").write_text("example: false\n")
        return config

    def up(self, *args, code=0, **env):
        env = {key: str(value) for key, value in env.items()}
        run = subprocess.run([str(self.bin / "sh"), str(self.core / "scripts/toolbox-up"), *args], cwd=self.tmp, capture_output=True, text=True,
                             check=False, env={"PATH": str(self.bin), "LOG": str(self.log), "MOUNTED": str(self.mounted), **env})
        self.assertEqual(run.returncode == 0, code == 0, run.stdout + run.stderr)
        self.assertNotIn("not found", run.stderr)
        return run.stdout + run.stderr

    def nothing_started(self):
        self.assertNotIn("compose build", self.log.read_text())
        self.assertNotIn("compose up", self.log.read_text())


class MountTests(Fixture):
    def test_the_path_has_no_make_bash_or_python(self):
        for name in ("make", "bash", "python3", "git"):
            self.assertIsNone(shutil.which(name, path=str(self.bin)))

    def test_the_configuration_is_mounted_and_named(self):
        for step in ((), ("recreate",)):
            said = self.up(*step, GRUMPYLAB_CONFIG_DIR=self.config)
            self.assertIn(f"Configuration: {self.config}, at /workspace/config.", said)
            self.assertEqual(self.mounted.read_text().strip(), str(self.config))
        self.assertIn(str(self.core / COMPOSE), self.log.read_text())  # compose runs beside its file
        self.assertEqual((self.config / ".env").read_text(), "EXAMPLE=1\n")
        self.assertEqual((self.config / ".env").stat().st_mode & 0o777, 0o600)
        self.assertFalse((self.core / ".env").exists())

    def test_an_existing_settings_file_is_never_touched(self):
        (self.config / ".env").write_text("MINE=1\n")
        self.assertIn("already exists", self.up(GRUMPYLAB_CONFIG_DIR=self.config))
        self.assertEqual((self.config / ".env").read_text(), "MINE=1\n")

    def test_a_worktree_or_a_link_gives_the_main_checkout(self):
        worktree = self.config / ".claude/worktrees/x"
        worktree.mkdir(parents=True)
        (worktree / "grumpylab-config.yaml").write_text("example: false\n")
        (worktree / ".git").write_text(f"gitdir: {self.config}/.git/worktrees/x\n")
        link = self.tmp / "link"
        link.symlink_to(self.config)
        for config in (worktree, link):
            self.up("recreate", GRUMPYLAB_CONFIG_DIR=config)
            self.assertEqual(self.mounted.read_text().strip(), str(self.config))

    def test_the_core_alone_works_and_says_so(self):
        inside = self.core / "tests/config"  # what make finds in a core alone
        inside.mkdir(parents=True)
        for env in ({}, {"GRUMPYLAB_CONFIG_DIR": inside}, {"GRUMPYLAB_CONFIG_DIR": self.core}):
            self.assertIn("No configuration beside the core", self.up("recreate", **env))
            self.assertEqual(self.mounted.read_text().strip(), str(self.core))
        self.assertTrue((self.core / ".env").exists())

    def test_a_folder_that_was_named_must_hold_the_configuration(self):
        self.up("recreate", GRUMPYLAB_CONFIG_DIR=self.config, GRUMPYLAB_CONFIG_HOST_DIR=self.config)
        self.up("recreate", GRUMPYLAB_CONFIG_HOST_DIR=self.config)
        self.assertEqual(self.mounted.read_text().strip(), str(self.config))
        self.log.write_text("")
        other = self.make_config("other")
        self.assertIn("make them agree", self.up(code=1, GRUMPYLAB_CONFIG_DIR=self.config, GRUMPYLAB_CONFIG_HOST_DIR=other))
        self.nothing_started()

    def test_what_cannot_be_mounted_stops_before_anything(self):
        stray, colon = self.tmp / "stray", self.make_config("a:b")
        stray.mkdir()
        for value, text in (("", "absolute path"), ("relative", "absolute path"), (self.tmp / "missing", "not a folder"),
                            (stray, "is not a configuration"), (colon, "colon")):
            for step in ((), ("recreate",)):
                self.assertIn(text, self.up(*step, code=1, GRUMPYLAB_CONFIG_DIR=value))
        self.nothing_started()

    def test_a_container_made_for_another_folder_is_found_out(self):
        self.mounted.write_text(str(self.core))  # an older toolbox, which `up` leaves alone
        said = self.up(code=1, GRUMPYLAB_CONFIG_DIR=self.config)
        self.assertIn(f"has {self.core} at /workspace/config, not {self.config}", said)
        self.assertIn("scripts/toolbox-up recreate", said)
        self.up("recreate", GRUMPYLAB_CONFIG_DIR=self.config)

    def test_it_is_not_run_from_a_worktree_of_the_core(self):
        worktree = self.core / ".claude/worktrees/x"
        shutil.copytree(self.core / "scripts", worktree / "scripts")
        shutil.copytree(self.core / COMPOSE, worktree / COMPOSE)
        (worktree / ".env.example").write_text("")
        self.core = worktree
        self.assertIn("main checkout", self.up(code=1, GRUMPYLAB_CONFIG_DIR=self.config))
        self.nothing_started()

    def test_failures_are_failures(self):
        for env, text in (({"BUILD_EXIT": 3}, "not built"), ({"RUNNING": "false"}, "is not running"), ({"NO_PROVIDER": 1}, "provider is unavailable")):
            said = self.up(code=1, GRUMPYLAB_CONFIG_DIR=self.config, **env)
            self.assertIn(text, said)
            self.assertNotIn("complete", said)
        self.assertIn("unknown step", self.up("restart", code=1))
        self.assertIn("one step", self.up("ready", "recreate", code=1))

    def test_make_only_calls_it(self):
        makefile = (ROOT / "Makefile").read_text()
        self.assertNotIn("podman compose", makefile)
        for target, step in (("bootstrap-compose-up bootstrap-quickstart", ""), ("bootstrap-recreate", " recreate")):
            self.assertIn(f"\n{target}:\n\t@$(TOOLBOX_UP){step}\n", makefile)


if __name__ == "__main__":
    unittest.main()
