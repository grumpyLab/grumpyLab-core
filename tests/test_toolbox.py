"""scripts/toolbox runs in the caller's checkout, worktrees included, through a fake podman."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
MOUNT_DEST = "/workspace/grumpyLab"

FAKE_PODMAN = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$FAKE_PODMAN_LOG"
case "$1 $2" in
  "inspect --format")
    case "$3" in
      *State.Running*) echo true ;;
      *.Image*) echo image-id ;;
      *agent-secrets-root*) printf '%s\\n' "${FAKE_AGENT_MOUNT:-}" ;;
      */workspace/config*) printf '%s\\n' "${FAKE_CONFIG_SOURCE:-}" ;;
      *.Mounts*) printf '%s\\n' "$FAKE_MOUNT_SOURCE" ;;
    esac ;;
  "image inspect") echo image-id ;;
esac
exit 0
"""


class ToolboxPathMappingTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        self.main = self.tmp / "grumpyLab"
        self.worktree = self.main / ".claude" / "worktrees" / "stream"
        for checkout in (self.main, self.worktree):
            (checkout / "scripts").mkdir(parents=True)
            shutil.copy2(ROOT / "scripts" / "toolbox", checkout / "scripts" / "toolbox")
        (self.main / ".git" / "worktrees" / "stream").mkdir(parents=True)
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "podman").write_text(FAKE_PODMAN)
        (bin_dir / "podman").chmod(0o755)
        self.log = self.tmp / "podman.log"
        self.path = f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}"

    def resolved_main(self):
        return str(self.main.resolve())

    def run_toolbox(self, checkout, mount_source, **environment):
        """Run checkout's toolbox, returning its podman calls other than inspect."""
        self.log.write_text("")
        result = subprocess.run(
            [str(checkout / "scripts" / "toolbox"), "make", "check"],
            cwd=checkout,
            env={
                "PATH": self.path,
                "FAKE_PODMAN_LOG": str(self.log),
                "FAKE_MOUNT_SOURCE": mount_source,
                # No agent host here unless a test makes one.
                "GRUMPYLAB_AGENT_SECRETS_ROOT": str(self.tmp / "agent-secrets-root"),
                **environment,
            },
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )
        calls = [line for line in self.log.read_text().splitlines()
                 if not line.startswith(("inspect ", "image inspect "))]
        return result, calls

    def test_main_checkout_runs_at_mount_root(self):
        result, calls = self.run_toolbox(self.main, str(self.main))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [f"exec -i -w {MOUNT_DEST} grumpylab-bootstrap-toolbox make check"])

    def test_bitwarden_settings_are_forwarded_by_name_only(self):
        result, calls = self.run_toolbox(self.main, str(self.main), BWS_ACCESS_TOKEN="made-up-token",
                                         BWS_PROJECT_ID="made-up-main", BWS_PROJECT_ID_AGENTS="made-up-agents",
                                         SANDBOX_BWS_PROJECT_ID="made-up-sandbox")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [f"exec -i -w {MOUNT_DEST} -e BWS_ACCESS_TOKEN -e BWS_PROJECT_ID "
                                 "-e BWS_PROJECT_ID_AGENTS grumpylab-bootstrap-toolbox make check"])

    def test_unknown_mount_keeps_mount_root(self):
        result, calls = self.run_toolbox(self.worktree, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [f"exec -i -w {MOUNT_DEST} grumpylab-bootstrap-toolbox make check"])

    def test_worktree_runs_in_worktree_and_links_host_gitdir(self):
        (self.worktree / ".git").write_text(
            f"gitdir: {self.resolved_main()}/.git/worktrees/stream\n")
        result, calls = self.run_toolbox(self.worktree, str(self.main))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(calls), 2, calls)
        self.assertTrue(calls[0].startswith("exec grumpylab-bootstrap-toolbox sh -c "), calls[0])
        self.assertTrue(calls[0].endswith(f" sh {self.resolved_main()} {MOUNT_DEST}"), calls[0])
        self.assertEqual(
            calls[1],
            f"exec -i -w {MOUNT_DEST}/.claude/worktrees/stream grumpylab-bootstrap-toolbox make check")

    def test_worktree_of_another_repo_is_not_linked(self):
        (self.worktree / ".git").write_text("gitdir: /elsewhere/.git/worktrees/stream\n")
        result, calls = self.run_toolbox(self.worktree, str(self.main))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            calls,
            [f"exec -i -w {MOUNT_DEST}/.claude/worktrees/stream grumpylab-bootstrap-toolbox make check"])

    def test_checkout_outside_mount_fails(self):
        other = self.tmp / "other"
        other.mkdir()
        result, calls = self.run_toolbox(self.worktree, str(other))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("outside the toolbox mount", result.stderr)
        self.assertEqual(calls, [])

    def test_an_agent_host_toolbox_without_the_secrets_mount_is_flagged(self):
        root = self.tmp / "agent-secrets-root"
        root.mkdir()
        result, calls = self.run_toolbox(self.main, str(self.main))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("does not see the fetched secrets", result.stderr)
        self.assertIn("make bootstrap-recreate", result.stderr)
        self.assertEqual(len(calls), 1)

        result, _ = self.run_toolbox(self.main, str(self.main), FAKE_AGENT_MOUNT=str(root))
        self.assertNotIn("fetched secrets", result.stderr)

    def test_no_agent_host_no_warning(self):
        result, _ = self.run_toolbox(self.main, str(self.main))
        self.assertNotIn("fetched secrets", result.stderr)



class ToolboxConfigurationMountTests(unittest.TestCase):
    """The second mount: a configuration tree beside the core, at /workspace/config."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name).resolve()
        self.core = self.tmp / "grumpyLab-core"
        self.core_wt = self.core / ".claude" / "worktrees" / "stream"
        self.config = self.tmp / "grumpyLab-config-private"
        self.config_wt = self.config / ".claude" / "worktrees" / "facts"
        for checkout in (self.core, self.core_wt):
            (checkout / "scripts").mkdir(parents=True)
            shutil.copy2(ROOT / "scripts" / "toolbox", checkout / "scripts" / "toolbox")
        (self.core / ".git" / "worktrees" / "stream").mkdir(parents=True)
        (self.core_wt / ".git").write_text(f"gitdir: {self.core}/.git/worktrees/stream\n")
        (self.config / ".git" / "worktrees" / "facts").mkdir(parents=True)
        self.config_wt.mkdir(parents=True)
        (self.config_wt / ".git").write_text(f"gitdir: {self.config}/.git/worktrees/facts\n")
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "podman").write_text(FAKE_PODMAN)
        (bin_dir / "podman").chmod(0o755)
        self.log = self.tmp / "podman.log"
        self.path = f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}"

    def run_toolbox(self, checkout, config=None, config_source=None, mount_source=None):
        self.log.write_text("")
        environment = {
            "PATH": self.path,
            "FAKE_PODMAN_LOG": str(self.log),
            "FAKE_MOUNT_SOURCE": str(mount_source or self.core),
            "FAKE_CONFIG_SOURCE": str(config_source or ""),
            "GRUMPYLAB_AGENT_SECRETS_ROOT": str(self.tmp / "agent-secrets-root"),
        }
        if config is not None:
            environment["GRUMPYLAB_CONFIG_DIR"] = str(config)
        result = subprocess.run([str(checkout / "scripts" / "toolbox"), "make", "check"], cwd=checkout,
                                env=environment, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                check=False)
        calls = [line for line in self.log.read_text().splitlines()
                 if not line.startswith(("inspect ", "image inspect "))]
        return result, calls

    def test_without_a_configuration_nothing_changes(self):
        # Every session uses this container: unset, the call is the one from before the second mount,
        # with or without that mount.
        for config_source in (None, self.core, self.config):
            with self.subTest(config_source=config_source):
                result, calls = self.run_toolbox(self.core, config_source=config_source)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(calls, [f"exec -i -w {MOUNT_DEST} grumpylab-bootstrap-toolbox make check"])
                self.assertEqual(result.stderr, "")

    def test_the_configuration_in_the_core_checkout_stays_there(self):
        # The default second mount is the core checkout itself: the configuration is translated to the first.
        result, calls = self.run_toolbox(self.core, config=self.core, config_source=self.core)
        self.assertEqual(calls, [f"exec -i -w {MOUNT_DEST} -e GRUMPYLAB_CONFIG_DIR={MOUNT_DEST} "
                                 "grumpylab-bootstrap-toolbox make check"])

    def test_all_four_combinations_pick_the_right_trees(self):
        cases = [
            (self.core, self.config, MOUNT_DEST, "/workspace/config"),
            (self.core, self.config_wt, MOUNT_DEST, "/workspace/config/.claude/worktrees/facts"),
            (self.core_wt, self.config, f"{MOUNT_DEST}/.claude/worktrees/stream", "/workspace/config"),
            (self.core_wt, self.config_wt, f"{MOUNT_DEST}/.claude/worktrees/stream",
             "/workspace/config/.claude/worktrees/facts"),
        ]
        for checkout, config, workdir, config_dir in cases:
            with self.subTest(checkout=checkout.name, config=config.name):
                result, calls = self.run_toolbox(checkout, config=config, config_source=self.config)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(calls[-1], f"exec -i -w {workdir} -e GRUMPYLAB_CONFIG_DIR={config_dir} "
                                            "grumpylab-bootstrap-toolbox make check")
                links = [call for call in calls[:-1] if call.startswith("exec grumpylab-bootstrap-toolbox sh -c ")]
                expected = ([f" sh {self.core} {MOUNT_DEST}"] if checkout == self.core_wt else []) + \
                           ([f" sh {self.config} /workspace/config"] if config == self.config_wt else [])
                self.assertEqual([next(e for e in expected if c.endswith(e)) for c in links], expected)

    def test_a_third_folder_is_refused_with_what_to_do(self):
        third = self.tmp / "elsewhere"
        third.mkdir()
        for config_source in (self.config, None):  # with the second mount, and a toolbox from before it
            with self.subTest(config_source=config_source):
                result, calls = self.run_toolbox(self.core, config=third, config_source=config_source)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("outside the toolbox mounts", result.stderr)
                self.assertIn("GRUMPYLAB_CONFIG_HOST_DIR=", result.stderr)
                self.assertIn("make bootstrap-recreate", result.stderr)
                self.assertEqual(calls, [])

    def test_a_relative_or_missing_configuration_is_refused(self):
        for config, message in (("grumpyLab-config-private", "absolute path"), (self.tmp / "missing", "not a folder")):
            with self.subTest(config=config):
                result, calls = self.run_toolbox(self.core, config=config, config_source=self.config)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertEqual(calls, [])

    def test_compose_mounts_the_configuration_with_the_checkout_as_default(self):
        compose = (ROOT / "services/containers/bootstrap/podman-compose/compose.yaml").read_text()
        self.assertIn("- ${GRUMPYLAB_CONFIG_HOST_DIR:-../../../../}:/workspace/config", compose)
        self.assertIn("- ../../../../:/workspace/grumpyLab", compose)


if __name__ == "__main__":
    unittest.main()
