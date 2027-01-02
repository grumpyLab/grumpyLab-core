"""scripts/env-set against fake .env files in a temporary directory."""
import base64
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock
from uuid import UUID, uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import env_set  # noqa: E402
from operator_env import read_env  # noqa: E402

# The tests' own invented configuration (tests/config), never this installation's.
CONFIG = Path(__file__).resolve().parent / "config"

SECRET = "s3cr3t-token-value-0001"
OTHER = "s3cr3t-token-value-0002"
CATALOG = """keys:
  - AGENT_RO_TOKEN_SECRET_NODE01
  - AGENT_RO_TOKEN_SECRET_NODE02
  - TERRAFORM_TOKEN_SECRET_NODE01
  - INTERNAL_DNS_KEY_SECRET
"""


import configuration  # noqa: E402  (the configuration the tests are given)

# Some targets here reach live systems: run them on a live copy, with fakes only.
def setUpModule():
    configuration.live_copy()


class EnvSetFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.env = self.dir / ".env"
        self.env.write_text("# operator env\nBWS_PROJECT_ID=00000000-0000-0000-0000-000000000000\n"
                            "export OLD_URL='https://a b'\nAGENT_RO_TOKEN_SECRET_NODE01=\n")
        self.env.chmod(0o600)
        self.catalog = self.dir / "catalog.yaml"
        self.catalog.write_text(CATALOG)
        self.tokens = self.dir / "proxmox-tokens"
        self.tokens.mkdir()
        self.out, self.prompts, self.runs = [], [], []
        self.answer, self.asked = "new\n", []
        self.runner_rc = 0

    def tearDown(self):
        self.tmp.cleanup()

    def token(self, node, identity="agent-ro", secret=SECRET, secret_env=None):
        path = self.tokens / f"{node}-{identity}.json"
        path.write_text(json.dumps({"token_id": f"{identity}@pam!grumpylab", "secret": secret,
                                    "secret_env": secret_env or f"AGENT_RO_TOKEN_SECRET_{node.upper()}"}))
        return path

    def runner(self, script, args, child_env):
        self.runs.append((script, args, child_env))
        return self.runner_rc

    def prompt(self, message):
        self.prompts.append(message)
        return "prompted-bws-token"

    def run_env_set(self, *argv, environ=None):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = env_set.main(["--env-file", str(self.env), "--catalog", str(self.catalog),
                                 "--backup-dir", str(self.dir / "backups"), *argv],
                                out=self.out.append, prompt=self.prompt, runner=self.runner,
                                ask=lambda question: self.asked.append(question) or self.answer,
                                environ=environ if environ is not None else {})
        self.err = stderr.getvalue()
        printed = "\n".join(self.out) + self.err
        for value in (SECRET, OTHER, "prompted-bws-token", "https://a b"):
            self.assertNotIn(value, printed)
        return code

    def backups(self):
        return sorted((self.dir / "backups").glob(".env.bak-*"))


class EnvSetTests(EnvSetFixture):
    # ------------------------------------------------------------ from-token

    def test_from_token_sets_the_key_with_a_backup_and_is_idempotent(self):
        self.token("node01")
        self.assertEqual(self.run_env_set("from-token", "--token-dir", str(self.tokens),
                                          "--identity", "agent-ro", "node01"), 0)
        self.assertEqual(read_env(self.env)["AGENT_RO_TOKEN_SECRET_NODE01"], SECRET)
        self.assertEqual(stat.S_IMODE(self.env.stat().st_mode), 0o600)
        [backup] = self.backups()
        self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o600)
        self.assertNotIn(SECRET, backup.read_text())
        self.assertIn("AGENT_RO_TOKEN_SECRET_NODE01: set (from node01-agent-ro.json)", self.out)
        self.assertIn("export OLD_URL='https://a b'\n", self.env.read_text())

        self.out.clear()
        self.assertEqual(self.run_env_set("from-token", "--token-dir", str(self.tokens),
                                          "--identity", "agent-ro", "node01"), 0)
        self.assertIn("AGENT_RO_TOKEN_SECRET_NODE01: unchanged (from node01-agent-ro.json)", self.out)
        self.assertIn(".env unchanged", self.out)
        self.assertEqual(len(self.backups()), 1)

    def test_from_token_appends_a_new_key_and_replaces_a_different_value(self):
        self.token("node02")
        self.run_env_set("from-token", "--file", str(self.tokens / "node02-agent-ro.json"))
        self.assertEqual(read_env(self.env)["AGENT_RO_TOKEN_SECRET_NODE02"], SECRET)
        self.token("node02", secret=OTHER)
        self.out.clear()
        self.run_env_set("from-token", "--file", str(self.tokens / "node02-agent-ro.json"))
        self.assertEqual(read_env(self.env)["AGENT_RO_TOKEN_SECRET_NODE02"], OTHER)
        self.assertIn("replaced (the value differed)", self.out[0])

    def test_from_token_reports_missing_files_and_refuses_unknown_keys(self):
        self.token("node01", secret_env="NOT_IN_CATALOG")
        code = self.run_env_set("from-token", "--token-dir", str(self.tokens), "--identity", "agent-ro",
                                "node01", "node02")
        self.assertEqual(code, 1)
        self.assertTrue(any("NOT_IN_CATALOG is not a Secrets Manager catalog key" in line for line in self.out))
        self.assertIn("node02-agent-ro.json: no token file (already stored, or not created yet)", self.out)
        self.assertEqual(self.backups(), [])
        self.assertEqual(self.runs, [])

    def test_from_token_push_uses_the_fresh_env_and_deletes_files_only_after_success(self):
        path = self.token("node01")
        stale = {"AGENT_RO_TOKEN_SECRET_NODE01": "stale-from-make", "PATH": "/bin"}
        self.runner_rc = 1
        self.assertEqual(self.run_env_set("from-token", "--token-dir", str(self.tokens), "--identity",
                                          "agent-ro", "node01", "--push", "--delete-files", environ=stale), 1)
        self.assertTrue(path.exists())
        script, args, child = self.runs[0]
        self.assertEqual(script, "push-secrets-manager.py")
        self.assertEqual(args[-2:], ["--only", "AGENT_RO_TOKEN_SECRET_NODE01"])
        self.assertNotIn("AGENT_RO_TOKEN_SECRET_NODE01", child)
        self.assertNotIn("BWS_ACCESS_TOKEN", child)
        self.assertEqual(self.prompts, [])

        self.runner_rc = 0
        self.assertEqual(self.run_env_set("from-token", "--token-dir", str(self.tokens), "--identity",
                                          "agent-ro", "node01", "--push", "--delete-files"), 0)
        self.assertFalse(path.exists())
        self.assertIn("node01-agent-ro.json: deleted", self.out)

    def test_from_token_push_fails_when_none_of_the_files_is_there(self):
        words = ["from-token", "--token-dir", str(self.tokens), "--identity", "agent-ro", "node01", "node02"]
        self.assertEqual((self.run_env_set(*words), self.run_env_set(*words, "--push"), self.runs), (0, 1, []))
        self.assertIn(f"Nothing was pushed: none of the token files is there, in {self.tokens}", self.out)
        self.token("node02")
        self.assertEqual((self.run_env_set(*words, "--push"), len(self.runs)), (0, 1))

    def test_documented_agent_ro_command_matches_the_role_and_config(self):
        # docs/runbooks/manage-secrets.md and the decision D hand-off use this exact command.
        args = env_set.parse_args("from-token --identity agent-ro node01 node02 node03 "
                                  "--push --delete-files".split())
        self.assertTrue(args.push and args.delete_files)
        self.assertEqual([p.name for p in env_set.token_files(args)],
                         [f"node0{n}-agent-ro.json" for n in (1, 2, 3)])
        import yaml
        access = yaml.safe_load((CONFIG / "metadata/config/private/proxmox-access.yaml").read_text())
        catalog = env_set.catalog_keys(CONFIG / "metadata/config/shared/secrets-manager-catalog.yaml")
        for node in ("node01", "node02", "node03"):
            self.assertIn(access["pve_access_targets"][node]["identities"]["agent-ro"]["secret_env"], catalog)
        role = (env_set.ROOT / "orchestration/ansible/roles/proxmox_access/tasks/main.yml").read_text()
        self.assertIn("{{ proxmox_access_target_name }}-{{ item.item.name }}.json", role)
        self.assertIn("'secret': (item.stdout | from_json).value", role)

    def test_delete_files_needs_push(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            env_set.main(["--env-file", str(self.env), "from-token", "--identity", "agent-ro", "node01",
                          "--delete-files"])

    def test_dry_run_writes_and_pushes_nothing(self):
        path = self.token("node01")
        before = self.env.read_text()
        self.assertEqual(self.run_env_set("--dry-run", "from-token", "--token-dir", str(self.tokens),
                                          "--identity", "agent-ro", "node01", "--push", "--delete-files"), 0)
        self.assertEqual(self.env.read_text(), before)
        self.assertEqual((self.backups(), self.runs), ([], []))
        self.assertTrue(path.exists())

    # ------------------------------------------------------------ rename

    def test_rename_keeps_the_line_form_and_is_idempotent(self):
        self.assertEqual(self.run_env_set("rename", "OLD_URL=PROXMOX_API_URL_NODE01"), 0)
        text = self.env.read_text()
        self.assertIn("export PROXMOX_API_URL_NODE01='https://a b'\n", text)
        self.assertNotIn("OLD_URL", text)
        self.assertEqual(len(self.backups()), 1)
        self.out.clear()
        self.assertEqual(self.run_env_set("rename", "OLD_URL=PROXMOX_API_URL_NODE01"), 0)
        self.assertIn("PROXMOX_API_URL_NODE01: already renamed", self.out)
        self.assertEqual(len(self.backups()), 1)

    def test_rename_from_a_map_with_keep_old_then_collapse(self):
        mapping = self.dir / "map.yaml"
        mapping.write_text("OLD_URL: PROXMOX_API_URL_NODE01\nNEVER_SET: SOMETHING_NEW\n")
        self.run_env_set("rename", "--map", str(mapping), "--keep-old")
        values = read_env(self.env)
        self.assertEqual(values["OLD_URL"], values["PROXMOX_API_URL_NODE01"])
        self.assertIn("SOMETHING_NEW: absent, nothing to rename", self.out)
        self.out.clear()
        self.run_env_set("rename", "--map", str(mapping))
        self.assertIn("PROXMOX_API_URL_NODE01: removed OLD_URL (same value as PROXMOX_API_URL_NODE01)",
                      self.out)
        self.assertNotIn("OLD_URL", read_env(self.env))

    def test_rename_with_conflicting_values_writes_nothing(self):
        self.env.write_text(self.env.read_text() + f"PROXMOX_API_URL_NODE01={OTHER}\n")
        before = self.env.read_text()
        self.assertEqual(self.run_env_set("rename", "OLD_URL=PROXMOX_API_URL_NODE01"), 1)
        self.assertIn("different values", self.err)
        self.assertEqual(self.env.read_text(), before)
        self.assertEqual(self.backups(), [])

    def test_rename_refuses_bad_maps(self):
        for pair in ("OLD_URL", "OLD_URL=OLD_URL", "bad-name=NEW"):
            self.assertEqual(self.run_env_set("rename", pair), 1, pair)
        self.assertEqual(self.run_env_set("rename", "OLD_URL=A", "BWS_PROJECT_ID=A"), 1)

    # ------------------------------------------------------------ fill and push

    def test_the_backup_is_kept_in_the_key_folder_not_beside_env(self):
        self.env.write_text(self.env.read_text() + "RETIRED=x\n")
        self.assertEqual(self.run_env_set("remove", "RETIRED"), 0)
        self.assertEqual(sorted(self.dir.glob(".env.bak-*")), [])
        [backup] = self.backups()
        self.assertEqual(stat.S_IMODE(backup.parent.stat().st_mode), 0o700)
        self.assertEqual(env_set.parse_args(["remove", "X"]).backup_dir.name, "env-backups")
        self.assertEqual(env_set.parse_args(["remove", "X"]).backup_dir.parent, env_set.secrets_dir(env_set.ROOT))

    def test_remove_drops_retired_keys_with_a_backup_and_is_idempotent(self):
        before = self.env.read_text()
        self.env.write_text(before + f"ANSIBLE_PRIVATE_KEY='{SECRET}'\nexport TF_VAR_proxmox_api_token_id={OTHER}\n"
                            "ANSIBLE_PRIVATE_KEY_B64=kept\n")
        keys = ("ANSIBLE_PRIVATE_KEY", "TF_VAR_proxmox_api_token_id", "TF_VAR_proxmox_api_url")
        self.assertEqual(self.run_env_set("remove", *keys), 0)
        self.assertEqual(self.env.read_text(), before + "ANSIBLE_PRIVATE_KEY_B64=kept\n")
        self.assertIn("ANSIBLE_PRIVATE_KEY: removed", self.out)
        self.assertIn("TF_VAR_proxmox_api_url: absent, nothing to remove", self.out)
        [backup] = self.backups()
        self.assertIn(SECRET, backup.read_text())
        self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o600)
        self.assertEqual(self.run_env_set("remove", *keys), 0)
        self.assertEqual(len(self.backups()), 1)

    def test_remove_refuses_keys_still_in_use_and_changes_nothing(self):
        self.env.write_text(self.env.read_text() + "RETIRED=x\n")
        before = self.env.read_text()
        for key in ("AGENT_RO_TOKEN_SECRET_NODE01", "ANSIBLE_PRIVATE_KEY_B64", "BWS_ACCESS_TOKEN",
                    "BWS_PROJECT_ID_AGENTS"):
            self.assertEqual(self.run_env_set("remove", "RETIRED", key), 1)
            self.assertIn(f"not removed: {key}", self.err)
        self.assertEqual(self.run_env_set("remove", f"RETIRED={SECRET}"), 1)
        self.assertEqual(self.run_env_set("--dry-run", "remove", "RETIRED"), 0)
        self.assertEqual(self.env.read_text(), before)
        self.assertEqual(self.backups(), [])

    def test_fill_asks_only_for_missing_keys(self):
        self.env.write_text(self.env.read_text() + f"TERRAFORM_TOKEN_SECRET_NODE01={SECRET}\n")

        def fake_fill(script, args, child_env):
            self.runs.append((script, args, child_env))
            with self.env.open("a") as stream:
                stream.write(f"AGENT_RO_TOKEN_SECRET_NODE02={OTHER}\n")
            return 0

        self.runner = fake_fill
        code = self.run_env_set("fill", "AGENT_RO_TOKEN_SECRET_NODE02", "TERRAFORM_TOKEN_SECRET_NODE01",
                                environ={"AGENT_RO_TOKEN_SECRET_NODE02": "stale"})
        self.assertEqual(code, 0)
        script, args, child = self.runs[0]
        self.assertEqual(script, "secrets-manager-env.py")
        self.assertIn("--write-env", args)
        self.assertEqual([a for a in args if a.isupper()], ["AGENT_RO_TOKEN_SECRET_NODE02"])
        self.assertNotIn("AGENT_RO_TOKEN_SECRET_NODE02", child)
        self.assertIn("TERRAFORM_TOKEN_SECRET_NODE01: present, left alone", self.out)
        self.assertIn("AGENT_RO_TOKEN_SECRET_NODE02: filled", self.out)
        self.assertEqual(len(self.backups()), 1)

    def test_fill_with_nothing_missing_does_nothing(self):
        self.env.write_text(self.env.read_text() + f"TERRAFORM_TOKEN_SECRET_NODE01={SECRET}\n")
        self.assertEqual(self.run_env_set("fill", "TERRAFORM_TOKEN_SECRET_NODE01"), 0)
        self.assertEqual((self.runs, self.prompts, self.backups()), ([], [], []))

    def test_push_never_passes_the_stored_token_on(self):
        self.env.write_text(self.env.read_text() + "BWS_ACCESS_TOKEN=stored-read-token\n")
        self.run_env_set("push", "AGENT_RO_TOKEN_SECRET_NODE01", "--force",
                         environ={"BWS_ACCESS_TOKEN": "from-environment"})
        self.assertEqual(self.prompts, [])
        script, args, child = self.runs[0]
        self.assertEqual(script, "push-secrets-manager.py")
        self.assertEqual(args[-3:], ["--only", "AGENT_RO_TOKEN_SECRET_NODE01", "--force"])
        self.assertNotIn("BWS_ACCESS_TOKEN", child)

    # ------------------------------------------------------------ read-token

    def test_read_token_is_tested_then_stored_with_a_backup(self):
        self.env.write_text(self.env.read_text() + "BWS_ACCESS_TOKEN=old-read-token\n")
        self.assertEqual(self.run_env_set("read-token", environ={"BWS_ACCESS_TOKEN": "from-make"}), 0)
        [(script, args, child)] = self.runs
        self.assertEqual(script, "secrets-manager-env.py")
        self.assertEqual(args[-1], "--check")
        self.assertEqual(child["BWS_ACCESS_TOKEN"], "prompted-bws-token")
        self.assertEqual(read_env(self.env)["BWS_ACCESS_TOKEN"], "prompted-bws-token")
        self.assertEqual(stat.S_IMODE(self.env.stat().st_mode), 0o600)
        [backup] = self.backups()
        self.assertEqual(read_env(backup)["BWS_ACCESS_TOKEN"], "old-read-token")
        self.assertIn("BWS_ACCESS_TOKEN: replaced (the value differed)", self.out)
        self.assertIn("revoke the old token", self.out[-1])
        # The toolbox keeps no copy (scripts/operator_env.py reads the file for each recipe line).
        self.assertNotIn("recreate", self.out[-1])
        self.assertNotIn("old-read-token", "\n".join(self.out) + self.err)

    def test_read_token_says_replaced_only_once_it_is_written(self):
        self.env.write_text(self.env.read_text() + "BWS_ACCESS_TOKEN=old-read-token\n")
        with mock.patch.object(env_set, "atomic_write", side_effect=OSError("disk full")):
            self.assertEqual(self.run_env_set("read-token"), 1)
        self.assertNotIn("replaced", "\n".join(self.out))

    def test_read_token_that_cannot_fetch_changes_nothing(self):
        before = self.env.read_text()
        self.runner_rc = 1
        self.assertEqual(self.run_env_set("read-token"), 1)
        self.assertEqual((self.env.read_text(), self.backups()), (before, []))
        self.assertIn("could not fetch every catalog key: .env unchanged", self.out[-1])

    def test_read_token_refuses_an_empty_answer_and_skips_the_stored_one(self):
        before = self.env.read_text()
        self.prompt = lambda message: ""
        self.assertEqual(self.run_env_set("read-token"), 1)
        self.assertIn("no token given", self.err)
        self.env.write_text(before + "BWS_ACCESS_TOKEN=prompted-bws-token\n")
        self.prompt = EnvSetFixture.prompt.__get__(self)
        self.assertEqual(self.run_env_set("read-token"), 0)
        self.assertIn("BWS_ACCESS_TOKEN: unchanged (this token is already stored)", self.out)
        self.assertEqual((self.runs, self.backups()), ([], []))

    def test_read_token_dry_run_asks_and_writes_nothing(self):
        before = self.env.read_text()
        self.assertEqual(self.run_env_set("--dry-run", "read-token"), 0)
        self.assertEqual((self.prompts, self.runs, self.backups(), self.env.read_text()), ([], [], [], before))

    def test_push_refuses_unknown_keys(self):
        self.assertEqual(self.run_env_set("push", "OLD_URL"), 1)
        self.assertIn("not Secrets Manager catalog keys: OLD_URL", self.err)
        self.assertEqual(self.runs, [])

    # ------------------------------------------------------------ agent-keys

    def agent_keys(self, action, *listed, rc=0, dry_run=False):
        """Run agent-keys with the public files in `listed` named in the repository, and check that no private key shows."""
        self.out.clear()
        self.runs.clear()
        self.runner_rc = rc
        keys = self.dir / "keys"
        lines = ["agent_access_public_keys:"]
        for user in ("agent-ro", "agent-rw"):
            lines.append(f"  {user}:")
            lines += [f"    - key: {(keys / f'{user}.key{suffix}.pub').read_text().strip()}" for suffix in listed]
        config = self.dir / "agent-access.yaml"
        if listed:
            config.write_text("\n".join(lines) + "\n")
        code = self.run_env_set(*(["--dry-run"] if dry_run else []), "agent-keys", action,
                                "--key-dir", str(keys), "--agent-access", str(config))
        seen = "\n".join(self.out) + self.err + repr([run[:2] for run in self.runs])
        self.assertNotIn("PRIVATE KEY-", seen)
        for path in keys.iterdir():
            if path.suffix != ".pub":
                self.assertNotIn(base64.b64encode(path.read_bytes()).decode()[40:80], seen)
        return code

    def agent_key_dir(self):
        self.catalog.write_text(CATALOG + "  - AGENT_RO_SSH_PRIVATE_KEY_B64\n  - AGENT_RW_SSH_PRIVATE_KEY_B64\n")
        keys = self.dir / "keys"
        keys.mkdir(mode=0o700)
        for user in ("agent-ro", "agent-rw"):
            (keys / f"{user}.key").write_text(f"old private {user} " + "o" * 60)
            (keys / f"{user}.key.pub").write_text(f"ssh-ed25519 OLD{user[-2:]} {user}@grumpylab\n")
        return keys

    def test_agent_keys_new_creates_pairs_beside_the_current_ones(self):
        keys, before = self.agent_key_dir(), self.env.read_text()
        self.assertEqual(self.agent_keys("new", "", dry_run=True), 0)
        self.assertEqual(len(list(keys.iterdir())), 4)
        self.assertEqual(self.agent_keys("new", ""), 0)
        new = keys / "agent-ro.key.new"
        self.assertEqual(stat.S_IMODE(new.stat().st_mode), 0o600)
        public = (keys / "agent-ro.key.new.pub").read_text().strip()
        self.assertTrue(public.startswith("ssh-ed25519 ") and public.endswith(" agent-ro@grumpylab"))
        self.assertIn(f"  public: {public}", self.out)
        content = new.read_text()
        self.assertEqual(self.agent_keys("new", ""), 0)
        self.assertEqual(new.read_text(), content)
        self.assertEqual((self.env.read_text(), self.runs), (before, []))

    def test_agent_keys_switch_and_back(self):
        keys = self.agent_key_dir()
        self.agent_keys("new", "")
        new, old = (keys / "agent-rw.key.new").read_text(), (keys / "agent-rw.key").read_text()
        before = {path.name: path.read_text() for path in keys.iterdir()}
        # Not in the repository yet, so no host accepts them.
        self.assertEqual(self.agent_keys("switch", ""), 1)
        self.assertIn("agent-ro.key.new: not in agent_access_public_keys", self.err)
        self.assertEqual(self.agent_keys("switch", "", ".new", dry_run=True), 0)
        self.assertEqual({path.name: path.read_text() for path in keys.iterdir()}, before)
        self.assertEqual(self.backups(), [])

        # A failed push leaves the keys in use, and a re-run pushes them.
        self.assertEqual(self.agent_keys("switch", "", ".new", rc=1), 1)
        self.assertEqual(self.agent_keys("switch"), 0)
        self.assertEqual((keys / "agent-rw.key").read_text(), new)
        self.assertEqual((keys / "agent-rw.key.old").read_text(), old)
        values = read_env(self.env)
        self.assertEqual(base64.b64decode(values["AGENT_RW_SSH_PRIVATE_KEY_B64"]).decode(), new)
        self.assertEqual(values["AGENT_RW_SSH_PUBLIC_KEY"], (keys / "agent-rw.key.pub").read_text().strip())
        [(script, args, _)] = self.runs
        self.assertEqual(script, "push-secrets-manager.py")
        self.assertEqual(args[-5:], ["--only", "AGENT_RO_SSH_PRIVATE_KEY_B64", "--only", "AGENT_RW_SSH_PRIVATE_KEY_B64", "--force"])

        self.assertEqual(self.agent_keys("back"), 0)
        self.assertEqual({path.name: path.read_text() for path in keys.iterdir()}, before)
        self.assertEqual(base64.b64decode(read_env(self.env)["AGENT_RW_SSH_PRIVATE_KEY_B64"]).decode(), old)

    def test_agent_keys_are_not_put_in_use_with_a_core_that_may_not_push_them(self):
        keys = self.agent_key_dir()
        self.agent_keys("new", "")
        before, env = {path.name: path.read_text() for path in keys.iterdir()}, self.env.read_text()
        with mock.patch.object(env_set, "require_core_commit", side_effect=env_set.EnvSetError("another core")):
            self.assertEqual(self.agent_keys("switch", "", ".new", dry_run=True), 0)
            self.assertEqual(self.agent_keys("switch", "", ".new"), 1)
        self.assertIn("another core", self.err)
        self.assertEqual(({path.name: path.read_text() for path in keys.iterdir()}, self.env.read_text(), self.runs), (before, env, []))

    def test_never_creates_an_env_file(self):
        self.env.unlink()
        self.assertEqual(self.run_env_set("rename", "A=B"), 1)
        self.assertFalse(self.env.exists())


class FakeSecretsManager:
    """Two projects in memory: the parts of the SDK client that the helpers use."""

    def __init__(self, projects):
        self.projects_, self.items, self.logins = projects, [], []
        self.only_for_write = []  # projects that the read token can't see
        self.revoked = []  # tokens that are refused at the login

    def add(self, key, value, project):
        self.items.append(SimpleNamespace(id=uuid4(), key=key, value=value, note="", project_ids=[project]))

    def where(self):
        return sorted((item.key, item.value, item.project_ids[0]) for item in self.items)

    def auth(self):
        return self

    projects = secrets = auth

    def login_access_token(self, token):
        self.logins.append(token)
        return SimpleNamespace(success=token not in self.revoked, data=None)

    def get(self, identifier):
        if identifier in map(str, self.projects_):
            return SimpleNamespace(success=True, data=SimpleNamespace(organization_id=UUID(int=9)))
        return SimpleNamespace(success=True, data=next(item for item in self.items if str(item.id) == identifier))

    def list(self, _organization):
        return SimpleNamespace(success=True, data=SimpleNamespace(data=[
            item for item in self.items
            if self.logins[-1:] == ["typed-write"] or item.project_ids[0] not in self.only_for_write]))

    def create(self, _organization, key, value, _note, projects):
        self.add(key, value, projects[0])
        return SimpleNamespace(success=True, data=None)

    def update(self, _organization, identifier, _key, value, _note, _projects):
        self.get(identifier).data.value = value
        return SimpleNamespace(success=True, data=None)


class TwoProjectTests(EnvSetFixture):
    """fill, push and from-token --push through the real helpers, against two fake projects."""

    KEY = "AGENT_RO_TOKEN_SECRET_NODE01"
    PLAIN = "TERRAFORM_TOKEN_SECRET_NODE01"
    MAIN, AGENTS = UUID(int=1), UUID(int=2)

    def setUp(self):
        super().setUp()
        self.catalog.write_text(f"keys: [{{name: {self.KEY}, project: agents}}, {self.PLAIN}]\n")
        self.env.write_text(f"BWS_PROJECT_ID={self.MAIN}\nBWS_PROJECT_ID_AGENTS={self.AGENTS}\n")
        self.bws = FakeSecretsManager([self.MAIN, self.AGENTS])
        self.terminal, self.typed = True, []

    def runner(self, script, args, child_env):
        path = env_set.ROOT / "scripts" / script
        spec = importlib.util.spec_from_file_location(path.stem.replace("-", "_"), path)
        helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)
        sdk = SimpleNamespace(BitwardenClient=lambda _settings: self.bws, DeviceType=SimpleNamespace(SDK="SDK"),
                              client_settings_from_dict=lambda values: values)
        terminal = SimpleNamespace(isatty=lambda: self.terminal)
        with mock.patch.object(sys, "argv", [script, *args]), mock.patch.dict(os.environ, {**configuration.child_env(), **child_env}, clear=True), \
             mock.patch.dict(sys.modules, {"bitwarden_sdk": sdk}), contextlib.redirect_stdout(sys.stderr), \
             mock.patch.object(sys, "stdin", terminal), \
             mock.patch("getpass.getpass", side_effect=lambda message: self.typed.append(message) or "typed-write"):
            return helper.main()

    def test_from_token_push_creates_the_key_in_its_own_project(self):
        path = self.token("node01")
        self.assertEqual(self.run_env_set("from-token", "--file", str(path), "--push", "--delete-files"), 0)
        self.assertEqual(self.bws.where(), [(self.KEY, SECRET, self.AGENTS)])
        self.assertFalse(path.exists())

    def test_from_token_push_keeps_the_file_when_the_other_project_has_the_key(self):
        self.bws.add(self.KEY, OTHER, self.MAIN)
        path = self.token("node01")
        self.assertEqual(self.run_env_set("from-token", "--file", str(path), "--push", "--delete-files"), 1)
        self.assertEqual(self.bws.where(), [(self.KEY, OTHER, self.MAIN)])
        self.assertTrue(path.exists())
        self.assertIn("move it in Bitwarden first", self.err)

    def test_push_follows_the_catalog_for_each_key(self):
        self.env.write_text(self.env.read_text() + f"{self.KEY}={SECRET}\n{self.PLAIN}={OTHER}\n")
        self.assertEqual(self.run_env_set("push", self.KEY, self.PLAIN), 0)
        self.assertEqual(self.bws.where(), [(self.KEY, SECRET, self.AGENTS), (self.PLAIN, OTHER, self.MAIN)])

    def test_every_push_logs_in_with_the_typed_write_token(self):
        self.env.write_text(self.env.read_text() + f"BWS_ACCESS_TOKEN=stored-read\n{self.PLAIN}={OTHER}\n")
        self.assertEqual(self.run_env_set("push", self.PLAIN, environ={"BWS_ACCESS_TOKEN": "injected-read"}), 0)
        self.assertEqual(self.bws.logins, ["typed-write"])
        self.assertEqual(len(self.typed), 1)
        self.assertIn("write token", self.typed[0])
        self.assertEqual(self.bws.where(), [(self.PLAIN, OTHER, self.MAIN)])

    def test_a_push_without_a_terminal_writes_nothing(self):
        self.env.write_text(self.env.read_text() + f"BWS_ACCESS_TOKEN=stored-read\n{self.PLAIN}={OTHER}\n")
        self.terminal = False
        self.assertEqual(self.run_env_set("push", self.PLAIN), 1)
        self.assertIn("run it in a terminal", self.err)
        self.assertEqual((self.bws.logins, self.bws.items, self.typed), ([], [], []))

    def test_read_token_is_stored_only_if_it_fetches_every_key(self):
        self.env.write_text(self.env.read_text() + "BWS_ACCESS_TOKEN=old-read\n")
        self.bws.add(self.KEY, SECRET, self.AGENTS)
        before = self.env.read_text()
        self.assertEqual(self.run_env_set("read-token"), 1)  # PLAIN is missing
        self.assertEqual((self.env.read_text(), self.backups()), (before, []))
        self.bws.add(self.PLAIN, OTHER, self.MAIN)
        self.assertEqual(self.run_env_set("read-token"), 0)
        self.assertEqual(self.bws.logins, ["prompted-bws-token", "prompted-bws-token"])
        self.assertEqual(read_env(self.env)["BWS_ACCESS_TOKEN"], "prompted-bws-token")
        self.assertEqual(len(self.backups()), 1)
        self.assertEqual(self.typed, [])

    def check(self):
        """(exit code, what it says) of the unattended look at every key, with what .env holds."""
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            code = self.runner("secrets-manager-env.py", ["--env-file", str(self.env), "--catalog", str(self.catalog), "--check"], {})
        return code, said.getvalue()

    def test_from_a_revoked_token_to_a_new_one(self):
        """Rotation and recovery: the old token is refused by name, a refused new one changes nothing, and a good one works at once."""
        self.bws.add(self.KEY, SECRET, self.AGENTS)
        self.bws.add(self.PLAIN, OTHER, self.MAIN)
        settings = self.env.read_text()
        self.env.write_text(settings + "BWS_ACCESS_TOKEN=old-read\n")
        self.assertEqual(self.check()[0], 0)
        self.bws.revoked = ["old-read", "prompted-bws-token"]
        for stored in ("BWS_ACCESS_TOKEN=old-read\n", ""):  # the last one: a new workstation, with the projects' IDs alone
            with self.subTest(stored=stored):
                self.bws.revoked = ["old-read", "prompted-bws-token"]
                self.env.write_text(settings + stored)
                code, said = self.check()
                self.assertEqual(code, 1)
                self.assertIn("BWS_ACCESS_TOKEN", said)
                self.assertEqual("expired or was revoked" in said, bool(stored))
                self.assertNotIn("old-read", said)
                self.assertEqual(self.run_env_set("read-token"), 1)
                self.assertEqual(self.env.read_text(), settings + stored)
                self.bws.revoked = ["old-read"]
                self.assertEqual(self.run_env_set("read-token"), 0)
                self.assertEqual(self.check()[0], 0)
                self.assertEqual(self.bws.logins[-1], "prompted-bws-token")

    def test_fill_finds_keys_in_either_project(self):
        settings = self.env.read_text()
        for project, warned in ((self.AGENTS, False), (self.MAIN, True)):
            with self.subTest(project=project):
                self.env.write_text(settings)
                self.bws.items.clear()
                self.bws.add(self.KEY, SECRET, project)
                self.bws.add(self.PLAIN, OTHER, self.MAIN)
                self.assertEqual(self.run_env_set("fill", "--all"), 0)
                values = read_env(self.env)
                self.assertEqual((values[self.KEY], values[self.PLAIN]), (SECRET, OTHER))
                self.assertEqual(f"Warning: {self.KEY} is in the main project" in self.err, warned)


class AnsibleKeyTests(EnvSetFixture):
    """ansible-key makes the login key once, and never when one may exist. Real helpers, fake Bitwarden."""

    PRIVATE, PUBLIC, TF = "ANSIBLE_PRIVATE_KEY_B64", "ANSIBLE_PUBLIC_KEY", "TF_VAR_ssh_public_key"
    MAIN, AGENTS, UNNAMED = UUID(int=1), UUID(int=2), UUID(int=3)
    runner = TwoProjectTests.runner

    def setUp(self):
        super().setUp()
        self.catalog.write_text(f"keys: [{self.PRIVATE}, {self.PUBLIC}]\n")
        self.env.write_text(f"BWS_PROJECT_ID={self.MAIN}\nBWS_ACCESS_TOKEN=stored-read\n")
        self.bws = FakeSecretsManager([self.MAIN, self.AGENTS])
        self.terminal, self.typed = True, []
        sdk = SimpleNamespace(BitwardenClient=lambda _settings: self.bws, DeviceType=SimpleNamespace(SDK="SDK"),
                              client_settings_from_dict=lambda values: values)
        # Not mock.patch.dict: it would also drop every module that is first imported meanwhile, such as
        # yaml, and the next test module in this process would get a second, broken copy.
        real = sys.modules.get("bitwarden_sdk")
        sys.modules["bitwarden_sdk"] = sdk
        self.addCleanup(lambda: sys.modules.pop("bitwarden_sdk") if real is None
                        else sys.modules.__setitem__("bitwarden_sdk", real))
        self.keys = self.dir / "keys"
        self.keys.mkdir(mode=0o700)
        self.new = self.keys / "ansible-automation.key.new"
        self.key, self.public = self.keys / "ansible-automation.key", self.keys / "ansible-automation.pub"

    def other(self, name="other"):
        """Another key pair, as (private in base64, public line)."""
        path = self.dir / name
        if not path.exists():
            env_set.login_key.ssh_keygen("-q", "-t", "ed25519", "-N", "", "-C", "old", "-f", str(path))
        return base64.b64encode(path.read_bytes()).decode(), path.with_name(path.name + ".pub").read_text().strip()

    def make(self, *options, environ=None, key_dir=True):
        self.out.clear()
        before = self.env.read_text()
        code = self.run_env_set(*options, "ansible-key", *(["--key-dir", str(self.keys)] if key_dir else []), environ=environ)
        self.assertEqual(self.env.read_text(), before)  # .env never gets the key
        self.shown = "\n".join(self.out) + self.err
        self.assertNotIn("PRIVATE KEY", self.shown)
        self.assertNotIn("--force", self.shown)
        for path in (self.key, self.new, self.dir / "other"):
            if path.exists():
                self.assertNotIn(base64.b64encode(path.read_bytes()).decode()[:60], self.shown)
        return code

    def stored(self, name):
        return [value for key, value, _ in self.bws.where() if key == name]

    def nothing_made(self, code, text, **options):
        before = self.bws.where()
        self.assertEqual(self.make(**options), code, self.shown if hasattr(self, "shown") else "")
        self.assertIn(text, self.shown)
        self.assertFalse(self.key.exists())
        self.assertFalse(self.new.exists())
        self.assertEqual(self.bws.where(), before)
        self.assertEqual(self.typed, [])

    def test_it_makes_one_and_pushes_both_halves(self):
        self.assertEqual(self.make(), 0, self.err)
        self.assertEqual(stat.S_IMODE(self.key.stat().st_mode), 0o600)
        self.assertEqual(base64.b64decode(self.stored(self.PRIVATE)[0]), self.key.read_bytes())
        self.assertEqual(self.stored(self.PUBLIC), [self.public.read_text().strip()])
        self.assertEqual(sorted(path.name for path in self.keys.iterdir()), [self.key.name, self.public.name])
        # A second run finds both halves and asks for no write token.
        self.typed.clear()
        self.assertEqual(self.make(), 0, self.err)
        self.assertIn("stored already (main)", self.shown)
        self.assertEqual((self.typed, len(self.bws.items)), ([], 2))

    def test_a_failed_push_is_made_up_for_by_the_next_run(self):
        self.terminal = False
        self.assertEqual(self.make(), 1)
        self.assertIn("Not everything is stored. The key is in the key folder as ansible-automation.key.new, and nothing uses it", self.shown)
        self.assertFalse(self.key.exists() or self.public.exists())  # Ansible can't pick up a key that isn't stored
        made = self.new.read_bytes()
        self.terminal = True
        self.asked.clear()
        self.assertEqual(self.make(), 0, self.err)
        self.assertEqual(self.asked, [])
        self.assertFalse(self.new.exists())
        self.assertEqual(self.key.read_bytes(), made)
        self.assertEqual(base64.b64decode(self.stored(self.PRIVATE)[0]), made)

    def test_replacing_the_key_stores_the_new_one_first_and_keeps_the_old(self):
        def act(action, code=0, terminal=True):
            self.terminal = terminal
            self.assertEqual(self.run_env_set("ansible-key", action, "--key-dir", str(self.keys)), code, self.err)
            self.assertNotIn(base64.b64encode(self.key.read_bytes()).decode()[:60], "\n".join(self.out) + self.err)
            return self.key.read_bytes(), base64.b64decode(self.stored(self.PRIVATE)[0]), old.exists() and old.read_bytes(), self.new.exists() and self.new.read_bytes()
        old = self.keys / "ansible-automation.key.old"
        self.make()
        self.env.write_text(self.env.read_text() + f"{self.TF}='{self.public.read_text().strip()}'\n")
        first, *_, new = act("new")
        self.assertEqual(act("new"), (first, first, False, new))
        self.assertEqual(act("switch", 1, terminal=False), (first, first, False, new))  # not stored: not in use
        os.link(self.key, old)  # as a run leaves it that stopped halfway
        for _ in range(2):
            self.assertEqual(act("switch"), (new, new, first, False))
            self.assertEqual([read_env(self.env)[self.TF], *self.stored(self.PUBLIC)], 2 * [self.public.read_text().strip()])
        self.assertEqual((act("new")[:3], act("switch", 1)[:3]), 2 * ((new, new, first),))  # the old key is never written over
        self.new.unlink()
        self.assertEqual(act("back"), (first, first, False, new))
        self.bws.items.clear()
        self.bws.add(self.PRIVATE, self.other()[0], self.MAIN)
        self.assertEqual(act("switch", 1)[0], first)
        self.assertIn("another key than those in the key folder", self.err)

    # A key that exists anywhere: nothing is made.
    def test_a_public_half_in_secrets_manager(self):
        self.bws.add(self.PUBLIC, self.other()[1], self.MAIN)
        self.nothing_made(1, f"only a public half is left ({self.PUBLIC} in Secrets Manager (main))")

    def test_a_public_half_in_the_callers_environment(self):
        for name in (self.PUBLIC, self.TF):
            with self.subTest(name=name):
                self.nothing_made(1, f"only a public half is left ({name} in the environment)", environ={name: self.other()[1]})

    def test_a_public_half_in_env_or_a_file(self):
        self.public.write_text(self.other()[1])
        self.nothing_made(1, "only a public half is left (ansible-automation.pub)")
        self.public.unlink()
        self.env.write_text(self.env.read_text() + f"{self.TF}='{self.other()[1]}'\n")
        self.nothing_made(1, f"only a public half is left ({self.TF} in .env)")

    def test_a_private_key_in_the_callers_environment(self):
        self.nothing_made(0, f"There is a key already: {self.PRIVATE} in the environment", environ={self.PRIVATE: self.other()[0]})

    def test_a_private_key_in_env(self):
        self.env.write_text(self.env.read_text() + f"{self.PRIVATE}={self.other()[0]}\n")
        self.nothing_made(0, f"There is a key already: {self.PRIVATE} in .env")

    def test_a_private_key_in_secrets_manager(self):
        self.bws.add(self.PRIVATE, self.other()[0], self.MAIN)
        self.nothing_made(0, "in Secrets Manager (main)")
        self.assertIn("make ansible-keys-prepare writes its files. Then run this again", self.shown)

    def test_a_private_key_in_a_project_that_no_setting_names(self):
        for project in (self.UNNAMED, self.AGENTS):
            with self.subTest(project=project):
                self.bws.items.clear()
                self.bws.add(self.PRIVATE, self.other()[0], project)
                self.nothing_made(1, "there is a key already, but make can't fetch it: ANSIBLE_PRIVATE_KEY_B64 in Secrets Manager (a project that")
                self.assertIn("Name that project in .env, or move the key", self.shown)

    def test_the_paths_in_env_count_when_the_script_is_started_directly(self):
        elsewhere = self.dir / "elsewhere"
        elsewhere.mkdir()
        self.other("elsewhere/my.key")
        (elsewhere / "my.key.pub").rename(elsewhere / "my.pub")
        self.env.write_text(self.env.read_text() + f"ANSIBLE_PRIVATE_KEY_FILE={elsewhere}/my.key\n"
                            f"ANSIBLE_PUBLIC_KEY_FILE={elsewhere}/my.pub\nGRUMPYLAB_KEY_DIR={self.keys}\n")
        self.assertEqual(self.make(key_dir=False), 0, self.err)
        self.assertIn("my.key: exists, kept", self.shown)
        self.assertFalse(self.key.exists())
        self.assertEqual(base64.b64decode(self.stored(self.PRIVATE)[0]), (elsewhere / "my.key").read_bytes())
        # A named file that isn't there may be one that the toolbox doesn't see.
        self.bws.items.clear()
        self.typed.clear()
        for name in ("my.key", "my.pub"):
            (elsewhere / name).unlink()
        self.nothing_made(1, "which isn't there. It may be a file that the toolbox doesn't see", key_dir=False)

    def test_the_key_folder_in_env_counts(self):
        self.env.write_text(self.env.read_text() + f"GRUMPYLAB_KEY_DIR={self.keys}\n")
        self.assertEqual(self.make(key_dir=False), 0, self.err)
        self.assertTrue(self.key.exists())

    def test_nothing_is_made_or_pushed_when_secrets_manager_cannot_say(self):
        with mock.patch.object(self.bws, "list", side_effect=Exception("a detail that must not show")):
            self.nothing_made(1, "can't tell whether a key is stored already")
            self.assertNotIn("a detail", self.shown)
        self.env.write_text(f"BWS_PROJECT_ID={self.MAIN}\n")
        self.nothing_made(1, "can't tell whether a key is stored already")

    # Two keys that differ: nothing is pushed, and which one is right is a person's question.
    def test_a_local_key_that_differs_from_a_stored_half(self):
        self.assertEqual(self.make(), 0, self.err)
        for name, value in ((self.PRIVATE, self.other()[0]), (self.PUBLIC, self.other()[1])):
            with self.subTest(name=name):
                self.bws.items.clear()
                self.bws.add(name, value, self.MAIN)
                self.typed.clear()
                self.assertEqual(self.make(), 1)
                self.assertIn(f"another one is in {name} in Secrets Manager (main)", self.shown)
                self.assertEqual((self.typed, len(self.bws.items)), ([], 1))

    def test_a_local_key_that_differs_from_env_or_its_public_file(self):
        self.assertEqual(self.make(), 0, self.err)
        self.assertEqual(self.make(environ={self.PRIVATE: self.other()[0]}), 1)
        self.assertIn("another one is in ANSIBLE_PRIVATE_KEY_B64 in the environment", self.shown)
        self.public.write_text(self.other()[1])
        self.assertEqual(self.make(), 1)
        self.assertIn("another one is in ansible-automation.pub", self.shown)
        self.public.write_bytes(b"\xff\xfe")
        self.assertEqual(self.make(), 1)
        self.assertIn("ansible-automation.pub: not a readable public key", self.shown)

    def test_two_stored_keys_that_differ_without_a_local_file(self):
        self.env.write_text(self.env.read_text() + f"BWS_PROJECT_ID_AGENTS={self.AGENTS}\n")
        self.bws.add(self.PRIVATE, self.other()[0], self.MAIN)
        self.bws.add(self.PRIVATE, self.other("third")[0], self.AGENTS)
        self.nothing_made(1, "there are different keys")
        self.assertIn("(main)", self.shown)
        self.assertIn("(agents)", self.shown)
        # A public half of another key counts as well.
        self.bws.items.pop()
        self.bws.add(self.PUBLIC, self.other("third")[1], self.MAIN)
        self.nothing_made(1, f"there are different keys: {self.PRIVATE} in Secrets Manager (main), {self.PUBLIC} in Secrets")

    # What only the write token can see.
    def test_a_key_that_only_the_write_token_sees_stops_the_push_and_removes_the_new_key(self):
        self.bws.only_for_write = [self.UNNAMED]
        for name, value in ((self.PRIVATE, self.other()[0]), (self.PUBLIC, self.other()[1])):
            with self.subTest(name=name):
                self.bws.items.clear()
                self.bws.add(name, value, self.UNNAMED)
                self.assertEqual(self.make(), 1)
                self.assertIn("another key is stored where only the write token sees it", self.shown)
                self.assertIn("The key that this run made was removed again", self.shown)
                self.assertEqual(list(self.keys.iterdir()), [])
                self.assertEqual(len(self.bws.items), 1)

    def test_a_key_in_use_is_not_removed_when_the_write_token_sees_another(self):
        self.assertEqual(self.make(), 0, self.err)
        used = self.key.read_bytes()
        self.bws.items.clear()
        self.bws.only_for_write = [self.UNNAMED]
        self.bws.add(self.PRIVATE, self.other()[0], self.UNNAMED)
        self.assertEqual(self.make(), 1)
        self.assertEqual(self.key.read_bytes(), used)
        self.assertEqual(len(self.bws.items), 1)

    # A waiting key that this run did not make: it may be someone's, with its public half on hosts already.
    def waiting(self):
        self.new.write_bytes(base64.b64decode(self.other("waiting")[0]))
        self.new.chmod(0o600)

    def left_alone(self, *places):
        kept, before = self.new.read_bytes(), self.bws.where()
        self.assertEqual(self.make(), 1)
        self.assertEqual(self.new.read_bytes(), kept)
        self.assertFalse(self.key.exists())
        self.assertEqual(self.bws.where(), before)
        self.assertNotIn("removed", self.shown)
        for place in ("ansible-automation.key.new", *places):
            self.assertIn(place, self.shown)

    def test_a_waiting_key_stays_when_another_is_stored(self):
        self.waiting()
        self.bws.add(self.PRIVATE, self.other()[0], self.MAIN)
        self.left_alone(f"another one is in {self.PRIVATE} in Secrets Manager (main)")

    def test_a_waiting_key_stays_when_only_the_write_token_sees_another(self):
        self.waiting()
        self.bws.only_for_write = [self.UNNAMED]
        self.bws.add(self.PRIVATE, self.other()[0], self.UNNAMED)
        self.left_alone("another key is stored where only the write token sees it", f"The other one is {self.new}")
        self.assertIn(f"another key is stored: {self.PRIVATE} in a project that", self.shown)

    def test_a_waiting_key_stays_when_the_public_file_differs(self):
        self.waiting()
        self.public.write_text(self.other()[1])
        self.left_alone("another one is in ansible-automation.pub")
        self.assertEqual(self.public.read_text(), self.other()[1])

    def test_a_key_with_a_passphrase_is_named_and_nobody_is_asked(self):
        path = self.dir / "locked"
        env_set.login_key.ssh_keygen("-q", "-t", "ed25519", "-N", "a passphrase", "-f", str(path))
        locked = base64.b64encode(path.read_bytes()).decode()
        self.bws.add(self.PRIVATE, locked, self.MAIN)
        self.nothing_made(1, f"{self.PRIVATE} in Secrets Manager (main): not a readable private key, or one with a passphrase")
        self.bws.items.clear()
        self.new.write_bytes(path.read_bytes())
        self.assertEqual(self.make(), 1)
        self.assertIn("ansible-automation.key.new: not a readable private key, or one with a passphrase", self.shown)

    def test_ctrl_c_ends_without_a_traceback(self):
        with mock.patch.object(env_set, "new_login_key", side_effect=KeyboardInterrupt):
            self.assertEqual(self.make(), 130)
        self.assertIn("interrupted. Run the same command again", self.shown)

    # The question.
    def test_it_says_where_it_looked_and_makes_nothing_without_the_word(self):
        for answer in ("\n", "yes\n", "New\n", "", None):
            with self.subTest(answer=answer):
                self.answer = answer
                self.nothing_made(1, "run it in a terminal; nothing was made" if answer is None else "stopped; nothing was made")
        said = [f"the key folder, {self.keys}", "the environment and .env", "named in .env: main",
                "A key in a project that this token can't read would NOT show here.", "A new key opens no host that exists"]
        for text in said:
            self.assertIn(text, self.shown)
        self.asked.clear()
        self.answer = "new\n"
        self.nothing_made_by_dry_run(said)

    def nothing_made_by_dry_run(self, said):
        self.assertEqual(self.make("--dry-run"), 0, self.err)
        for text in said:
            self.assertIn(text, self.shown)
        self.assertEqual((self.asked, list(self.keys.iterdir()), self.bws.items), ([], [], []))

    def test_a_key_folder_that_is_not_there(self):
        self.keys.rmdir()
        self.env.write_text(self.env.read_text() + f"GRUMPYLAB_KEY_DIR={self.keys}\n")
        self.nothing_made(1, "isn't there, and it isn't the default. Correct GRUMPYLAB_KEY_DIR", key_dir=False)
        self.assertFalse(self.keys.exists())
        # The default folder of a new checkout doesn't exist yet either.
        with mock.patch.object(env_set, "secrets_dir", lambda *_: self.keys):
            self.assertEqual(self.make(key_dir=False), 0, self.err)
        self.assertTrue(self.key.exists())
        self.assertEqual(stat.S_IMODE(self.keys.stat().st_mode), 0o700)

    def test_an_empty_stored_value_and_a_broken_link_have_their_own_messages(self):
        for name in (self.PRIVATE, self.PUBLIC):
            with self.subTest(name=name):
                self.bws.items.clear()
                self.bws.add(name, "", self.MAIN)
                self.nothing_made(1, f"stored without a value: {name} (main)")
        self.bws.items.clear()
        self.key.symlink_to(self.dir / "gone")
        self.nothing_made(1, "is a link to a file that isn't there")

    def test_other_line_breaks_or_another_comment_are_the_same_key(self):
        self.assertEqual(self.make(), 0, self.err)
        text = self.key.read_text()
        for stored in (text.rstrip("\n"), text.replace("\n", "\r\n")):
            with self.subTest(stored=len(stored)):
                self.bws.items.clear()
                self.bws.add(self.PRIVATE, base64.b64encode(stored.encode()).decode(), self.MAIN)
                self.bws.add(self.PUBLIC, env_set.login_key.public_body(self.public.read_text()) + " someone@else", self.MAIN)
                self.assertEqual(self.make(), 0, self.err)
                self.assertEqual(len(self.bws.items), 2)

    def test_the_public_half_of_a_stored_key_is_added(self):
        """An installation that has its key already: after ansible-keys-prepare the run only adds what is missing."""
        self.assertEqual(self.make(), 0, self.err)
        self.bws.items = [item for item in self.bws.items if item.key == self.PRIVATE]
        self.assertEqual(self.make(), 0, self.err)
        self.assertEqual(self.stored(self.PUBLIC), [self.public.read_text().strip()])
        self.assertEqual(len(self.stored(self.PRIVATE)), 1)

    def test_a_dry_run_makes_nothing(self):
        self.assertEqual(self.make("--dry-run"), 0, self.err)
        self.assertIn("it would ask for the word new here", self.shown)
        self.assertEqual(list(self.keys.iterdir()), [])
        self.assertEqual(self.bws.items, [])

    def test_without_a_catalog_entry_the_public_half_is_not_pushed(self):
        self.catalog.write_text(f"keys: [{self.PRIVATE}]\n")
        self.assertEqual(self.make(), 0, self.err)
        self.assertEqual(self.stored(self.PUBLIC), [])


if __name__ == "__main__":
    unittest.main()
