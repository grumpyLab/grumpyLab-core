"""The tools read an agent host's fetched set (scripts/agent_secrets.py), with invented values.

The set is written by the role's own fetch script against a stand-in source,
so the names the readers expect are the names the fetch writes. No real set,
no Bitwarden: the test runner points GRUMPYLAB_AGENT_SECRETS at a folder that
can't exist, and each test names its own.
"""

import base64
import contextlib
import datetime as dt
import functools
import grp
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.dont_write_bytecode = True  # no compiled copies next to the role's files

import agent_secrets  # noqa: E402
from agent_secrets import FetchedSet, SetError  # noqa: E402
import checkout_paths  # noqa: E402
import configuration  # noqa: E402  (the configuration the tests are given)
import operator_env  # noqa: E402
import proxmox_config  # noqa: E402
import secrets_runtime  # noqa: E402

TOKEN_KEY = "AGENT_RO_TOKEN_SECRET_NODE01"
KEYS = ["AGENT_RO_SSH_PRIVATE_KEY_B64", "AGENT_RW_SSH_PRIVATE_KEY_B64", TOKEN_KEY, "SANDBOX_TOKEN_SECRET"]
TODAY = dt.date(2026, 6, 1)
MANAGER = {"BWS_ACCESS_TOKEN": "0.invented", "BWS_PROJECT_ID": "00000000-0000-4000-8000-00000000000a",
           "BWS_PROJECT_ID_AGENTS": "00000000-0000-4000-8000-00000000000b"}


def load_fetch():
    path = ROOT / "orchestration/ansible/roles/agent_host/files/grumpylab-agent-secrets"
    loader = importlib.machinery.SourceFileLoader("grumpylab_agent_secrets_writer", str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


fetch_script = load_fetch()


def ssh_key(folder: Path, name: str) -> str:
    path = folder / name
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "test", "-f", str(path)], check=True)
    value = base64.b64encode(path.read_bytes()).decode()
    path.unlink()
    Path(f"{path}.pub").unlink()
    return value


class Never:
    """A Secrets Manager stand-in that must not be asked."""

    def __call__(self, *args, **kwargs):
        raise AssertionError("Secrets Manager was asked although the set holds the key")


@unittest.skipUnless(shutil.which("ssh-keygen"), "needs ssh-keygen")
class SetTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = self.tmp / "run/secrets"
        self.values = {KEYS[0]: ssh_key(self.tmp, "ro"), KEYS[1]: ssh_key(self.tmp, "rw"),
                       TOKEN_KEY: "node-secret-1", "SANDBOX_TOKEN_SECRET": "sandbox-secret-1"}
        self.catalog = self.tmp / "catalog.yaml"
        self.catalog.write_text("keys:\n" + "".join(f"  - {{name: {key}, project: agents}}\n" for key in KEYS)
                                + "  - {name: ELSEWHERE_ONLY, project: main}\n")
        self.settings = {agent_secrets.VARIABLE: str(self.folder)}

    def write_set(self, values=None, keys=None, expires="2099-01-01"):
        """Write the set as the role's fetch script does, against a stand-in source."""
        values = values or self.values
        keys = keys or list(values)
        answer = self.tmp / "answer.json"
        answer.write_text(json.dumps([{"key": key, "value": value} for key, value in values.items()]))
        source = self.tmp / "source"
        source.write_text(f"#!/bin/sh\ncat {answer}\n")
        source.chmod(0o755)
        (self.tmp / "token").write_text("invented-token\n")
        (self.tmp / "expires").write_text(expires + "\n")
        config = {"source": str(source), "project_id": "p", "keys": keys, "token": str(self.tmp / "token"),
                  "dir": str(self.folder), "group": grp.getgrgid(os.getgid()).gr_name}
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fetch_script.refresh(config), 0)

    def fetched(self, today=TODAY):
        return FetchedSet(self.folder, today)

    def fetch(self, names, settings=None, retrieve=None):
        settings = self.settings if settings is None else settings
        return secrets_runtime.fetch(names, settings, catalog=self.catalog, retrieve=retrieve or Never())


class FetchedSetTests(SetTestCase):
    def test_values_come_from_the_set(self):
        self.write_set()
        found, missing = self.fetched().values([TOKEN_KEY, "ELSEWHERE_ONLY"])
        self.assertEqual(found, {TOKEN_KEY: "node-secret-1"})
        self.assertEqual(missing, ["ELSEWHERE_ONLY"])

    def test_a_replaced_set_is_read_at_once(self):
        self.write_set()
        fetched = self.fetched()
        self.write_set({**self.values, TOKEN_KEY: "node-secret-2"})
        self.assertEqual(fetched.values([TOKEN_KEY])[0], {TOKEN_KEY: "node-secret-2"})

    def test_an_expired_set_gives_nothing(self):
        self.write_set(expires="2026-05-31")
        self.assertEqual(self.fetched().values([TOKEN_KEY]), ({}, [TOKEN_KEY]))
        self.assertIn("expired on 2026-05-31", self.fetched().problem())
        self.assertEqual(self.fetched(dt.date(2026, 5, 31)).problem(), "", "valid through its last day")

    def test_no_set_is_no_problem_for_values(self):
        self.assertEqual(self.fetched().values([TOKEN_KEY]), ({}, [TOKEN_KEY]))

    def test_names_that_are_not_keys_are_never_files(self):
        self.write_set()
        self.assertEqual(self.fetched().values(["env", "../secrets-status.json"])[0], {})

    def test_the_location_comes_from_the_settings_then_the_process(self):
        self.assertEqual(FetchedSet.here({agent_secrets.VARIABLE: "/x/set"}).folder, Path("/x/set"))
        # The test runner sets the process's value; settings without one fall back to it.
        self.assertEqual(FetchedSet.here({}).folder, Path(os.environ[agent_secrets.VARIABLE]))
        # podman-compose 1.3 leaves compose.yaml's default unfilled: that means the default.
        unfilled = "${GRUMPYLAB_AGENT_SECRETS:-/run/grumpylab-agent/secrets}"
        self.assertEqual(FetchedSet.here({agent_secrets.VARIABLE: unfilled}).folder, Path(os.environ[agent_secrets.VARIABLE]))


class StatusTests(SetTestCase):
    def test_status_names_keys_and_never_values(self):
        self.write_set()
        lines, usable = agent_secrets.describe(self.fetched())
        text = "\n".join(lines)
        self.assertTrue(usable)
        self.assertIn(TOKEN_KEY, text)
        self.assertIn("agent-ro.key", text)
        self.assertIn("token_expires: 2099-01-01", text)
        for value in self.values.values():
            self.assertNotIn(value, text)
        self.assertNotIn("sandbox-secret-1", text)

    def test_status_of_an_expired_set_is_a_failure(self):
        self.write_set(expires="2026-01-01")
        lines, usable = agent_secrets.describe(self.fetched())
        self.assertFalse(usable)
        self.assertIn("EXPIRED", "\n".join(lines))

    def test_the_command_runs(self):
        self.write_set()
        run = subprocess.run([sys.executable, str(ROOT / "scripts/agent_secrets.py"), "status"],
                             env={**os.environ, agent_secrets.VARIABLE: str(self.folder)},
                             capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("present: yes", run.stdout)
        self.assertNotIn("node-secret-1", run.stdout)
        # A folder that doesn't exist, not the default: an agent host has a real set there.
        run = subprocess.run([sys.executable, str(ROOT / "scripts/agent_secrets.py"), "status"],
                             env={**os.environ, agent_secrets.VARIABLE: str(self.tmp / "absent")},
                             capture_output=True, text=True)
        self.assertEqual(run.returncode, 1)
        self.assertIn("present: no", run.stdout)


class RuntimeOrderTests(SetTestCase):
    """Environment, .env, the fetched set, Secrets Manager."""

    def test_the_set_comes_before_secrets_manager(self):
        self.write_set()
        values = self.fetch([TOKEN_KEY], {**self.settings, **MANAGER})
        self.assertEqual(values, {TOKEN_KEY: "node-secret-1"})

    def test_what_the_set_lacks_comes_from_secrets_manager(self):
        self.write_set()
        asked = []

        def retrieve(wanted, token, projects):
            asked.append(sorted(wanted))
            return {name: "from-manager" for name in wanted}

        values = self.fetch([TOKEN_KEY, "ELSEWHERE_ONLY"], {**self.settings, **MANAGER},
                            retrieve)
        self.assertEqual(values, {TOKEN_KEY: "node-secret-1", "ELSEWHERE_ONLY": "from-manager"})
        self.assertEqual(asked, [["ELSEWHERE_ONLY"]])

    def test_without_a_token_a_missing_key_names_itself_and_the_status_command(self):
        self.write_set()
        with self.assertRaises(secrets_runtime.SecretsUnavailable) as caught:
            self.fetch(["ELSEWHERE_ONLY"])
        self.assertIn("ELSEWHERE_ONLY", str(caught.exception))
        self.assertIn("lacks them", str(caught.exception))
        self.assertIn(agent_secrets.STATUS_COMMAND, str(caught.exception))

    def test_an_expired_set_is_an_error_without_a_token(self):
        self.write_set(expires="2000-01-01")
        with self.assertRaises(secrets_runtime.SecretsUnavailable) as caught:
            self.fetch([TOKEN_KEY])
        self.assertIn("expired on 2000-01-01", str(caught.exception))
        self.assertIn(agent_secrets.STATUS_COMMAND, str(caught.exception))
        self.assertNotIn("node-secret-1", str(caught.exception))

    def test_an_expired_set_falls_to_secrets_manager_with_a_token(self):
        self.write_set(expires="2000-01-01")
        values = self.fetch([TOKEN_KEY], {**self.settings, **MANAGER},
                            lambda wanted, token, projects: {name: "from-manager" for name in wanted})
        self.assertEqual(values, {TOKEN_KEY: "from-manager"})

    def test_without_a_set_nothing_changes(self):
        with self.assertRaises(secrets_runtime.SecretsUnavailable) as caught:
            self.fetch([TOKEN_KEY])
        self.assertIn("BWS_ACCESS_TOKEN is not set either", str(caught.exception))
        self.assertFalse(secrets_runtime.can_fetch(self.settings))

    def test_a_set_alone_is_enough_to_fetch(self):
        self.write_set()
        self.assertTrue(secrets_runtime.can_fetch(self.settings))

    def test_the_environment_wins_over_the_set(self):
        self.write_set()
        identity = proxmox_config.Identity("agent-ro", "agent-ro@pve", "t", TOKEN_KEY)
        fetch = functools.partial(secrets_runtime.fetch, catalog=self.catalog, retrieve=Never())
        self.assertEqual(proxmox_config.token_secret(identity, {**self.settings, TOKEN_KEY: "from-env"},
                                                     fetch=fetch), "from-env")
        self.assertEqual(proxmox_config.token_secret(identity, dict(self.settings), fetch=fetch), "node-secret-1")

    def test_a_make_target_gets_its_declared_keys_from_the_set(self):
        self.write_set()
        environment = {**self.settings, operator_env.DECLARED: "SANDBOX_TOKEN_SECRET"}
        original = secrets_runtime.fetch
        secrets_runtime.fetch = functools.partial(original, catalog=self.catalog, retrieve=Never())
        try:
            operator_env.add_declared_secrets(environment)
        finally:
            secrets_runtime.fetch = original
        self.assertEqual(environment["SANDBOX_TOKEN_SECRET"], "sandbox-secret-1")


class AgentKeysTests(SetTestCase):
    def setUp(self):
        super().setUp()
        self.checkout = self.tmp / "checkout"
        (self.checkout / "secrets/runtime").mkdir(parents=True)

    def keys_dir(self):
        """The configuration's checkout has the keys; without one there is only the set (tests/test_checkout_paths.py)."""
        (self.checkout / checkout_paths.MARKER).write_text("example: false\n")
        return checkout_paths.agent_keys_dir(environ={**self.settings, checkout_paths.CONFIG_VARIABLE: str(self.checkout)}, root=self.checkout)

    def test_without_a_set_the_checkout_keeps_its_folder(self):
        self.assertEqual(self.keys_dir(), self.checkout / "secrets/runtime")

    def test_on_an_agent_host_the_keys_come_from_the_set(self):
        self.write_set()
        folder = self.keys_dir()
        self.assertEqual(folder, self.folder)
        # ssh itself would refuse it here, where the test owns the file: on the host root owns it.
        self.assertTrue((folder / "agent-rw.key").read_bytes().startswith(b"-----BEGIN OPENSSH PRIVATE KEY"))
        self.assertTrue((folder / "agent-ro.key").is_file())

    def test_the_checkouts_own_keys_win(self):
        self.write_set()
        (self.checkout / "secrets/runtime/agent-ro.key").write_text("own\n")
        self.assertEqual(self.keys_dir(), self.checkout / "secrets/runtime")

    def test_an_incomplete_set_names_the_missing_key(self):
        values = {key: value for key, value in self.values.items() if key != KEYS[1]}
        self.write_set(values)
        with self.assertRaises(SetError) as caught:
            self.keys_dir()
        self.assertIn("AGENT_RW_SSH_PRIVATE_KEY_B64", str(caught.exception))
        self.assertIn(agent_secrets.STATUS_COMMAND, str(caught.exception))

    def test_an_expired_set_is_an_error(self):
        self.write_set(expires="2000-01-01")
        with self.assertRaises(SetError) as caught:
            self.keys_dir()
        self.assertIn("expired on 2000-01-01", str(caught.exception))

    def test_the_shell_helper_fails_with_the_message(self):
        self.write_set(expires="2000-01-01")
        # Without GRUMPYLAB_CONFIG_DIR: a configuration given from outside has a key folder of its own,
        # which would be used instead of the fetched set.
        env = {key: value for key, value in os.environ.items() if key != checkout_paths.CONFIG_VARIABLE}
        run = subprocess.run([sys.executable, str(ROOT / "scripts/checkout_paths.py"), "agent-keys-dir",
                              str(self.checkout)], env={**env, **self.settings}, capture_output=True, text=True)
        self.assertEqual(run.returncode, 1)
        self.assertIn("expired", run.stderr)
        self.assertEqual(run.stdout, "")

    def make_keys(self):
        """Make's AGENT_KEY_DIR and AGENT_RW_PUBLIC_KEY_FILE for this checkout, and Make's stderr."""
        run = self.run_make("show-agent-keys")
        self.assertEqual(run.returncode, 0, run.stderr)
        return [Path(word) for word in run.stdout.split()], run.stderr

    def run_make(self, goal):
        show = self.tmp / "show.mk"
        show.write_text("show-agent-keys:\n\t@echo $(AGENT_KEY_DIR) $(AGENT_RW_PUBLIC_KEY_FILE)\nshow-nothing:\n\t@echo nothing\n")
        # The checkout is its own configuration tree, as an installation's private checkout is.
        (self.checkout / "grumpylab-config.yaml").write_text("example: false\n")
        env = {key: value for key, value in os.environ.items() if key not in ("GRUMPYLAB_SECRETS_DIR", "MAKEFLAGS")}
        return subprocess.run(["make", "--no-print-directory", "-s", "-f", str(ROOT / "Makefile"), "-f", str(show),
                              "-C", str(self.checkout), goal],
                             env={**env, **configuration.tested_core(self.checkout),
                                  "GRUMPYLAB_CONFIG_DIR": str(self.checkout), **self.settings},
                             capture_output=True, text=True, check=False)

    def test_make_takes_the_keys_from_the_set_when_the_checkout_has_none(self):
        self.write_set()
        (folder, public), _ = self.make_keys()
        self.assertEqual(folder.resolve(), self.folder.resolve())
        self.assertEqual(public.resolve(), (self.folder / "agent-rw.pub").resolve())
        self.assertTrue(public.is_file())

    def test_make_keeps_the_checkouts_own_keys(self):
        self.write_set()
        own = self.checkout / "secrets/runtime"
        for name in ("agent-ro.key", "agent-rw.key", "agent-rw.key.pub"):
            (own / name).write_text("own\n")
        (folder, public), _ = self.make_keys()
        self.assertEqual(folder.resolve(), own.resolve())
        self.assertEqual(public.resolve(), (own / "agent-rw.key.pub").resolve())

    def test_make_stops_only_what_needs_a_key_for_an_unusable_set(self):
        """It never goes on with an empty folder, which would look like a missing key."""
        self.write_set(expires="2000-01-01")
        for goal, works in (("show-agent-keys", False), ("show-nothing", True)):
            with self.subTest(goal):
                run = self.run_make(goal)
                self.assertEqual(run.returncode == 0, works, run.stderr)
                self.assertEqual("expired" in run.stderr, not works)

    def test_ssh_env_uses_the_set_and_an_explicit_folder_still_wins(self):
        self.write_set()
        env = proxmox_config.ssh_env(dict(self.settings), self.checkout_with_config())
        self.assertEqual(env["GRUMPYLAB_SECRETS_DIR"], str(self.folder))
        env = proxmox_config.ssh_env({**self.settings, "GRUMPYLAB_SECRETS_DIR": "/x"}, self.checkout_with_config())
        self.assertEqual(env["GRUMPYLAB_SECRETS_DIR"], "/x")

    def test_ssh_env_turns_an_unusable_set_into_a_config_error(self):
        self.write_set(expires="2000-01-01")
        with self.assertRaises(proxmox_config.ConfigError):
            proxmox_config.ssh_env(dict(self.settings), self.checkout_with_config())

    def checkout_with_config(self):
        """ssh_env needs a live configuration tree: a copy of this checkout's marker files."""
        (self.checkout / "scripts").mkdir(exist_ok=True)
        (self.checkout / "scripts/checkout_paths.py").write_text("")
        (self.checkout / "metadata/config/private").mkdir(parents=True, exist_ok=True)  # a whole checkout
        return self.checkout


class AnsibleManagedTests(unittest.TestCase):
    def test_ansible_managed_only_in_templates(self):
        """ansible_managed is defined only while a template renders; anywhere else a task stops on it."""
        found = [str(path.relative_to(ROOT)) for path in (ROOT / "orchestration/ansible").rglob("*.yml")
                 if "templates" not in path.parts and "ansible_managed" in path.read_text()]
        self.assertEqual(found, [])


class ComposeTests(unittest.TestCase):
    def test_the_toolbox_mounts_the_sets_folder_read_only(self):
        import yaml

        compose = yaml.safe_load((ROOT / "services/containers/bootstrap/podman-compose/compose.yaml").read_text())
        toolbox = compose["services"]["toolbox"]
        self.assertIn("${GRUMPYLAB_AGENT_SECRETS_ROOT:-./no-agent-secrets}:"
                      "${GRUMPYLAB_AGENT_SECRETS_ROOT:-/run/grumpylab-agent}:ro", toolbox["volumes"])
        self.assertEqual(toolbox["environment"][agent_secrets.VARIABLE],
                         "${GRUMPYLAB_AGENT_SECRETS:-/run/grumpylab-agent/secrets}")
        self.assertTrue((ROOT / "services/containers/bootstrap/podman-compose/no-agent-secrets").is_dir())
        self.assertEqual(agent_secrets.DEFAULT, Path("/run/grumpylab-agent/secrets"))


if __name__ == "__main__":
    unittest.main()
