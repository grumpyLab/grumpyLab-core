"""The toolbox and Remote Control start again after a reboot (roles/agent_host/tasks/autostart.yml)."""

from pathlib import Path
import unittest

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[1]
import configuration  # noqa: E402  (the configuration the tests are given)
ROLE = ROOT / "orchestration/ansible/roles/agent_host"
UNITS = ["grumpylab-toolbox.service", "grumpylab-remote-control.service"]


def render(template, **values):
    environment = jinja2.Environment(undefined=jinja2.StrictUndefined, keep_trailing_newline=True)
    return environment.from_string((ROLE / "templates" / f"{template}.j2").read_text()).render(
        ansible_managed="x", **values)


class AutostartTests(unittest.TestCase):
    def test_the_toolbox_service_only_starts_the_existing_container(self):
        unit = render("grumpylab-toolbox.service", agent_host_toolbox_container="osprey-toolbox")
        self.assertIn("ExecStart=/usr/bin/podman start osprey-toolbox\n", unit)
        self.assertIn("Type=oneshot\n", unit)
        self.assertIn("WantedBy=default.target\n", unit)

    def test_remote_control_runs_in_the_checkout_and_is_tried_again(self):
        unit = render("grumpylab-remote-control.service", agent_host_remote_control_dir="src/osprey")
        self.assertIn("WorkingDirectory=%h/src/osprey\n", unit)
        self.assertIn("ExecStart=%h/.local/bin/claude remote-control\n", unit)
        self.assertIn("Restart=on-failure\n", unit)
        self.assertIn("After=grumpylab-toolbox.service\n", unit)

    def test_both_are_off_by_default_and_enabled_not_started(self):
        defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
        self.assertIs(defaults["agent_host_autostart_toolbox"], False)
        self.assertIs(defaults["agent_host_autostart_remote_control"], False)
        self.assertEqual([entry["unit"] for entry in defaults["_agent_host_autostart"]], UNITS)
        tasks = (ROLE / "tasks/autostart.yml").read_text()
        # Enabled by a link in default.target.wants, as systemctl --user enable does; never started here.
        self.assertIn("default.target.wants/{{ item.unit }}", tasks)
        self.assertNotIn("systemd_service", tasks)
        self.assertNotIn("state: started", tasks)

    def test_it_comes_after_claude_and_before_the_credentials(self):
        names = [t.get("ansible.builtin.import_tasks") for t in yaml.safe_load((ROLE / "tasks/main.yml").read_text())]
        self.assertEqual(names.index("autostart.yml"), names.index("claude.yml") + 1)
        self.assertLess(names.index("autostart.yml"), names.index("credentials.yml"))

    def test_this_lab_turns_both_on(self):
        config = yaml.safe_load((configuration.path("metadata/config/private/agent-hosts.yaml")).read_text())
        self.assertIs(config["agent_host_autostart_toolbox"], True)
        self.assertIs(config["agent_host_autostart_remote_control"], True)
        self.assertTrue(config["agent_host_github_checkouts"])


if __name__ == "__main__":
    unittest.main()
