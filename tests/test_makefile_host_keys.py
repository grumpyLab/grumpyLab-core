"""Every live Ansible run from the Makefile accepts only pinned host keys.

ansible.cfg turns host key checking off, so a run checks keys only when it goes
through PINNED_PLAYBOOK, or its playbook pins them itself (StrictHostKeyChecking=yes
with the pinned known_hosts, in the playbook or a connection task it includes), or
it never logs in over SSH (connection: local).
"""

from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
PLAYBOOKS = ROOT / "orchestration/ansible/playbooks"
RUN = re.compile(r"^\t@?(\$\(PINNED_PLAYBOOK\)|ansible-playbook)\s.*?(?:\$\(ANSIBLE_PLAYBOOK_DIR\)/|orchestration/ansible/playbooks/)"
                 r"([\w-]+\.yml)", re.M)


def pins_itself(playbook: Path) -> bool:
    text = playbook.read_text()
    if re.search(r"^\s*connection:\s*local\b", text, re.M):
        return True
    sources = [text] + [(PLAYBOOKS / name).read_text()
                        for name in re.findall(r"(tasks/[\w-]+connection\.yml)", text)]
    return any("StrictHostKeyChecking=yes" in source for source in sources)


class HostKeyTests(unittest.TestCase):
    def runs(self):
        text = (ROOT / "Makefile").read_text()
        found = [(how, name) for how, name in RUN.findall(text)]
        self.assertGreater(len(found), 15)
        return found

    def test_every_live_run_checks_host_keys(self):
        unchecked = sorted({name for how, name in self.runs()
                            if how != "$(PINNED_PLAYBOOK)" and not pins_itself(PLAYBOOKS / name)})
        self.assertEqual(unchecked, [], "run these through $(PINNED_PLAYBOOK), or pin the keys in the playbook")

    def test_the_pinned_runs_check_strictly_against_the_pinned_file(self):
        text = (ROOT / "Makefile").read_text()
        # The definition with its continued lines.
        definition = re.search(r"^PINNED_PLAYBOOK = ((?:[^\n]*\\\n)*[^\n]*)", text, re.M).group(1)
        for part in ("ANSIBLE_HOST_KEY_CHECKING=True", "StrictHostKeyChecking=yes",
                     "UserKnownHostsFile=$(abspath $(AGENT_KNOWN_HOSTS))", "GlobalKnownHostsFile=/dev/null"):
            self.assertIn(part, definition)

    def test_a_run_without_pinning_is_found(self):
        self.assertFalse(pins_itself(PLAYBOOKS / "converge-base.yml"))


if __name__ == "__main__":
    unittest.main()
