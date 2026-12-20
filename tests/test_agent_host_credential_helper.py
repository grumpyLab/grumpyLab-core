"""Render the request for GitHub's main in agent-host-settings.yml, which leaves
a dead editor credential helper out: an editor's Dev Container session leaves a
helper in the toolbox's persistent home naming its own /tmp script, and once
that script is gone Git runs it, fails, and asks no one else. Each checkout's
helpers are read in that checkout, so its own .git/config counts too."""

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
DEAD = '!f() { /usr/bin/node /tmp/vscode-remote-containers-0a1b2c3d-4e5f.js git-credential-helper "$@"; }; f'
REQUEST = ["ls-remote", "origin", "refs/heads/main"]


def trusted(value):
    if isinstance(value, str):
        return trust_as_template(value)
    if isinstance(value, dict):
        return {k: trusted(v) for k, v in value.items()}
    if isinstance(value, list):
        return [trusted(v) for v in value]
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
        self.request = self.tasks["Ask GitHub for the commit on main"]
        # A live editor script, where the editor puts it.
        self.live = tempfile.NamedTemporaryFile(dir="/tmp", prefix="vscode-remote-containers-", suffix=".js")

    def tearDown(self):
        self.live.close()

    def args(self, *per_checkout, index=0, read=True):
        """The request's arguments in checkout `index`, given each checkout's helpers."""
        variables = {**self.request["vars"], "agent_host_checkout_index": index}
        if read:
            variables["agent_host_credential_helpers"] = {
                "results": [{"stdout_lines": list(helpers)} for helpers in per_checkout]}
        argv = Templar(loader=DataLoader(), variables=trusted(variables)).template(
            trust_as_template(self.request["ansible.builtin.command"]["argv"]))
        self.assertEqual(argv[:3], ["git", "-c", "safe.directory=*"])
        self.assertEqual(argv[-3:], REQUEST)
        return argv[3:-3]

    def test_nothing_changes_without_a_dead_helper(self):
        self.assertEqual(self.args([]), [])
        self.assertEqual(self.args(["cache --timeout=900"]), [])
        self.assertEqual(self.args([f'!f() {{ node {self.live.name} "$@"; }}; f', "store"]), [])
        # A run that didn't read the helpers (a check that skips the read) adds nothing.
        self.assertEqual(self.args(read=False), [])

    def test_a_dead_helper_is_left_out_and_the_others_stay_in_order(self):
        live = f'!f() {{ node {self.live.name} "$@"; }}; f'
        self.assertEqual(self.args([DEAD]), ["-c", "credential.helper="])
        self.assertEqual(self.args(["store", DEAD, live]),
                         ["-c", "credential.helper=", "-c", "credential.helper=store", "-c", f"credential.helper={live}"])

    def test_each_checkout_keeps_its_own_helper(self):
        # The configuration checkout's .git/config adds a helper the core's doesn't have.
        core, config = [DEAD], [DEAD, "store --file=/x"]
        self.assertEqual(self.args(core, config, index=0), ["-c", "credential.helper="])
        self.assertEqual(self.args(core, config, index=1),
                         ["-c", "credential.helper=", "-c", "credential.helper=store --file=/x"])

    def test_the_helpers_are_read_in_each_checkout(self):
        read = self.tasks["Read Git's credential helpers in each checkout"]
        self.assertEqual(read["ansible.builtin.command"]["chdir"], "{{ item.dir }}")
        self.assertEqual(read["loop"], self.request["loop"])
        self.assertEqual(read["when"], self.request["when"])


if __name__ == "__main__":
    unittest.main()
