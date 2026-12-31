# check-fast: slow (over 20 s in make check; make check-fast leaves it out)
"""The lookup rules for the Makefile, agent-ssh, operator_env and proxmox_config:
where the configuration is (GRUMPYLAB_CONFIG_DIR), and where the keys are."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import checkout_paths  # noqa: E402
from checkout_paths import (CONFIG_PATHS, MARKER, ConfigError, config_dir, core_dir_from, main_checkout,  # noqa: E402
                            redirect, require_live, secrets_dir, side, tree)
from proxmox_config import Config, ssh_env  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
import configuration  # noqa: E402  (the configuration the tests are given)
# What make check uses here: this checkout, or its test data in a core alone.
CHECKED = checkout_paths.check_config_dir(ROOT)


class KeyLookupTests(unittest.TestCase):
    def setUp(self):
        # The lookup itself, as with the variable unset; a test sets it where it needs one.
        self.enterContext(mock.patch.dict(os.environ))
        os.environ.pop("GRUMPYLAB_CONFIG_DIR", None)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        # Resolved: make's CURDIR and Path.cwd() resolve symlinks (macOS /var -> /private/var).
        self.tmp = Path(directory.name).resolve()
        self.main = self.tmp / "main"
        self.keys = self.main / "secrets/runtime"
        self.keys.mkdir(parents=True)
        (self.main / ".git").mkdir()
        self.worktree = self.main / ".claude/worktrees/stream"
        self.worktree.mkdir(parents=True)
        self.leftover = self.worktree / "secrets/runtime"
        for root in (self.main, self.worktree):
            (root / "grumpylab-config.yaml").write_text("example: false\n")  # a real configuration tree
            configuration.tested_core(root)

    def env(self, **extra):
        return {**configuration.tested_core(ROOT), "HOME": "/nonexistent", "GRUMPYLAB_TOOLBOX": "1",
                "TMPDIR": os.environ.get("TMPDIR", str(self.tmp)),
                # Never a real fetched set: the runner's folder that can't exist (scripts/agent_secrets.py).
                "GRUMPYLAB_AGENT_SECRETS": os.environ.get("GRUMPYLAB_AGENT_SECRETS", str(self.tmp / "no-set")),
                # A core alone is no configuration: the fake main checkout (example: false) stands in for one.
                **({} if configuration.OWN or not hasattr(self, "main") else {"GRUMPYLAB_CONFIG_DIR": str(self.main)}),
                **extra}

    def make(self, cwd, target, **extra):
        shutil.copyfile(ROOT / "Makefile.venv", cwd / "Makefile.venv")
        (cwd / "print.mk").write_text(
            "print-keys:\n\t@echo '$(AGENT_RW_SSH_PRIVATE_KEY_FILE)'\n"
            '\t@echo "$${GRUMPYLAB_KEY_DIR}"\n\t@echo "$${ANSIBLE_PRIVATE_KEY_FILE}"\n')
        result = subprocess.run(
            ["make", "--no-print-directory", "-f", str(ROOT / "Makefile"), "-f", "print.mk", target],
            cwd=cwd, env=self.env(**extra), capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.split()

    def shell_dir(self, root, **extra):
        """GRUMPYLAB_SECRETS_DIR as scripts/agent-ssh gives it to ssh."""
        (root / "scripts/lib").mkdir(parents=True, exist_ok=True)
        for name in ("agent-ssh", "lib/paths.sh", "checkout_paths.py", "agent_secrets.py"):
            shutil.copy(ROOT / "scripts" / name, root / "scripts" / name)
        fake = root / "fake-ssh"
        fake.write_text('#!/bin/sh\necho "$GRUMPYLAB_SECRETS_DIR"\n')
        fake.chmod(0o755)
        result = subprocess.run([str(root / "scripts/agent-ssh"), "host"],
                                env=self.env(AGENT_SSH_COMMAND=str(fake), **extra),
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def test_an_empty_leftover_folder_is_ignored_everywhere(self):
        self.leftover.mkdir(parents=True)
        self.assertEqual(secrets_dir(self.worktree), self.keys)
        self.assertEqual(ssh_env({}, self.worktree)["GRUMPYLAB_SECRETS_DIR"], str(self.keys))
        self.assertEqual(self.shell_dir(self.worktree), str(self.keys))
        self.assertEqual(self.make(self.worktree, "print-keys"),
                         [f"{self.keys}/agent-rw.key", str(self.keys), f"{self.keys}/ansible-automation.key"])

    def test_the_relative_default_in_the_env_file_means_the_main_checkout(self):
        # .env.example sets GRUMPYLAB_KEY_DIR=secrets/runtime.
        (self.main / ".env").write_text("GRUMPYLAB_KEY_DIR=secrets/runtime\n")
        self.assertEqual(self.make(self.worktree, "print-keys")[1:],
                         [str(self.keys), f"{self.keys}/ansible-automation.key"])

    def test_preparing_keys_never_creates_the_folder_in_a_worktree(self):
        (self.keys / "ansible-automation.key").write_text("fake\n")
        (self.keys / "ansible-automation.pub").write_text("fake\n")
        for setting in ("", "GRUMPYLAB_KEY_DIR=secrets/runtime\n"):
            with self.subTest(setting=setting):
                (self.main / ".env").write_text(setting)
                self.make(self.worktree, "ansible-keys-prepare")
                self.assertFalse(self.leftover.exists())

    def test_cleaning_keys_is_refused_in_a_worktree(self):
        keys = [self.keys / "ansible-automation.key", self.keys / "ansible-automation.pub"]
        for key in keys:
            key.write_text("stand-in\n")
        shutil.copyfile(ROOT / "Makefile.venv", self.worktree / "Makefile.venv")
        result = subprocess.run(["make", "--no-print-directory", "-f", str(ROOT / "Makefile"), "ansible-keys-clean"],
                                cwd=self.worktree, env=self.env(), capture_output=True, text=True, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Refusing in a worktree", result.stderr)
        self.assertTrue(all(key.exists() for key in keys))
        # In the main checkout it still removes them.
        shutil.copyfile(ROOT / "Makefile.venv", self.main / "Makefile.venv")
        result = subprocess.run(["make", "--no-print-directory", "-f", str(ROOT / "Makefile"), "ansible-keys-clean"],
                                cwd=self.main, env=self.env(), capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(key.exists() for key in keys))

    def test_explicit_overrides_win(self):
        other = self.tmp / "other-keys"
        self.assertEqual(self.shell_dir(self.worktree, GRUMPYLAB_SECRETS_DIR=str(other)), str(other))
        self.assertEqual(ssh_env({"GRUMPYLAB_SECRETS_DIR": str(other)}, self.worktree)["GRUMPYLAB_SECRETS_DIR"],
                         str(other))
        self.assertEqual(self.make(self.worktree, "print-keys", GRUMPYLAB_KEY_DIR=str(other),
                                   AGENT_RW_SSH_PRIVATE_KEY_FILE=f"{other}/rw.key"),
                         [f"{other}/rw.key", str(other), f"{other}/ansible-automation.key"])
        self.assertEqual(redirect("elsewhere/key", self.worktree), "elsewhere/key")

    def test_a_worktree_outside_the_main_checkout(self):
        other = self.tmp / "other"
        (other / "secrets/runtime").mkdir(parents=True)
        (other / ".git").write_text(f"gitdir: {self.main}/.git/worktrees/other\n")
        self.assertEqual(secrets_dir(other), self.keys)
        self.assertEqual(self.make(other, "print-keys")[0], f"{self.keys}/agent-rw.key")

    def test_the_main_checkout_uses_its_own(self):
        self.assertIsNone(main_checkout(self.main))
        self.assertEqual(self.shell_dir(self.main), str(self.keys))
        self.assertEqual(self.make(self.main, "print-keys")[:2], [str(self.keys / "agent-rw.key"), str(self.keys)])

    def test_keys_follow_the_configuration(self):
        # The configuration beside the core keeps the keys and .env: its main checkout's folder,
        # also when the variable names one of its worktrees.
        config = self.tmp / "config"
        (config / "secrets/runtime").mkdir(parents=True)
        (config / MARKER).write_text("example: false\n")
        config_wt = config / ".claude/worktrees/facts"
        config_wt.mkdir(parents=True)
        (config_wt / MARKER).write_text("example: false\n")
        for root in (self.main, self.worktree):
            for named in (config, config_wt):
                with self.subTest(root=root.name, config=named.name):
                    self.assertEqual(secrets_dir(root, {"GRUMPYLAB_CONFIG_DIR": str(named)}),
                                     config / "secrets/runtime")

    def test_unset_keeps_the_checkouts_folder_also_in_a_core_alone(self):
        self.assertEqual(secrets_dir(self.worktree, {}), self.keys)
        core = self.tmp / "core"
        core.mkdir()  # no configuration: its own path, no traceback
        self.assertEqual(secrets_dir(core, {}), core / "secrets/runtime")

    @configuration.own_checkout
    def test_the_core_itself_as_the_configuration_gives_todays_folder(self):
        # Make exports GRUMPYLAB_CONFIG_DIR as the core's own checkout when no other tree is given.
        core = checkout_paths.CORE
        self.assertEqual(secrets_dir(self.worktree, {"GRUMPYLAB_CONFIG_DIR": str(core)}), self.keys)
        self.assertEqual(secrets_dir(self.worktree, {"GRUMPYLAB_CONFIG_DIR": str(core)}), secrets_dir(self.worktree, {}))

    def test_a_wrong_configuration_is_refused_not_replaced(self):
        for value, message in (("", "empty"), ("relative/path", "relative"), (str(self.tmp / "missing"), "not a folder")):
            with self.subTest(value=value):
                with self.assertRaises(ConfigError) as caught:
                    secrets_dir(self.main, {"GRUMPYLAB_CONFIG_DIR": value})
                self.assertIn(message, str(caught.exception))


def mark(folder: Path, example: bool) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / MARKER).write_text(f"# test tree\nexample: {'true' if example else 'false'}\n")
    return folder


class ConfigLookupTests(unittest.TestCase):
    """GRUMPYLAB_CONFIG_DIR (docs/specifications/data-specification.md#configuration-tree)."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name).resolve()
        self.real = mark(self.tmp / "real", example=False)
        self.example = mark(self.tmp / "example", example=True)
        configuration.tested_core(self.real)

    def env(self, **extra):
        return {**configuration.tested_core(ROOT), "HOME": "/nonexistent", "GRUMPYLAB_TOOLBOX": "1",
                "TMPDIR": os.environ.get("TMPDIR", str(self.tmp)),
                # Never a real fetched set: the runner's folder that can't exist (scripts/agent_secrets.py).
                "GRUMPYLAB_AGENT_SECRETS": os.environ.get("GRUMPYLAB_AGENT_SECRETS", str(self.tmp / "no-set")),
                # A core alone is no configuration: the fake main checkout (example: false) stands in for one.
                **({} if configuration.OWN or not hasattr(self, "main") else {"GRUMPYLAB_CONFIG_DIR": str(self.main)}),
                **extra}

    def make(self, *goals, **extra):
        """make in this checkout, with print-config, a target that isn't listed as offline."""
        (self.tmp / "print.mk").write_text('print-config:\n\t@echo "$${GRUMPYLAB_CONFIG_DIR}"\n')
        return subprocess.run(["make", "--no-print-directory", "-f", str(ROOT / "Makefile"),
                               "-f", str(self.tmp / "print.mk"), *goals],
                              cwd=ROOT, env=self.env(**extra), capture_output=True, text=True, check=False)

    def refused(self, value, reason):
        with self.assertRaises(ConfigError) as caught:
            config_dir({"GRUMPYLAB_CONFIG_DIR": value})
        self.assertIn(reason, str(caught.exception.code))
        # A SystemExit: no `except Exception` can turn it into a fallback.
        self.assertNotIsInstance(caught.exception, Exception)
        result = self.make("help", GRUMPYLAB_CONFIG_DIR=value)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(reason, result.stderr)
        self.assertIn("nothing falls back", result.stderr)

    @configuration.own_checkout
    def test_unset_is_this_checkout(self):
        self.assertEqual(config_dir({}), ROOT)
        self.assertEqual(require_live(environ={}), ROOT)
        self.assertEqual(tree(environ={}).config, ROOT)
        result = self.make("print-config")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), str(ROOT))

    def test_a_valid_tree_is_used_and_exported(self):
        self.assertEqual(config_dir({"GRUMPYLAB_CONFIG_DIR": str(self.real)}), self.real)
        result = self.make("print-config", GRUMPYLAB_CONFIG_DIR=str(self.real))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), str(self.real))
        # Given on the command line, too.
        result = self.make("print-config", f"GRUMPYLAB_CONFIG_DIR={self.real}")
        self.assertEqual(result.stdout.strip(), str(self.real), result.stderr)

    def test_a_wrong_path_is_refused(self):
        (self.tmp / "file").write_text("")
        self.refused(str(self.tmp / "missing"), "is not a folder")
        self.refused(str(self.tmp / "file"), "is not a folder")
        self.refused(str(self.tmp), f"has no {MARKER}")
        (self.tmp / "unclear").mkdir()
        (self.tmp / "unclear" / MARKER).write_text("example: maybe\n")
        self.refused(str(self.tmp / "unclear"), "must say `example: true` or `example: false`")
        self.refused("", "set but empty")

    def test_a_relative_path_is_refused(self):
        self.refused("real", "is relative")
        self.refused("./real", "is relative")

    def test_a_core_alone_is_not_a_configuration(self):
        core = self.tmp / "core"
        (core / "scripts").mkdir(parents=True)
        shutil.copy(ROOT / "scripts/checkout_paths.py", core / "scripts")
        result = subprocess.run([sys.executable, str(core / "scripts/checkout_paths.py"), "config-dir"],
                                env=self.env(), capture_output=True, text=True, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"has no {MARKER}", result.stderr)
        (core / "metadata/config/shared").mkdir(parents=True)  # a core alone has this too
        result = subprocess.run([sys.executable, str(core / "scripts/checkout_paths.py"), "config-dir"],
                                env=self.env(), capture_output=True, text=True, check=False)
        self.assertIn(f"has no {MARKER}", result.stderr)
        (core / "metadata/config/private").mkdir(parents=True)  # a whole checkout, before the split
        result = subprocess.run([sys.executable, str(core / "scripts/checkout_paths.py"), "live-config-dir"],
                                env=self.env(), capture_output=True, text=True, check=False)
        self.assertEqual(result.stdout.strip(), str(core), result.stderr)

    def test_an_example_is_refused_by_live_targets(self):
        environ = {"GRUMPYLAB_CONFIG_DIR": str(self.example)}
        self.assertEqual(config_dir(environ), self.example)
        with self.assertRaises(ConfigError) as caught:
            require_live(environ=environ)
        self.assertIn("is an example", str(caught.exception.code))
        # Offline targets may use it; any other goal, including one make doesn't list, may not.
        for goal in ("help", "config-validate --dry-run"):
            with self.subTest(goal=goal):
                result = self.make(*goal.split(), GRUMPYLAB_CONFIG_DIR=str(self.example))
                self.assertEqual(result.returncode, 0, result.stderr)
        for goal in ("print-config", "sandbox-list", "dns-plan", "base-converge"):
            with self.subTest(goal=goal):
                result = self.make("--dry-run", goal, GRUMPYLAB_CONFIG_DIR=str(self.example))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("is an example", result.stderr)
        result = self.make("--dry-run", "help", "sandbox-list", GRUMPYLAB_CONFIG_DIR=str(self.example))
        self.assertIn("is an example", result.stderr)
        # The Python and shell gates.
        with mock.patch.dict(os.environ, environ):
            with self.assertRaises(ConfigError):
                ssh_env({}, ROOT)
        fake = self.tmp / "fake-ssh"
        fake.write_text("#!/bin/sh\necho ran\n")
        fake.chmod(0o755)
        result = subprocess.run([str(ROOT / "scripts/agent-ssh"), "host"],
                                env=self.env(AGENT_SSH_COMMAND=str(fake), **environ),
                                capture_output=True, text=True, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("ran", result.stdout)
        self.assertIn("is an example", result.stderr)

    def test_make_looks_up_after_sandbox_args_is_unexported(self):
        made = self.tmp / "made"
        result = self.make("help", f"SANDBOX_ARGS=$(shell touch {made})", GRUMPYLAB_CONFIG_DIR=str(self.real))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(made.exists())

    def test_each_path_has_one_side(self):
        for path in ("hosts/infra/infra-vms.yaml", "metadata/config/private/agent-access.yaml",
                     "metadata/inventory/private/hosts.yml", "metadata/networks/segments.yaml",
                     "services/dns/config.yaml", "services/dns/zones/x.yaml",
                     "iac/terraform/environments/private/main.tf", MARKER):
            self.assertEqual(side(path), "config", path)
        for path in ("scripts/checkout_paths.py", "metadata/config/shared/templates/a.j2",
                     "metadata/virtual-machines/size-classes.yaml", "metadata/virtual-machines/images/cloud-images.yaml",
                     "services/dns/README.md", "iac/terraform/modules/vm/main.tf", "hostsfile", "Makefile"):
            self.assertEqual(side(path), "core", path)
        for path in ("/etc/hosts", "../hosts", "hosts/../scripts", "metadata", "services/dns", "iac/terraform"):
            with self.assertRaises(ValueError):
                side(path)
        split = tree(ROOT, self.real)
        self.assertEqual(split / "hosts/a.yaml", self.real / "hosts/a.yaml")
        self.assertEqual(split / "scripts/agent-ssh", ROOT / "scripts/agent-ssh")
        self.assertEqual(split / "/abs/known_hosts", Path("/abs/known_hosts"))

    def test_a_script_gets_no_path_that_leads_out_of_the_configuration(self):
        config = self.tmp / "linked"
        for name in ("hosts/real.yaml", "metadata/config/private/kept.yaml", "beside.yaml"):
            (config / name).parent.mkdir(parents=True, exist_ok=True)
            (config / name).write_text("a: 1\n")
        mark(config, example=False)
        away = self.tmp / "away.yaml"
        away.write_text("INVENTED: 1\n")
        (config / "hosts/good.yaml").symlink_to("real.yaml")
        (config / "hosts/away.yaml").symlink_to(away)
        (config / "hosts/beside.yaml").symlink_to("../beside.yaml")
        (config / "metadata/config/private/agent-access.yaml").symlink_to(away)
        split = tree(ROOT, config)
        self.assertEqual(split / "hosts/good.yaml", config / "hosts/good.yaml")
        with mock.patch.dict(os.environ, {"GRUMPYLAB_CONFIG_DIR": str(config)}):
            for ask in (lambda name: split / name, checkout_paths.path):
                for name in ("hosts/away.yaml", "hosts/beside.yaml", "metadata/config/private/agent-access.yaml"):
                    with self.subTest(name=name), self.assertRaises(SystemExit) as stopped:
                        ask(name)
                    self.assertIn(f"{name} is a link that doesn't lead to one of the configuration's files", str(stopped.exception.code))
                    self.assertNotIn("INVENTED", str(stopped.exception.code))

    def test_a_configuration_in_a_separate_folder(self):
        """The real configuration, copied out of the checkout, is what the scripts read."""
        separate = self.tmp / "separate"
        if configuration.OWN:
            prefixes = [p for p in CONFIG_PATHS if p not in (MARKER, "iac/terraform/environments")]  # never state
            listed = subprocess.run(["git", "-c", f"safe.directory={ROOT}", "ls-files", "-z", "--", *prefixes],
                                    cwd=ROOT, capture_output=True, text=True, check=True).stdout
            for name in filter(None, listed.split("\0")):
                (separate / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / name, separate / name)
        else:  # a core alone: its test data
            shutil.copytree(configuration.TEST_DATA, separate, ignore=shutil.ignore_patterns("iac", MARKER))
        mark(separate, example=False)
        environ = {"GRUMPYLAB_CONFIG_DIR": str(separate)}
        with mock.patch.dict(os.environ, environ):
            config = Config()
            self.assertEqual(config.tree.config, separate)
            pinned = next(name for name in config.target_names() if config.target(name).ca_file)
            self.assertTrue(config.target(pinned).ca_file.startswith(str(separate)))
            self.assertEqual(checkout_paths.path("hosts/infra/infra-vms.yaml"), separate / "hosts/infra/infra-vms.yaml")
            self.assertEqual(ssh_env({}, ROOT)["GRUMPYLAB_ROOT"], str(separate))
        validate = [sys.executable, str(ROOT / "scripts/validate-config.py")]
        result = subprocess.run(validate, cwd=self.tmp, env=self.env(**environ), capture_output=True, text=True,
                                check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Configuration validation passed.", result.stdout)
        # It reads the copy, not the checkout: break the copy and it fails.
        services = separate / "metadata/config/shared/services.yaml"
        services.write_text(services.read_text().replace("exposure: private", "exposure: nowhere", 1))
        result = subprocess.run(validate, cwd=self.tmp, env=self.env(**environ), capture_output=True, text=True,
                                check=False)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("invalid exposure 'nowhere'", result.stderr)


class CheckConfigTests(unittest.TestCase):
    """make check: the checkout's own configuration, or the core's test data, never the variable."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name).resolve()
        # A core alone: the Makefile and the lookup, its test data, no configuration of its own.
        self.core = self.tmp / "core"
        (self.core / "scripts").mkdir(parents=True)
        shutil.copy(ROOT / "Makefile", self.core)
        shutil.copy(ROOT / "scripts/checkout_paths.py", self.core / "scripts")
        mark(self.core / "tests/config", example=True)
        (self.core / "metadata/config/shared").mkdir(parents=True)  # core files live there too

    def make(self, core, *goals, **extra):
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/nonexistent", "GRUMPYLAB_TOOLBOX": "1", **extra}
        return subprocess.run(["make", "--no-print-directory", "--dry-run", "-p", *goals], cwd=core, env=env,
                              capture_output=True, text=True, check=False)

    def variable(self, result, name):
        # `make check` runs its parts in a sub-make, which --dry-run still starts and -p
        # prints too; it inherits the variable, so every copy must agree.
        [value] = {line.split(":=", 1)[1].strip() for line in result.stdout.splitlines()
                   if line.startswith(f"{name} :=")}
        return value

    def test_who_has_a_configuration_of_its_own(self):
        self.assertEqual(checkout_paths.own_configuration(ROOT), configuration.OWN)
        self.assertFalse(checkout_paths.own_configuration(self.core))
        self.assertEqual(checkout_paths.check_config_dir(ROOT), ROOT if configuration.OWN else ROOT / "tests/config")
        self.assertEqual(checkout_paths.check_config_dir(self.core), self.core / "tests/config")
        # A tree's marker decides: example: false is a configuration, example: true is not.
        self.assertTrue(checkout_paths.own_configuration(mark(self.tmp / "real", example=False)))
        self.assertFalse(checkout_paths.own_configuration(mark(self.tmp / "example", example=True)))

    def test_check_ignores_the_variable(self):
        elsewhere = mark(self.tmp / "elsewhere", example=False)
        for core, expected in ((ROOT, CHECKED), (self.core, self.core / "tests/config")):
            with self.subTest(core=core):
                result = self.make(core, "check", GRUMPYLAB_CONFIG_DIR=str(elsewhere))
                self.assertEqual(self.variable(result, "CONFIG_DIR"), str(expected), result.stderr)
        # Other goals, the gate's parts alone included, still follow it.
        for goal in ("help", "tf-check", "publication-check"):
            with self.subTest(goal=goal):
                result = self.make(ROOT, goal, GRUMPYLAB_CONFIG_DIR=str(elsewhere))
                self.assertEqual(self.variable(result, "CONFIG_DIR"), str(elsewhere))

    def test_check_next_to_another_goal_is_refused_while_the_variable_is_set(self):
        elsewhere = mark(self.tmp / "elsewhere", example=False)
        result = self.make(ROOT, "check", "help", GRUMPYLAB_CONFIG_DIR=str(elsewhere))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("make check runs alone while GRUMPYLAB_CONFIG_DIR is set", result.stderr)
        # Unset, the two goals may run together: check still uses the checkout's own.
        result = self.make(ROOT, "check", "help")
        self.assertEqual(self.variable(result, "CONFIG_DIR"), str(CHECKED), result.stderr)

    def test_a_core_alone_runs_only_the_goals_that_need_no_configuration(self):
        for goal in ("help", "tf-check", "yaml-lint", "venv"):
            with self.subTest(goal=goal):
                result = self.make(self.core, goal)
                self.assertEqual(self.variable(result, "CONFIG_DIR"), str(self.core / "tests/config"), result.stderr)
        for goal in ("config-validate", "sandbox-list", "base-converge"):
            with self.subTest(goal=goal):
                result = self.make(self.core, goal)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"has no {MARKER}, so it is not a configuration tree", result.stderr)
                self.assertIn("nothing falls back", result.stderr)

    def test_only_a_core_alone_skips_the_configurations_checks(self):
        result = self.make(self.core, "publication-check", "example-names-check")
        self.assertEqual(result.returncode, 0, result.stderr)
        # It gets the test data, an example: tests/test_publication_check.py shows what it then does.
        self.assertIn(f'publication_check.py check --config-dir "{self.core / "tests/config"}"', result.stdout)
        self.assertIn("example-names.yaml skipped in a core without a configuration of its own", result.stdout)
        if not configuration.OWN:
            return  # this checkout is a core alone too: the copy above shows it
        result = self.make(ROOT, "publication-check", "example-names-check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("skipped", result.stdout)
        self.assertIn("example_names.py check metadata/config/private/example-names.yaml", result.stdout)


class CoreDirTests(unittest.TestCase):
    """TF_VAR_core_dir: the core relative to a Terraform root, for the modules' source."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name).resolve()
        self.core = self.tmp / "src/core"
        self.root = self.tmp / "src/config/iac/terraform/environments/private"
        for folder in (self.core / "iac/terraform/modules/proxmox-vm", self.root):
            folder.mkdir(parents=True)

    def test_this_checkouts_root_is_four_levels_up(self):
        root = configuration.path("iac/terraform/environments/private")
        self.assertEqual(core_dir_from(root), os.path.relpath(ROOT, root))
        if configuration.OWN:
            self.assertEqual(core_dir_from(root), "../../../..")

    def test_a_separate_configuration(self):
        relative = core_dir_from(self.root, self.core)
        self.assertEqual(relative, "../../../../../core")
        self.assertTrue((self.root / relative / "iac/terraform/modules/proxmox-vm").is_dir())

    def test_links_are_resolved_in_both_folders(self):
        """Terraform follows the links; the path must be the one it walks."""
        (self.tmp / "links").mkdir()
        (self.tmp / "links/core").symlink_to(self.core)
        (self.tmp / "links/root").symlink_to(self.root)
        relative = core_dir_from(self.tmp / "links/root", self.tmp / "links/core")
        self.assertEqual(relative, "../../../../../core")
        self.assertEqual((self.root / relative).resolve(), self.core)

    def test_a_core_at_or_inside_the_root_is_refused(self):
        for core in (self.root, self.root / "nested"):
            core.mkdir(exist_ok=True)
            with self.subTest(core=core), self.assertRaises(ConfigError) as caught:
                core_dir_from(self.root, core)
            self.assertIn("is not outside the Terraform root", caught.exception.message)

    def test_a_missing_root_is_refused(self):
        with self.assertRaises(ConfigError) as caught:
            core_dir_from(self.tmp / "nowhere", self.core)
        self.assertIn("is not a folder", caught.exception.message)

    def test_the_command(self):
        script = str(ROOT / "scripts/checkout_paths.py")
        root = configuration.path("iac/terraform/environments/agent-sandbox")
        result = subprocess.run([sys.executable, script, "core-dir-from", str(root)],
                                capture_output=True, text=True, check=False)
        self.assertEqual((result.returncode, result.stdout), (0, os.path.relpath(ROOT, root) + "\n"), result.stderr)
        result = subprocess.run([sys.executable, script, "core-dir-from", str(self.tmp / "nowhere")],
                                capture_output=True, text=True, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("is not a folder", result.stderr)



class EnvFileTests(unittest.TestCase):
    """A configuration beside the core keeps its .env in its own checkout."""

    def test_the_env_file_follows_the_configuration(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "config"
            config.mkdir()
            (config / "grumpylab-config.yaml").write_text("example: false\n")
            (config / ".env").write_text("FAKE=1\n")  # a stand-in, never read here
            found = checkout_paths.env_file(ROOT, {"GRUMPYLAB_CONFIG_DIR": str(config)})
            self.assertEqual(found, config / ".env")
            worktree = config / ".claude/worktrees/w"
            worktree.mkdir(parents=True)
            (worktree / "grumpylab-config.yaml").write_text("example: false\n")
            self.assertEqual(checkout_paths.env_file(ROOT, {"GRUMPYLAB_CONFIG_DIR": str(worktree)}), config / ".env")
        self.assertIsNone(checkout_paths.env_file(ROOT, {}))
        self.assertIsNone(checkout_paths.env_file(ROOT, {"GRUMPYLAB_CONFIG_DIR": str(checkout_paths.CORE)}))

    def test_make_uses_it_and_a_callers_file_still_wins(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "config"
            config.mkdir()
            (config / "grumpylab-config.yaml").write_text("example: false\n")
            env = {**os.environ, "GRUMPYLAB_CONFIG_DIR": str(config), "MAKEFLAGS": ""}
            env.pop("GRUMPYLAB_ENV_FILE", None)
            def make_values(extra):
                result = subprocess.run(["make", "-s", "-p", "-n", "help"], cwd=ROOT, env={**env, **extra},
                                        capture_output=True, text=True)
                values = {}
                for line in result.stdout.splitlines():
                    for sep in (" := ", " = "):
                        if sep in line and line.split(sep, 1)[0] in ("OPERATOR_ENV_FILE", "GRUMPYLAB_ENV_FILE"):
                            values.setdefault(line.split(sep, 1)[0], line.split(sep, 1)[1])
                return values
            self.assertEqual(make_values({})["OPERATOR_ENV_FILE"], str(config / ".env"))
            self.assertEqual(make_values({"GRUMPYLAB_ENV_FILE": "/elsewhere/env"})["GRUMPYLAB_ENV_FILE"], "/elsewhere/env")



class BesideKeyPathTests(unittest.TestCase):
    """Relative key paths from .env mean the configuration's checkout when it is beside the core."""

    def setUp(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        self.config = folder / "config"
        self.config.mkdir()
        (self.config / "grumpylab-config.yaml").write_text("example: false\n")
        self.environ = {"GRUMPYLAB_CONFIG_DIR": str(self.config)}

    def test_relative_paths_go_to_the_configuration(self):
        runtime = self.config / "secrets/runtime"
        for value, expected in (("secrets/runtime", runtime), ("secrets/runtime/ansible-automation.key",
                                                                runtime / "ansible-automation.key"),
                                ("keys/other.pub", self.config / "keys/other.pub")):
            with self.subTest(value=value):
                self.assertEqual(checkout_paths.redirect(value, ROOT, self.environ), str(expected))

    def test_absolute_paths_and_one_checkout_stay(self):
        self.assertEqual(checkout_paths.redirect("/abs/key", ROOT, self.environ), "/abs/key")
        # One checkout holding both, outside any worktree: nothing moves.
        alone = self.config.parent / "alone"
        alone.mkdir()
        self.assertEqual(checkout_paths.redirect("secrets/runtime", alone, {}), "secrets/runtime")

    def test_key_file_on_the_command_line(self):
        """make agent-github-key KEY_FILE=...: relative means the configuration's, absolute stays."""
        script = ROOT / "scripts/checkout_paths.py"
        for value, environ, expected in (
                ("secrets/runtime/app.pem", self.environ, self.config / "secrets/runtime/app.pem"),
                ("keys/app.pem", self.environ, self.config / "keys/app.pem"),
                ("/abs/app.pem", self.environ, Path("/abs/app.pem")),
                ("/abs/app.pem", {}, Path("/abs/app.pem"))):
            with self.subTest(value=value, beside=bool(environ)):
                self.assertEqual(checkout_paths.key_path(value, ROOT, environ), str(expected))
                env = {k: v for k, v in os.environ.items() if k != "GRUMPYLAB_CONFIG_DIR"}
                result = subprocess.run([sys.executable, str(script), "key-path", value, str(ROOT)],
                                        env={**env, **environ}, capture_output=True, text=True, check=True)
                self.assertEqual(result.stdout.strip(), str(expected))
        # One checkout holding both: relative to it, as before.
        alone = self.config.parent / "alone"
        alone.mkdir()
        self.assertEqual(checkout_paths.key_path("x/app.pem", alone, {}), str(alone / "x/app.pem"))

    def test_a_recipe_gets_the_configurations_key_folder(self):
        import operator_env
        values = {"GRUMPYLAB_KEY_DIR": "secrets/runtime", "ANSIBLE_PRIVATE_KEY_FILE": "secrets/runtime/a.key"}
        with mock.patch.dict(os.environ, self.environ):
            env = operator_env.recipe_environment(dict(self.environ), values, ROOT, add_secrets=lambda *a: None)
        runtime = self.config / "secrets/runtime"
        self.assertEqual(env["GRUMPYLAB_KEY_DIR"], str(runtime))
        self.assertEqual(env["ANSIBLE_PRIVATE_KEY_FILE"], str(runtime / "a.key"))
        self.assertEqual(env["ANSIBLE_PUBLIC_KEY_FILE"], str(runtime / "ansible-automation.pub"))


if __name__ == "__main__":
    unittest.main()
