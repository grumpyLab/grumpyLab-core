"""The base exempts the jump hosts from sshd's per-source penalties (common_baseline)."""

from pathlib import Path
import unittest

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[1]
import configuration  # noqa: E402  (the configuration the tests are given)
ROLE = ROOT / "orchestration/ansible/roles/common_baseline"


def load(path: Path):
    return yaml.safe_load(path.read_text())


class PenaltyExemptTests(unittest.TestCase):
    def test_the_base_passes_the_jump_sources(self):
        [play] = [p for p in load(ROOT / "orchestration/ansible/playbooks/converge-base.yml") if "roles" in p]
        value = play["vars"]["common_baseline_ssh_penalty_exempt"]
        self.assertIn("agent_accounts_private_file", play["vars"]["base_agent_access"])
        self.assertIn("metadata/config/private/agent-access.yaml", play["vars"]["agent_accounts_private_file"])
        self.assertIn("base_agent_access.agent_access_key_sources", value)
        sources = load(configuration.path("metadata/config/private/agent-access.yaml"))["agent_access_key_sources"]
        self.assertGreater(len(sources), 0)

    def test_nothing_is_written_without_sources_or_on_an_older_sshd(self):
        self.assertEqual(load(ROLE / "defaults/main.yml")["common_baseline_ssh_penalty_exempt"], [])
        [include] = [t for t in load(ROLE / "tasks/main.yml") if t.get("ansible.builtin.include_tasks") == "ssh-penalties.yml"]
        self.assertEqual(include["when"], "common_baseline_ssh_penalty_exempt | length > 0")
        probe, write = load(ROLE / "tasks/ssh-penalties.yml")
        self.assertEqual(probe["ansible.builtin.command"]["argv"][:2], ["/usr/sbin/sshd", "-T"])
        self.assertFalse(probe["check_mode"])
        self.assertEqual(write["when"], "'persourcepenaltyexemptlist ' in common_baseline_sshd_settings.stdout")

    def test_the_file_is_checked_by_sshd_and_reloads_it(self):
        _, write = load(ROLE / "tasks/ssh-penalties.yml")
        self.assertEqual(write["ansible.builtin.copy"]["validate"], "/usr/sbin/sshd -t -f %s")
        self.assertEqual(write["notify"], "Reload sshd")
        self.assertTrue(load(ROLE / "defaults/main.yml")["common_baseline_ssh_penalty_exempt_path"]
                        .startswith("/etc/ssh/sshd_config.d/"))
        [handler] = [h for h in load(ROLE / "handlers/main.yml") if h["name"] == "Reload sshd"]
        self.assertEqual(handler["ansible.builtin.service"]["state"], "reloaded")
        for family, settings in load(ROLE / "defaults/main.yml")["common_baseline_family"].items():
            self.assertIn(settings["ssh_service"], ("ssh", "sshd"), family)

    def test_the_setting_lists_every_source(self):
        _, write = load(ROLE / "tasks/ssh-penalties.yml")
        text = jinja2.Environment(keep_trailing_newline=True).from_string(write["ansible.builtin.copy"]["content"]).render(
            common_baseline_ssh_penalty_exempt=["192.0.2.47", "198.51.100.0/24"])
        self.assertIn("\nPerSourcePenaltyExemptList 192.0.2.47,198.51.100.0/24\n", text)


if __name__ == "__main__":
    unittest.main()
