"""The scheduled check that an agent host's guardrails are the ones on main
(roles/agent_host/files/grumpylab-guardrail-check, tasks/guardrail-check.yml)."""

import importlib.util
from importlib.machinery import SourceFileLoader
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "orchestration/ansible/roles/agent_host"
_loader = SourceFileLoader("guardrail_check", str(ROLE / "files/grumpylab-guardrail-check"))
CHECK = importlib.util.module_from_spec(importlib.util.spec_from_loader("guardrail_check", _loader))
_loader.exec_module(CHECK)
FILES = ["scripts/agent-guard", "scripts/session-title", "scripts/pending-prompt"]


def git(*args):
    return subprocess.run(["git", "-c", "safe.directory=*", *args], cwd=ROOT, capture_output=True, text=True,
                          check=True).stdout.strip()


class CheckTests(unittest.TestCase):
    def run_check(self, installed, main):
        """installed: {installed path: content}; main: {repository path: blob checksum}."""
        config = {"repository": "osprey/lab", "files": [{"installed": f"/x/{Path(p).name}", "path": p} for p in main]}
        lines = []
        code = CHECK.check(config, lambda path: installed[path], lambda repository, path: main[path], lines.append)
        return code, lines

    def test_git_and_the_check_agree_on_a_files_checksum(self):
        for path in FILES:
            with self.subTest(path=path):
                self.assertEqual(CHECK.blob_sha((ROOT / path).read_bytes()), git("hash-object", path))

    def test_a_planted_stale_guard_is_reported(self):
        main = {path: git("rev-parse", f"HEAD:{path}") for path in FILES}
        fresh = {f"/x/{Path(p).name}": git("show", f"HEAD:{p}").encode() + b"\n" for p in FILES}
        code, lines = self.run_check(fresh, main)
        self.assertEqual(code, 0, lines)
        self.assertIn("Every guardrail is the one on main of osprey/lab (3 files).", lines)

        stale = dict(fresh, **{"/x/agent-guard": fresh["/x/agent-guard"].replace(b"Tier 3", b"Tier 2", 1)})
        code, lines = self.run_check(stale, main)
        self.assertEqual(code, 1)
        [line] = lines
        self.assertTrue(line.startswith("<4>STALE: /x/agent-guard is not main's scripts/agent-guard"), line)

    def test_main_is_asked_for_the_checksum_only(self):
        calls = []

        def run(command, **_):
            calls.append(command)
            return SimpleNamespace(returncode=0, stdout="a" * 40 + "\n")

        self.assertEqual(CHECK.main_sha("osprey/lab", "metadata/x y.json", run=run), "a" * 40)
        self.assertEqual(calls, [["/usr/local/bin/gh", "api", "repos/osprey/lab/contents/metadata/x%20y.json?ref=main",
                                  "--jq", ".sha"]])
        for result in (SimpleNamespace(returncode=1, stdout=""), SimpleNamespace(returncode=0, stdout="null")):
            with self.subTest(result=result), self.assertRaisesRegex(RuntimeError, "could not be read"):
                CHECK.main_sha("osprey/lab", "scripts/agent-guard", run=lambda *a, **k: result)

    def test_unreadable_settings_or_main_compare_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "guardrail-check.json"
            for text in (None, "{}", json.dumps({"repository": "osprey/lab", "files": [{"installed": "/nonexistent",
                                                                                         "path": "scripts/agent-guard"}]})):
                if text is not None:
                    config.write_text(text)
                with self.subTest(text=text), mock.patch.object(CHECK, "CONFIG", config), \
                     mock.patch("builtins.print") as printed:
                    self.assertEqual(CHECK.main(), 2)
                    self.assertIn("nothing was compared", printed.call_args[0][0])


class RoleTests(unittest.TestCase):
    def test_each_file_is_asked_from_its_own_repository(self):
        # A configuration beside the core: the guard is the core's, the managed settings the configuration's.
        config = {"repository": "osprey/config", "files": [
            {"installed": "/x/agent-guard", "path": "scripts/agent-guard", "repository": "osprey/core"},
            {"installed": "/x/managed-settings.json", "path": "claude/managed-settings.json"}]}
        asked, lines = [], []
        code = CHECK.check(config, lambda path: b"same", lambda repository, path: asked.append((repository, path))
                           or CHECK.blob_sha(b"same"), lines.append)
        self.assertEqual(code, 0)
        self.assertEqual(asked, [("osprey/core", "scripts/agent-guard"), ("osprey/config", "claude/managed-settings.json")])
        self.assertIn("osprey/config, osprey/core", lines[-1])

    def test_the_core_repository_names_the_guard_and_the_hooks(self):
        tasks = yaml.safe_load((ROLE / "tasks/guardrail-check.yml").read_text())
        [settings] = [t for t in tasks if t["name"] == "Name the repository and the files to compare"]
        text = settings["ansible.builtin.copy"]["content"]
        self.assertEqual(text.count("agent_host_guardrail_core_repository or agent_host_guardrail_repository"), 3)

    def test_login_shells_get_the_configuration_checkout(self):
        tasks = yaml.safe_load((ROLE / "tasks/config-dir.yml").read_text())
        [write] = [t for t in tasks if "ansible.builtin.copy" in t]
        self.assertEqual(write["ansible.builtin.copy"]["dest"], "/etc/profile.d/grumpylab-config.sh")
        self.assertIn("export GRUMPYLAB_CONFIG_DIR={{ agent_host_config_dir | quote }}", write["ansible.builtin.copy"]["content"])
        main = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        [step] = [t for t in main if t.get("ansible.builtin.import_tasks") == "config-dir.yml"]
        self.assertEqual(step["when"], "agent_host_config_dir | length > 0")
        defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
        self.assertEqual((defaults["agent_host_config_dir"], defaults["agent_host_guardrail_core_repository"]), ("", ""))

    def test_it_compares_the_files_that_the_converge_requires_on_main(self):
        tasks = yaml.safe_load((ROLE / "tasks/guardrail-check.yml").read_text())
        [settings] = [t for t in tasks if t["name"] == "Name the repository and the files to compare"]
        text = settings["ansible.builtin.copy"]["content"]
        for path in ("'scripts/agent-guard'", "'scripts/session-title'", "'scripts/pending-prompt'",
                     "agent_host_guardrail_settings_path"):
            self.assertIn(path, text)
        playbook = yaml.safe_load((ROOT / "orchestration/ansible/playbooks/tasks/agent-host-settings.yml").read_text())
        [name] = [task for block in playbook for task in block["block"]
                  if task["name"] == "Name the checkouts that hold the guardrails"]
        for path in FILES:
            self.assertIn(f"'{path}'", name["ansible.builtin.set_fact"]["agent_host_guardrail_checkouts"])

    def test_the_units_run_it_as_the_account_on_a_schedule(self):
        environment = jinja2.Environment(undefined=jinja2.StrictUndefined)
        values = {"ansible_managed": "x", "agent_host_user": "agent", "agent_host_libexec_dir": "/usr/local/libexec/grumpylab",
                  "agent_host_guardrail_check_every": "6h"}
        service = environment.from_string((ROLE / "templates/grumpylab-guardrail-check.service.j2").read_text()).render(values)
        timer = environment.from_string((ROLE / "templates/grumpylab-guardrail-check.timer.j2").read_text()).render(values)
        self.assertIn("User=agent\n", service)
        self.assertIn("ExecStart=/usr/local/libexec/grumpylab/grumpylab-guardrail-check", service)
        self.assertIn("ExecCondition=/usr/bin/test -x /usr/local/bin/gh\n", service)
        self.assertIn("OnBootSec=5min\n", timer)
        self.assertIn("OnUnitActiveSec=6h\n", timer)

    def test_it_is_installed_only_with_github_access_and_a_repository(self):
        tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        [task] = [t for t in tasks if t.get("ansible.builtin.import_tasks") == "guardrail-check.yml"]
        self.assertEqual(task["when"], ["agent_host_github_org | length > 0",
                                        "agent_host_guardrail_repository | length > 0"])
        # Just before the credentials, which come last; until they have installed gh, a run is skipped.
        names = [t.get("ansible.builtin.import_tasks") for t in tasks]
        self.assertEqual(names.index("guardrail-check.yml") + 1, names.index("credentials.yml"))


if __name__ == "__main__":
    unittest.main()
