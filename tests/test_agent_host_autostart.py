"""The toolbox and Remote Control start again after a reboot (roles/agent_host/tasks/autostart.yml)."""

import getpass
import grp
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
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
        self.assertNotIn("Environment=", unit)

    def test_remote_control_sessions_get_the_configuration_folder(self):
        """grumpyLab-core#165: the sessions run under systemd, which reads no login profile."""
        unit = render("grumpylab-remote-control.service", agent_host_remote_control_dir="src/osprey",
                      agent_host_config_dir="/home/agent/src/osprey-config")
        self.assertIn("\nEnvironment=GRUMPYLAB_CONFIG_DIR=/home/agent/src/osprey-config\n", unit)
        unit = render("grumpylab-remote-control.service", agent_host_remote_control_dir="src/osprey",
                      agent_host_config_dir="/srv/50%off")
        self.assertIn("\nEnvironment=GRUMPYLAB_CONFIG_DIR=/srv/50%%off\n", unit)

    def test_the_path_is_checked_before_the_unit_is_written(self):
        tasks = [t.get("ansible.builtin.import_tasks") for t in yaml.safe_load((ROLE / "tasks/main.yml").read_text())]
        self.assertLess(tasks.index("config-dir.yml"), tasks.index("autostart.yml"))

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
        self.assertLess(names.index("claude.yml"), names.index("autostart.yml"))
        self.assertLess(names.index("autostart.yml"), names.index("credentials.yml"))

    def test_this_lab_turns_both_on(self):
        config = yaml.safe_load((configuration.path("metadata/config/private/agent-hosts.yaml")).read_text())
        self.assertIs(config["agent_host_autostart_toolbox"], True)
        self.assertIs(config["agent_host_autostart_remote_control"], True)
        self.assertTrue(config["agent_host_github_checkouts"])


class AutostartPlayTests(unittest.TestCase):
    """The tasks in a real play against a home folder of the test's own (grumpyLab-config-private#362)."""

    def setUp(self):
        if not shutil.which("ansible-playbook"):
            self.skipTest("needs ansible-playbook")
        self.user = getpass.getuser()
        try:
            grp.getgrnam(self.user)
        except KeyError:
            self.skipTest(f"the tasks set the group {self.user!r}, which this machine lacks")
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        self.home = self.folder / "home"
        self.home.mkdir()

    def run_tasks(self, *options):
        play = [{"hosts": "localhost", "gather_facts": False, "tasks": [{
            "ansible.builtin.include_role": {"name": "agent_host", "tasks_from": "autostart"}}]}]
        (self.folder / "play.yml").write_text(json.dumps(play))
        (self.folder / "vars.json").write_text(json.dumps({
            "agent_host_home": str(self.home), "agent_host_user": self.user,
            "agent_host_autostart_toolbox": True, "agent_host_autostart_remote_control": False}))
        (self.folder / "ansible.cfg").write_text(f"[defaults]\nroles_path = {ROLE.parent}\n")
        run = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", "-e", "@vars.json", *options,
                              "play.yml"], cwd=self.folder, capture_output=True, text=True,
                             env={**os.environ, "ANSIBLE_CONFIG": str(self.folder / "ansible.cfg"),
                                  "ANSIBLE_NOCOLOR": "1"})
        return run.returncode, " ".join((run.stdout + run.stderr).split())

    def mode(self, relative):
        return stat.S_IMODE((self.home / relative).stat().st_mode)

    def test_check_mode_on_a_new_host_runs_to_the_end(self):
        # The unit files don't exist yet: the link is reported, not refused.
        code, shown = self.run_tasks("--check")
        self.assertEqual(code, 0, shown)
        self.assertIn("Enable the ones that are on", shown)
        self.assertRegex(shown, r"changed=[1-9]")
        self.assertFalse((self.home / ".config").exists())

    def test_the_folders_stay_private(self):
        (self.home / ".config").mkdir(mode=0o700)
        code, shown = self.run_tasks()
        self.assertEqual(code, 0, shown)
        for relative in (".config", ".config/systemd", ".config/systemd/user",
                         ".config/systemd/user/default.target.wants"):
            self.assertEqual(self.mode(relative), 0o700, relative)
        link = self.home / ".config/systemd/user/default.target.wants/grumpylab-toolbox.service"
        self.assertTrue(link.is_symlink() and link.resolve().is_file())
        self.assertFalse((self.home / ".config/systemd/user/default.target.wants/"
                          "grumpylab-remote-control.service").exists())
        code, shown = self.run_tasks()
        self.assertEqual(code, 0, shown)
        self.assertIn("changed=0", shown)


if __name__ == "__main__":
    unittest.main()
