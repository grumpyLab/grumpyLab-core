"""Render the step in agent-host-settings.yml that leaves a dead editor credential
helper out of the ls-remote for GitHub's main: an editor's Dev Container session
leaves a helper in the toolbox's persistent home naming its own /tmp script, and
once that script is gone Git runs it, fails, and asks no one else."""

from pathlib import Path
import tempfile
import unittest

import yaml

try:
    from ansible.parsing.dataloader import DataLoader
    from ansible.template import Templar, trust_as_template
except ImportError:  # pragma: no cover - the toolbox has ansible-core 2.19+
    Templar = None

TASKS = Path(__file__).resolve().parents[1] / "orchestration/ansible/playbooks/tasks/agent-host-settings.yml"


def trusted(value):
    if isinstance(value, str):
        return trust_as_template(value)
    if isinstance(value, dict):
        return {k: trusted(v) for k, v in value.items()}
    return value


def tasks():
    def walk(items):
        for task in items or []:
            yield task
            for key in ("block", "rescue", "always"):
                yield from walk(task.get(key))
    return {task.get("name"): task for task in walk(yaml.safe_load(TASKS.read_text()))}


@unittest.skipUnless(Templar, "ansible-core is needed")
class DeadHelperTests(unittest.TestCase):
    def setUp(self):
        self.tasks = tasks()
        self.step = self.tasks["Leave out a dead editor credential helper"]
        # A live editor script, where the editor puts it.
        self.live = tempfile.NamedTemporaryFile(dir="/tmp", prefix="vscode-remote-containers-", suffix=".js")

    def tearDown(self):
        self.live.close()

    def args(self, *helpers):
        variables = {**self.step["vars"], "agent_host_credential_helpers": {"stdout_lines": list(helpers)}}
        expression = self.step["ansible.builtin.set_fact"]["agent_host_credential_args"]
        return Templar(loader=DataLoader(), variables=trusted(variables)).template(trust_as_template(expression))

    def test_nothing_changes_without_a_dead_helper(self):
        self.assertEqual(self.args(), [])
        self.assertEqual(self.args("cache --timeout=900"), [])
        self.assertEqual(self.args(f'!f() {{ node {self.live.name} "$@"; }}; f', "store"), [])

    def test_a_dead_helper_is_left_out_and_the_others_stay_in_order(self):
        dead = '!f() { /usr/bin/node /tmp/vscode-remote-containers-0a1b2c3d-4e5f.js git-credential-helper "$@"; }; f'
        self.assertEqual(self.args(dead), ["-c", "credential.helper="])
        live = f'!f() {{ node {self.live.name} "$@"; }}; f'
        self.assertEqual(self.args("store", dead, live),
                         ["-c", "credential.helper=", "-c", "credential.helper=store", "-c", f"credential.helper={live}"])

    def test_the_request_uses_the_arguments(self):
        argv = self.tasks["Ask GitHub for the commit on main"]["ansible.builtin.command"]["argv"]
        self.assertIn("agent_host_credential_args", argv)
        rendered = Templar(loader=DataLoader(), variables={"agent_host_credential_args": ["-c", "credential.helper="]}
                           ).template(trust_as_template(argv))
        self.assertEqual(rendered, ["git", "-c", "safe.directory=*", "-c", "credential.helper=",
                                    "ls-remote", "origin", "refs/heads/main"])


if __name__ == "__main__":
    unittest.main()
