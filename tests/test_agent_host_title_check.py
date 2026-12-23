"""validate-agent-host.yml's check of a session's title, against the titles that
scripts/session-title really gives, with and without a Git identity (grumpyLab-core#340)."""

import importlib.machinery
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

import jinja2
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ansible_play  # noqa: E402
from ansible_play import Templar  # noqa: E402  (no replay in a play: no pattern here, and it takes 30 s)

ROOT = Path(__file__).resolve().parents[1]
PLAYBOOK = ROOT / "orchestration/ansible/playbooks/validate-agent-host.yml"
GITCONFIG = ROOT / "orchestration/ansible/roles/agent_host/templates/gitconfig.j2"
HOST = "workbench01"
IDENTITY = {"name": "Agent B", "email": "b@example.net"}

loader = importlib.machinery.SourceFileLoader("session_title", str(ROOT / "scripts/session-title"))
session_title = importlib.util.module_from_spec(importlib.util.spec_from_loader("session_title", loader))
loader.exec_module(session_title)


@unittest.skipUnless(Templar, "ansible-core is needed")
class TitleCheckTests(unittest.TestCase):
    def setUp(self):
        [play] = yaml.safe_load(PLAYBOOK.read_text())
        ask = next(t for t in play["tasks"] if t.get("register") == "agent_host_title_answer")
        self.check = next(t for t in play["tasks"] if "agent_host_title_answer" in str(t.get("vars", "")))
        self.assertEqual(ask["loop"][1], "")  # with no input the hook says nothing
        # Ansible may hand JSON back as text or as what it holds.
        question = ansible_play.templar_render({}, ask["loop"][0])
        self.question = json.loads(question) if isinstance(question, str) else question

    def title(self, gitconfig):
        """What the program answers on a host with this /etc/gitconfig, or without one."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "gitconfig"
            if gitconfig:
                path.write_text(gitconfig)
            return session_title.new_title(self.question, HOST, session_title.agent_name(str(path)))

    def passes(self, title, org, silent=""):
        answer = json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "sessionTitle": title}})
        variables = {**self.check["vars"], "_answers": [answer, silent], "inventory_hostname": HOST,
                     "ansible_facts": {"hostname": HOST}, "agent_host_github_org": org,
                     "agent_host_git_identities": {HOST: IDENTITY} if org else {}}
        return all([ansible_play.templar_condition(variables, c) for c in self.check["ansible.builtin.assert"]["that"]])

    def test_a_host_with_an_identity_shows_its_agent(self):
        written = jinja2.Template(GITCONFIG.read_text(), keep_trailing_newline=True).render(
            ansible_managed="test", agent_host_git_identity=IDENTITY, agent_host_libexec_dir="/usr/local/libexec/x")
        self.assertTrue(self.passes(self.title(written), org="osprey"))
        # The host has lost its identity: the words of the prompt are wrong there.
        self.assertFalse(self.passes(self.title(""), org="osprey"))

    def test_a_host_without_one_shows_the_prompts_words(self):
        self.assertTrue(self.passes(self.title(""), org=""))
        self.assertFalse(self.passes(f"{HOST} · Agent B", org=""))

    def test_an_answer_to_no_input_fails(self):
        self.assertFalse(self.passes(self.title(""), org="", silent="{}"))


if __name__ == "__main__":
    unittest.main()
