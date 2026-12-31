"""The guest agent's file reads end with the first converge (role qemu_guest_agent, docs/specifications/access-specification.md#guest-file-reads)."""

from pathlib import Path
import sys
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import ansible_play  # noqa: E402

ROLE = ROOT / "orchestration/ansible/roles/qemu_guest_agent"
BASE = ROOT / "orchestration/ansible/playbooks/converge-base.yml"
VENDOR = ROOT / "metadata/virtual-machines/images/snippets/template-vendor.yaml"


def load(path):
    return yaml.safe_load(path.read_text())


def flat(tasks):
    for task in tasks:
        yield task
        yield from flat(task.get("block", []))


@unittest.skipUnless(ansible_play.AVAILABLE, "needs ansible-playbook")
class GuestFileReadTests(unittest.TestCase):
    def setUp(self):
        self.variables = {**load(ROLE / "defaults/main.yml"), **load(ROLE / "vars/main.yml")}
        self.block = load(ROLE / "tasks/main.yml")[0]
        self.tasks = {task["name"]: task for task in flat([self.block])}

    def content(self, task, **settings):
        [(ok, text)] = ansible_play.play_render([({**self.variables, **settings}, self.tasks[task]["ansible.builtin.copy"]["content"])])
        self.assertTrue(ok, text)
        return text

    def test_reads_are_blocked_unless_a_setting_says_otherwise(self):
        for task, line in (("Write the agent's configuration", "block-rpcs=guest-file-open,guest-file-read"),
                           ("Write our list", ",guest-file-open,guest-file-read\"")):
            with self.subTest(task):
                self.assertIn(line, self.content(task))
                self.assertNotIn("guest-file-open", self.content(task, qemu_guest_agent_block_file_reads=False))

    def test_the_way_in_without_ssh_stays_on_debian(self):
        self.assertNotIn("guest-exec", self.content("Write the agent's configuration"))

    def test_without_the_block_the_redhat_family_has_the_template_s_list(self):
        files = {entry["path"]: entry["content"] for entry in load(VENDOR)["write_files"]}
        for task in ("Write our list", "Let our list replace the distribution's"):
            path = self.tasks[task]["ansible.builtin.copy"]["dest"]
            with self.subTest(path):
                self.assertEqual(self.content(task, qemu_guest_agent_block_file_reads=False).strip(), files[path].strip())

    def test_a_changed_setting_restarts_the_agent_at_once(self):
        [handler] = load(ROLE / "handlers/main.yml")
        for task in self.tasks.values():
            if "ansible.builtin.copy" in task:
                self.assertEqual(task["notify"], handler["name"])
        self.assertEqual(list(self.tasks.values())[-1]["ansible.builtin.meta"], "flush_handlers")

    def test_only_a_guest_is_touched(self):
        def runs(kind, role):
            facts = {"virtualization_type": kind, "virtualization_role": role}
            return all(ansible_play.templar_condition({"ansible_facts": facts}, condition) for condition in self.block["when"])
        self.assertTrue(runs("kvm", "guest"))
        self.assertFalse(runs("kvm", "host"))  # a hypervisor on bare metal
        self.assertFalse(runs("NA", "NA"))

    def test_the_base_leaves_the_reads_on_only_in_sandbox_guests(self):
        roles = [role for play in load(BASE) for role in play.get("roles", []) if isinstance(role, dict)]
        [setting] = [role["qemu_guest_agent_block_file_reads"] for role in roles if role["role"] == "qemu_guest_agent"]
        for variables, blocked in (({}, True), ({"sandbox_guest": False}, True), ({"sandbox_guest": True}, False)):
            with self.subTest(variables):
                self.assertEqual(ansible_play.templar_render(variables, setting), blocked)


if __name__ == "__main__":
    unittest.main()
