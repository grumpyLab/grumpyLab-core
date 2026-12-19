"""The converge compares each guardrail with main of the repository it comes from (a configuration beside the core)."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[1]
PLAYBOOKS = ROOT / "orchestration/ansible/playbooks"


@unittest.skipUnless(shutil.which("ansible-playbook"), "needs ansible-playbook")
class GuardrailCheckoutTests(unittest.TestCase):
    def test_every_installed_file_must_be_the_one_on_main(self):
        # Each checkout that holds guardrails is compared with its own main
        # The core's guard and hook, the configuration's settings.
        tasks = yaml.safe_load((PLAYBOOKS / "tasks/agent-host-settings.yml").read_text())
        block = next(b["block"] for b in tasks if "Use the settings of a real host" == b["name"])
        names = [t["name"] for t in block]
        first = names.index("Ask GitHub for the commit on main")
        last = names.index("Refuse guardrails that are not the ones on main")
        steps = block[first:last + 1]

        def git(cwd, *args):
            subprocess.run(["git", "-c", "safe.directory=*", *args], cwd=cwd, check=True, capture_output=True,
                           env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.net",
                                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.net"})

        def repo(folder, files):
            origin, work = folder / "origin.git", folder / "work"
            git(folder, "init", "-q", "--bare", "-b", "main", str(origin))
            git(folder, "clone", "-q", str(origin), str(work))
            for name, text in files.items():
                (work / name).parent.mkdir(parents=True, exist_ok=True)
                (work / name).write_text(text)
            git(work, "add", "-A")
            git(work, "commit", "-q", "-m", "files")
            git(work, "push", "-q", "origin", "HEAD:main")
            git(work, "fetch", "-q")
            return work

        def run(checkouts):
            with tempfile.TemporaryDirectory() as folder:
                play = [{"hosts": "localhost", "gather_facts": False,
                         "vars": {"agent_host_guardrail_checkouts": checkouts}, "tasks": steps}]
                path = Path(folder) / "play.yml"
                path.write_text(json.dumps(play))
                (Path(folder) / "ansible.cfg").write_text("[defaults]\n")
                result = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", str(path)], cwd=folder,
                                        env={**os.environ, "ANSIBLE_CONFIG": str(Path(folder) / "ansible.cfg"),
                                             "ANSIBLE_NOCOLOR": "1"}, capture_output=True, text=True)
                return result.returncode, " ".join((result.stdout + result.stderr).split())

        settings = "metadata/config/private/claude/managed-settings.json"
        guard = {"scripts/agent-guard": "guard", "scripts/session-title": "title", "scripts/pending-prompt": "prompt"}
        with tempfile.TemporaryDirectory() as top:
            top = Path(top)
            (top / "core").mkdir()
            (top / "config").mkdir()
            (top / "one").mkdir()
            core = repo(top / "core", guard)
            config = repo(top / "config", {settings: "{}"})
            one = repo(top / "one", {**guard, settings: "{}"})
            two = [{"dir": str(core), "main": "", "files": list(guard)},
                   {"dir": str(config), "main": "", "files": [settings]}]
            code, shown = run(two)
            self.assertEqual(code, 0, shown)
            code, shown = run([{"dir": str(one), "main": "", "files": [*guard, settings]}])
            self.assertEqual(code, 0, shown)
            # A changed settings file in the configuration's checkout is refused.
            (config / settings).write_text('{"changed": true}')
            code, shown = run(two)
            self.assertNotEqual(code, 0)
            self.assertIn("differs from origin/main", shown)
            (config / settings).write_text("{}")
            # A configuration checkout behind GitHub's main is refused, whatever the core does.
            other = top / "config" / "other"
            git(top / "config", "clone", "-q", str(top / "config" / "origin.git"), str(other))
            (other / "new").write_text("x")
            git(other, "add", "-A")
            git(other, "commit", "-q", "-m", "newer")
            git(other, "push", "-q", "origin", "HEAD:main")
            code, shown = run(two)
            self.assertNotEqual(code, 0)
            self.assertIn("but main on GitHub is", shown)
            # A commit given for the core (the toolbox case) is checked as strictly.
            git(config, "fetch", "-q")
            git(config, "merge", "-q", "--ff-only", "origin/main")
            code, shown = run([{**two[0], "main": "0" * 40}, two[1]])
            self.assertNotEqual(code, 0)
            self.assertIn("but main on GitHub is " + "0" * 40, shown)

    def test_one_checkout_or_two(self):
        tasks = yaml.safe_load((PLAYBOOKS / "tasks/agent-host-settings.yml").read_text())
        block = next(b["block"] for b in tasks if "Use the settings of a real host" == b["name"])
        [name] = [t for t in block if t["name"] == "Name the checkouts that hold the guardrails"]
        expression = name["ansible.builtin.set_fact"]["agent_host_guardrail_checkouts"]
        environment = jinja2.Environment(undefined=jinja2.StrictUndefined)
        values = {"agent_host_repo": "/core", "agent_host_main": "a" * 40, "agent_host_config_main": "b" * 40,
                  "agent_host_managed_settings": "m.json"}
        hooks = ["scripts/agent-guard", "scripts/session-title", "scripts/pending-prompt"]
        for config, expected in (("/core", [("/core", "a" * 40, [*hooks, "m.json"])]),
                                 ("/config", [("/core", "a" * 40, hooks),
                                              ("/config", "b" * 40, ["m.json"])])):
            with self.subTest(config=config):
                text = environment.from_string(expression.replace("default('', true)", "default('')")).render(
                    values, _config=config)
                found = yaml.safe_load(text)
                self.assertEqual([(c["dir"], c["main"], c["files"]) for c in found], expected)


if __name__ == "__main__":
    unittest.main()
