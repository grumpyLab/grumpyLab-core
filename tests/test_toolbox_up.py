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
  "compose up -d --force-recreate") pwd >> "$LOG"; : > "$LOG.up"; echo "$GRUMPYLAB_CONFIG_HOST_DIR" > "$MOUNTED" ;;
  # podman-compose 1.6 replaces a container that was made for another folder, also a running one. An older one keeps it.
  "compose up -d") pwd >> "$LOG"; : > "$LOG.up"
    [ -s "$MOUNTED" ] && [ -n "${OLD_COMPOSE:-}" ] || echo "$GRUMPYLAB_CONFIG_HOST_DIR" > "$MOUNTED" ;;
  "container exists"*) [ -z "${NO_ANSWER:-}" ] || exit 125; [ -s "$MOUNTED" ] ;;
  # What it is before compose, and after it.
  *State.Status*) if [ -e "$LOG.up" ]; then echo "${AFTER:-running}"; else echo "${BEFORE:-running}"; fi ;;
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
        (self.tmp / "log.up").unlink(missing_ok=True)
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

    def test_a_plain_start_never_replaces_a_running_toolbox_of_another_folder(self):
        other = self.make_config("other")
        for compose in ({}, {"OLD_COMPOSE": 1}):
            for there in (self.core, other):
                with self.subTest(compose=compose, there=there.name):
                    self.mounted.write_text(str(there))
                    self.log.write_text("")
                    (self.config / ".env").unlink(missing_ok=True)
                    said = self.up(code=1, GRUMPYLAB_CONFIG_DIR=self.config, **compose)
                    self.assertIn(f"has {there} at /workspace/config, not {self.config}. Nothing was changed", said)
                    self.assertIn(": scripts/toolbox-up recreate", said)
                    self.nothing_started()
                    self.assertEqual(self.mounted.read_text(), str(there))
                    self.assertFalse((self.config / ".env").exists())
                    self.up("recreate", GRUMPYLAB_CONFIG_DIR=self.config, **compose)
                    self.assertEqual(self.mounted.read_text().strip(), str(self.config))

    def test_a_plain_start_leaves_its_own_running_toolbox_as_it_is(self):
        """Also after compose.yaml has changed: compose would replace the container then, so it isn't even asked."""
        self.up(GRUMPYLAB_CONFIG_DIR=self.config)
        self.log.write_text("")
        with (self.core / COMPOSE / "compose.yaml").open("a") as compose:
            compose.write("# a later version of the core\n")
        said = self.up(GRUMPYLAB_CONFIG_DIR=self.config)
        self.nothing_started()
        self.assertIn(f"runs already, with {self.config} at /workspace/config. It keeps the image and the settings", said)
        self.assertIn("scripts/toolbox-up recreate", said)
        self.assertIn("complete", said)
        self.up("recreate", GRUMPYLAB_CONFIG_DIR=self.config)
        self.assertIn("compose up -d --force-recreate", self.log.read_text())

    def test_a_stopped_toolbox_is_started_with_what_changed(self):
        self.mounted.write_text(str(self.config))
        for before in ("exited", "created", "stopped", "configured"):
            self.log.write_text("")
            self.assertIn("complete", self.up(GRUMPYLAB_CONFIG_DIR=self.config, BEFORE=before))
            self.assertIn("compose build\n", self.log.read_text())
            self.assertIn("compose up -d\n", self.log.read_text())

    def test_without_a_configuration_a_running_toolbox_that_has_one_names_it_first(self):
        self.mounted.write_text(str(self.config))
        said = self.up(code=1)
        self.assertRegex(said, f"no configuration is set. .*Set GRUMPYLAB_CONFIG_DIR={self.config} and run this again.*scripts/toolbox-up recreate")
        self.nothing_started()
        self.assertFalse((self.core / ".env").exists())
        self.up(GRUMPYLAB_CONFIG_DIR=self.config)

    def test_a_paused_toolbox_is_not_a_stopped_one(self):
        for there in (self.config, self.core):
            self.mounted.write_text(str(there))
            said = self.up(code=1, GRUMPYLAB_CONFIG_DIR=self.config, BEFORE="paused")
            self.assertIn("podman unpause grumpylab-bootstrap-toolbox", said)
            self.nothing_started()

    def test_no_answer_is_not_taken_for_no_toolbox(self):
        for there in ("", str(self.config)):
            self.mounted.write_text(there)
            said = self.up(code=1, GRUMPYLAB_CONFIG_DIR=self.config, NO_ANSWER=1)
            self.assertIn("Podman doesn't say how the toolbox container", said)
            self.nothing_started()

    def test_a_stopped_toolbox_of_another_folder_is_replaced_or_named(self):
        """Nothing runs in it. The newer compose replaces it, and what the older one starts again is found out."""
        self.mounted.write_text(str(self.core))
        self.up(GRUMPYLAB_CONFIG_DIR=self.config, BEFORE="exited")
        self.assertEqual(self.mounted.read_text().strip(), str(self.config))
        self.mounted.write_text(str(self.core))
        said = self.up(code=1, GRUMPYLAB_CONFIG_DIR=self.config, BEFORE="exited", OLD_COMPOSE=1)
        self.assertIn(f"has {self.core} at /workspace/config, not {self.config}; run: scripts/toolbox-up recreate", said)
        self.assertNotIn("Nothing was changed", said)

    def test_it_is_not_run_from_a_worktree_of_the_core(self):
        worktree = self.core / ".claude/worktrees/x"
        shutil.copytree(self.core / "scripts", worktree / "scripts")
        shutil.copytree(self.core / COMPOSE, worktree / COMPOSE)
        (worktree / ".env.example").write_text("")
        self.core = worktree
        self.assertIn("main checkout", self.up(code=1, GRUMPYLAB_CONFIG_DIR=self.config))
        self.nothing_started()

    def test_failures_are_failures(self):
        for env, text in (({"BUILD_EXIT": 3}, "not built"), ({"AFTER": "exited"}, "is not running"), ({"NO_PROVIDER": 1}, "provider is unavailable")):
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
