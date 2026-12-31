"""The agent hosts: the role's templates, what a real host requires, and the
sandbox stand-in for Claude Code's managed settings."""

import contextlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[1]
import configuration  # noqa: E402  (the configuration the tests are given)
PLAYBOOKS = ROOT / "orchestration/ansible/playbooks"
ROLE = ROOT / "orchestration/ansible/roles/agent_host"
CONFIG = configuration.path("metadata/config/private/agent-hosts.yaml")
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample operator"
# Where scripts/pending-prompt runs, besides UserPromptSubmit (grumpyLab-core#184).
PROMPT_EVENTS = {"PermissionRequest", "PostToolUse", "PostToolUseFailure", "PostToolBatch", "Interrupt", "Stop",
                 "SessionEnd"}



# Some targets here reach live systems: run them on a live copy, with fakes only.
_LIVE = contextlib.ExitStack()


def setUpModule():
    configuration.live_copy(_LIVE)


def tearDownModule():
    _LIVE.close()


def render(template: str, **values) -> str:
    environment = jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True, keep_trailing_newline=True)
    return environment.from_string((ROLE / "templates" / template).read_text()).render(**values)


def validate_config():
    sys.path.insert(0, str(ROOT / "scripts"))
    import importlib.util
    spec = importlib.util.spec_from_file_location("validate_config", ROOT / "scripts/validate-config.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TemplateTests(unittest.TestCase):
    def test_keys_never_allow_agent_forwarding(self):
        text = render("authorized_keys.j2", agent_host_authorized_keys=[KEY], agent_host_key_sources=[])
        self.assertIn(f"\nno-agent-forwarding,no-X11-forwarding {KEY}\n", text)

    def test_key_sources_limit_where_a_key_works(self):
        text = render("authorized_keys.j2", agent_host_authorized_keys=[KEY],
                      agent_host_key_sources=["192.0.2.1", "192.0.2.2"])
        self.assertIn(f'\nfrom="192.0.2.1,192.0.2.2",no-agent-forwarding,no-X11-forwarding {KEY}\n', text)

    def test_ssh_server_settings(self):
        text = render("sshd.conf.j2", agent_host_user="agent", agent_host_ssh_users=["agent", "deploy"], agent_host_root_from=[])
        general, match = text.split("Match User agent\n")
        for line in ("PasswordAuthentication no", "PermitRootLogin no", "AllowAgentForwarding no",
                     "AllowUsers agent deploy"):
            self.assertIn(line, general.splitlines())
        self.assertIn("AuthorizedKeysFile /etc/ssh/authorized_keys.d/%u", match)

    def test_root_comes_in_with_a_listed_key_from_its_addresses_alone(self):
        text = render("sshd.conf.j2", agent_host_user="agent", agent_host_ssh_users=["agent", "deploy"], agent_host_root_from=["192.0.2.47", "198.51.100.47"])
        lines = text.split("Match User agent\n")[0].splitlines()
        for line in ("PasswordAuthentication no", "PermitRootLogin prohibit-password", "AllowUsers agent deploy root@192.0.2.47 root@198.51.100.47"):
            self.assertIn(line, lines)


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.settings = yaml.safe_load(CONFIG.read_text())

    def test_account_and_logins(self):
        # This installation's own configuration: the logins guard the Ansible login and
        # the agents' rights, so they stay checked here until the configuration has
        # checks of its own.
        # The agent account's UID: an ordinary account's, and none of the agent logins'.
        uid = self.settings["agent_host_uid"]
        shared = yaml.safe_load(configuration.path("metadata/config/shared/defaults/agent-access.yaml").read_text())
        self.assertIsInstance(uid, int)
        self.assertGreaterEqual(uid, 1000)
        self.assertNotIn(uid, {account["uid"] for account in shared["agent_access_accounts"]})
        hosts = yaml.safe_load((configuration.path("metadata/config/shared/defaults/hosts.yaml")).read_text())
        ansible_login = hosts["host_defaults"]["ansible_user"]
        # Without Ansible's login, AllowUsers would lock Ansible out, and without
        # agent-ro, the agents' reads. agent-rw must not be here: agents would change
        # their own hosts.
        self.assertEqual(set(self.settings["agent_host_ssh_users"]), {"agent", ansible_login, "agent-ro"})

    def test_empty_values_are_pending(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "metadata/config/private/agent-hosts.yaml"
            path.parent.mkdir(parents=True)
            managed = root / self.settings["agent_host_managed_settings"]
            self.settings["agent_host_authorized_keys"] = []
            path.write_text(yaml.safe_dump(self.settings))
            validate = validate_config().validate_agent_hosts
            errors, pending = validate(root)
            self.assertEqual((errors, len(pending)), ([], 2))
            self.settings["agent_host_authorized_keys"] = [KEY]
            path.write_text(yaml.safe_dump(self.settings))
            managed.parent.mkdir(parents=True)
            managed.write_text("{}")
            self.assertEqual(validate(root), ([], []))


class PlaybookTests(unittest.TestCase):
    def test_make_targets_run_the_playbooks(self):
        for target, playbook in (("agent-host-converge", "converge-agent-host.yml"),
                                 ("ansible-validate-agent-host", "validate-agent-host.yml")):
            output = subprocess.run(["make", "-n", target, "AGENT_HOST_LIMIT=workbench01"], cwd=ROOT,
                                    capture_output=True, text=True, check=True).stdout
            self.assertIn(playbook, output)
            self.assertIn('--limit "workbench01"', output)
            self.assertIn("ANSIBLE_HOST_KEY_CHECKING=True", output)
            self.assertIn("-o StrictHostKeyChecking=yes", output)
            self.assertIn(f"UserKnownHostsFile={os.environ['GRUMPYLAB_CONFIG_DIR']}/metadata/config/private/ssh/known_hosts", output)

    def test_playbooks_use_only_the_agent_hosts_group(self):
        for name in ("converge-agent-host.yml", "validate-agent-host.yml"):
            plays = yaml.safe_load((PLAYBOOKS / name).read_text())
            hosts = {play.get("hosts") or play["vars"]["base_hosts"] for play in plays}
            self.assertEqual(hosts, {"agent_hosts"})

    def test_guardrails_are_installed_before_claude(self):
        tasks = [task["ansible.builtin.import_tasks"] for task in yaml.safe_load((ROLE / "tasks/main.yml").read_text())
                 if "ansible.builtin.import_tasks" in task]
        self.assertLess(tasks.index("guardrails.yml"), tasks.index("claude.yml"))

    def test_sandbox_settings_run_the_installed_guard(self):
        settings = json.loads((PLAYBOOKS / "files/agent-host-sandbox-settings.json").read_text())
        directory = yaml.safe_load((ROLE / "defaults/main.yml").read_text())["agent_host_guard_dir"]
        hook = settings["hooks"]["PreToolUse"][0]["hooks"][0]
        self.assertEqual(hook["command"], f"/usr/bin/python3 -I {directory}/agent-guard")
        self.assertEqual(hook["onFailure"], "block")
        self.assertTrue(settings["allowManagedHooksOnly"])

    def test_managed_settings_name_sessions_and_keep_the_guard(self):
        directory = yaml.safe_load((ROLE / "defaults/main.yml").read_text())["agent_host_guard_dir"]
        managed = configuration.path(yaml.safe_load(CONFIG.read_text())["agent_host_managed_settings"])
        sandbox = PLAYBOOKS / "files/agent-host-sandbox-settings.json"
        for path in (managed, sandbox):
            with self.subTest(path=path.name):
                hooks = json.loads(path.read_text())["hooks"]
                # A configuration's settings are the operator's: they take the
                # pending-prompt hook in full or, until they do, not at all.
                with_prompt = path == sandbox or bool(PROMPT_EVENTS & set(hooks))
                events = {"PreToolUse", "SessionStart", "UserPromptSubmit"} | (PROMPT_EVENTS if with_prompt else set())
                self.assertEqual(set(hooks), events)
                # The guard alone on PreToolUse (grumpyLab-core#184 changes no guard).
                self.assertEqual(len(hooks["PreToolUse"]), 1)
                self.assertEqual(len(hooks["PreToolUse"][0]["hooks"]), 1)
                self.assertIn("agent-guard", hooks["PreToolUse"][0]["hooks"][0]["command"])
                self.assertNotIn("||", hooks["PreToolUse"][0]["hooks"][0]["command"])  # a missing guard refuses
                # No onFailure, and "|| true": python3 ends with 2 when the script is missing,
                # which would block each message, and stop the agent after each batch of calls.
                hook = {"type": "command", "command": f"/usr/bin/python3 -I {directory}/session-title || true", "timeout": 5}
                prompt = {**hook, "command": f"/usr/bin/python3 -I {directory}/pending-prompt || true"}
                self.assertEqual(hooks["SessionStart"], [{"matcher": "startup|resume|fork", "hooks": [hook]}])
                self.assertEqual(hooks["UserPromptSubmit"], [{"hooks": [hook, prompt] if with_prompt else [hook]}])
                for event in PROMPT_EVENTS & events:
                    self.assertEqual(hooks[event], [{"hooks": [prompt]}], event)


def role_tasks():
    """Every task of the role, blocks opened, with the file it is in."""
    def walk(tasks, name):
        for task in tasks or []:
            yield name, task
            for key in ("block", "rescue", "always"):
                yield from walk(task.get(key), name)
    for path in sorted((ROLE / "tasks").glob("*.yml")):
        yield from walk(yaml.safe_load(path.read_text()), path.name)


class CheckModeTests(unittest.TestCase):
    def test_a_preview_enables_or_starts_no_unit_that_it_did_not_write(self):
        # A preview writes no unit files, so on a fresh host there is nothing to enable or start.
        installed = set()
        for _, task in role_tasks():
            dest = str((task.get("ansible.builtin.template") or {}).get("dest", ""))
            if dest.startswith("/etc/systemd/system/"):
                installed.update(task.get("loop") or [dest.rsplit("/", 1)[1]])
        starts = [(name, task) for name, task in role_tasks()
                  if (task.get("ansible.builtin.systemd_service") or {}).get("name") in installed
                  and (task["ansible.builtin.systemd_service"].get("state") == "started"
                       or task["ansible.builtin.systemd_service"].get("enabled"))]
        self.assertGreaterEqual(len(starts), 4)
        for name, task in starts:
            with self.subTest(file=name, task=task["name"]):
                self.assertIn("ansible_check_mode", str(task.get("when", "")))

    def test_the_large_download_retries_and_keeps_its_checksum(self):
        [task] = [task for _, task in role_tasks() if task.get("name") == "Download the binary that the manifest names"]
        self.assertTrue(task["ansible.builtin.get_url"]["checksum"].startswith("sha256:"))
        self.assertGreaterEqual(task["retries"], 2)
        self.assertEqual(task["until"], f"{task['register']} is succeeded")
        self.assertGreaterEqual(task["ansible.builtin.get_url"]["timeout"], 120)

    def test_gh_comes_pinned_from_its_release(self):
        # Debian's gh is older than 2.73.0, whose `gh pr edit` fails on classic project cards.
        defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
        self.assertNotIn("gh", defaults["agent_host_packages"])
        version = tuple(int(part) for part in defaults["agent_host_gh_version"].split("."))
        self.assertGreaterEqual(version, (2, 73, 0))
        self.assertEqual(set(defaults["agent_host_gh_sha256"]), {"amd64", "arm64"})
        for checksum in defaults["agent_host_gh_sha256"].values():
            self.assertRegex(checksum, r"^[0-9a-f]{64}$")
        tasks = yaml.safe_load((ROLE / "tasks/gh.yml").read_text())
        [download] = [task for task in tasks if "ansible.builtin.get_url" in task]
        self.assertEqual(download["ansible.builtin.get_url"]["checksum"],
                         "sha256:{{ agent_host_gh_sha256[agent_host_gh_arch] }}")
        self.assertEqual(download["until"], f"{download['register']} is succeeded")
        main = [task.get("ansible.builtin.import_tasks") for task in yaml.safe_load((ROLE / "tasks/main.yml").read_text())]
        self.assertIn("gh.yml", main)
        self.assertIn("agent_host_gh_version", (ROLE / "tasks/credentials-check.yml").read_text())

    def test_the_wrapper_runs_where_the_release_installs_gh(self):
        # The release's .deb (package gh) installs /usr/bin/gh, as Debian's does.
        self.assertIn('GH = "/usr/bin/gh"', (ROLE / "files/gh-grumpylab").read_text())
        self.assertIn("[/usr/bin/gh, --version]", (ROLE / "tasks/credentials-check.yml").read_text())
        tasks = yaml.safe_load((ROLE / "tasks/gh.yml").read_text())
        [install] = [task for task in tasks if "ansible.builtin.apt" in task]
        self.assertNotIn("state", install["ansible.builtin.apt"])  # an upgrade in place, never absent first
        self.assertFalse(any(task.get("ansible.builtin.apt", {}).get("state") == "absent" for task in tasks))


if __name__ == "__main__":
    unittest.main()
