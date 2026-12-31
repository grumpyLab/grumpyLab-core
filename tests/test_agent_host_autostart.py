# check-fast: slow (105 s)
"""The toolbox and Remote Control start again after a reboot (roles/agent_host/tasks/autostart.yml)."""

import ast
import getpass
import grp
import json
import os
import re
from pathlib import Path
import shlex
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
        self.assertIn("ExecStart=%h/.local/bin/claude remote-control --permission-mode auto\n", unit)
        self.assertIn("Restart=on-failure\n", unit)
        self.assertIn("After=grumpylab-toolbox.service\n", unit)
        self.assertNotIn("Environment=", unit)

    def test_remote_control_sessions_start_in_auto_and_nothing_weaker(self):
        """grumpyLab-core#189: new sessions the service starts run in Auto."""
        unit = render("grumpylab-remote-control.service", agent_host_remote_control_dir="src/osprey",
                      agent_host_config_dir="/home/agent/src/osprey-config")
        [execstart] = [line for line in unit.splitlines() if line.startswith("ExecStart=")]
        words = execstart.split("=", 1)[1].split()
        # The mode comes after remote-control: a flag before it isn't passed to the sessions.
        self.assertEqual(words, ["%h/.local/bin/claude", "remote-control", "--permission-mode", "auto"])
        for weaker in ("bypassPermissions", "dangerously", "dontAsk", "--settings"):
            self.assertNotIn(weaker, unit)
        # Fixed in the template, not taken from a variable a configuration could set.
        template = (ROLE / "templates/grumpylab-remote-control.service.j2").read_text()
        self.assertIn("ExecStart=%h/.local/bin/claude remote-control --permission-mode auto\n", template)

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
        # A systemctl that records its arguments: the play reaches no real systemd.
        fake = self.folder / "bin"
        fake.mkdir(exist_ok=True)
        (fake / "systemctl").write_text(f"#!/bin/sh\necho \"$*\" >> {self.folder / 'systemctl.log'}\n")
        (fake / "systemctl").chmod(0o755)
        run = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", "-e", "@vars.json", *options,
                              "play.yml"], cwd=self.folder, capture_output=True, text=True,
                             env={**os.environ, "ANSIBLE_CONFIG": str(self.folder / "ansible.cfg"),
                                  "ANSIBLE_NOCOLOR": "1", "PATH": f"{fake}:{os.environ['PATH']}"})
        return run.returncode, " ".join((run.stdout + run.stderr).split())

    def systemctl_calls(self):
        log = self.folder / "systemctl.log"
        return log.read_text().splitlines() if log.exists() else []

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

    def test_a_changed_unit_is_reloaded_never_restarted(self):
        """grumpyLab-core#189: without a reload, a restart would run the old command line."""
        code, shown = self.run_tasks("--check")
        self.assertEqual(code, 0, shown)
        self.assertEqual(self.systemctl_calls(), [])  # a preview reloads nothing
        code, shown = self.run_tasks()
        self.assertEqual(code, 0, shown)
        self.assertEqual(self.systemctl_calls(), [f"--user --machine={self.user}@.host daemon-reload"])
        code, shown = self.run_tasks()  # nothing changed: no reload
        self.assertEqual(code, 0, shown)
        self.assertEqual(len(self.systemctl_calls()), 1)
        unit = self.home / ".config/systemd/user/grumpylab-remote-control.service"
        unit.write_text(unit.read_text().replace(" --permission-mode auto", ""))
        code, shown = self.run_tasks()  # the unit is written again, then reloaded
        self.assertEqual(code, 0, shown)
        self.assertIn("--permission-mode auto", unit.read_text())
        self.assertEqual(len(self.systemctl_calls()), 2)
        for call in self.systemctl_calls():
            self.assertNotRegex(call, r"\b(start|restart|stop|enable)\b")


class FirstUseWarningTests(unittest.TestCase):
    """The converge names a host whose Remote Control waits for its first-use question (grumpyLab-core#168)."""

    QUESTION = "Enable Remote Control? (y/n)"

    def setUp(self):
        if not shutil.which("ansible-playbook"):
            self.skipTest("needs ansible-playbook")
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)

    def run_check(self, state, journal, *options):
        # What the host would answer is given as the registered result: extra vars win over it.
        play = [{"hosts": "localhost", "gather_facts": False, "tasks": [{
            "ansible.builtin.include_role": {"name": "agent_host", "tasks_from": "remote-control-check"}}]}]
        (self.folder / "play.yml").write_text(json.dumps(play))
        (self.folder / "vars.json").write_text(json.dumps({
            "agent_host_user": "nobody-here", "agent_host_remote_control_dir": "src/osprey",
            "agent_host_remote_control_read": {"results": [{"stdout": state}, {"stdout": journal}]}}))
        (self.folder / "ansible.cfg").write_text(f"[defaults]\nroles_path = {ROLE.parent}\n")
        run = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", "-e", "@vars.json", *options,
                              "play.yml"], cwd=self.folder, capture_output=True, text=True,
                             env={**os.environ, "ANSIBLE_CONFIG": str(self.folder / "ansible.cfg"),
                                  "ANSIBLE_NOCOLOR": "1"})
        return run.returncode, " ".join((run.stdout + run.stderr).split())

    def test_a_service_failing_on_the_question_is_named_with_the_step(self):
        for state in ("ActiveState=activating", "ActiveState=failed"):
            with self.subTest(state=state):
                code, shown = self.run_check(state, f"Starting...\n{self.QUESTION}\n")
                self.assertEqual(code, 0, shown)
                self.assertIn("warning: localhost: grumpylab-remote-control.service is failing", shown)
                self.assertIn("cd ~/src/osprey && ~/.local/bin/claude remote-control, answer y", shown)

    def test_no_warning_once_it_runs_or_without_the_question(self):
        for state, journal in (("ActiveState=active", self.QUESTION), ("ActiveState=failed", "network error"),
                               ("", "")):
            with self.subTest(state=state, journal=journal):
                code, shown = self.run_check(state, journal)
                self.assertEqual(code, 0, shown)
                self.assertNotIn("warning: localhost", shown)

    def test_it_runs_in_check_mode_and_changes_nothing(self):
        code, shown = self.run_check("ActiveState=activating", self.QUESTION, "--check")
        self.assertEqual(code, 0, shown)
        self.assertIn("warning: localhost", shown)
        self.assertIn("changed=0", shown)

    def test_it_only_reads_and_only_when_remote_control_is_on(self):
        tasks = yaml.safe_load((ROLE / "tasks/remote-control-check.yml").read_text())
        read = tasks[0]
        self.assertEqual(read["changed_when"], False)
        self.assertEqual(read["failed_when"], False)
        self.assertEqual(read["check_mode"], False)
        self.assertEqual([argv[0] for argv in read["loop"]], ["systemctl", "journalctl"])
        self.assertIn("show", read["loop"][0])
        autostart = yaml.safe_load((ROLE / "tasks/autostart.yml").read_text())
        step = next(t for t in autostart if t.get("ansible.builtin.import_tasks") == "remote-control-check.yml")
        self.assertEqual(step["when"], "agent_host_autostart_remote_control | bool")

    def test_the_runbook_reloads_before_the_restart_and_checks_a_new_session(self):
        """grumpyLab-core#189: a restart without a reload runs the old command line."""
        runbook = (ROOT / "docs/runbooks/converge-agent-host.md").read_text()
        reload = runbook.index("systemctl --user daemon-reload\n")
        self.assertLess(reload, runbook.index("systemctl --user restart grumpylab-remote-control.service"))
        self.assertIn("start a fresh session on each host", runbook)

    def test_the_runbook_gives_the_full_path(self):
        runbook = (ROOT / "docs/runbooks/converge-agent-host.md").read_text()
        self.assertIn("~/.local/bin/claude remote-control", runbook)
        self.assertIn(self.QUESTION, runbook)


if __name__ == "__main__":
    unittest.main()


class WorkspaceTests(unittest.TestCase):
    """Sessions open in the folder that holds the checkouts (grumpyLab-core#166, tasks/workspace.yml)."""

    def test_sessions_open_in_the_checkouts_parent_by_default(self):
        defaults = (ROLE / "defaults/main.yml").read_text()
        self.assertIn("agent_host_remote_control_dir: \"{{ (agent_host_github_checkouts | first).path | dirname", defaults)

    def test_the_folder_is_prepared_before_the_service_is_installed(self):
        tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        names = [t.get("ansible.builtin.import_tasks") for t in tasks]
        self.assertLess(names.index("workspace.yml"), names.index("autostart.yml"))
        workspace = next(t for t in tasks if t.get("ansible.builtin.import_tasks") == "workspace.yml")
        self.assertEqual(workspace["when"], "agent_host_autostart_remote_control | bool")

    def test_claude_md_only_imports_the_checkouts_in_the_folder(self):
        environment = jinja2.Environment(undefined=jinja2.StrictUndefined, keep_trailing_newline=True)
        environment.filters.update(dirname=os.path.dirname, basename=os.path.basename)
        text = environment.from_string((ROLE / "templates/workspace-CLAUDE.md.j2").read_text()).render(
            ansible_managed="x", agent_host_remote_control_dir="src/osprey",
            agent_host_github_checkouts=[{"path": "src/osprey/osprey-config"}, {"path": "src/osprey/osprey-core"},
                                         {"path": "src/elsewhere/other"}])
        imports = [line for line in text.splitlines() if line.startswith("@")]
        self.assertEqual(imports, ["@osprey-config/AGENTS.md", "@osprey-core/AGENTS.md"])

    def test_the_playbook_takes_the_permissions_from_the_core(self):
        playbook = (ROOT / "orchestration/ansible/playbooks/converge-agent-host.yml").read_text()
        self.assertIn('agent_host_workspace_settings_src: "{{ agent_host_repo }}/.claude/settings.json"', playbook)
        workspace = (ROLE / "tasks/workspace.yml").read_text()
        self.assertIn(".permissions }}", workspace)
        self.assertNotIn("hooks", workspace.split("Give sessions the core's permissions")[1].split("- name:")[0])


class TrustTaskTests(unittest.TestCase):
    def task(self):
        tasks = yaml.safe_load((ROLE / "tasks/workspace.yml").read_text())
        return next(t for t in tasks if t["name"] == "Trust the folder and the checkouts ahead of the first session")

    def command(self, home, check_mode):
        """The task's command as Ansible renders it, with the same filters."""
        environment = jinja2.Environment(undefined=jinja2.StrictUndefined)
        environment.filters.update(quote=shlex.quote, regex_replace=lambda value, pattern, replacement:
                                   re.sub(pattern, replacement, value))
        values = {"agent_host_remote_control_dir": "src/osprey", "agent_host_home": str(home),
                  "agent_host_github_checkouts": [{"path": "src/osprey/osprey-core"},
                                                  {"path": "src/osprey/osprey config"}],
                  "ansible_check_mode": check_mode}
        trust = self.task()
        folders = environment.from_string(trust["vars"]["_agent_host_trusted"]).render(values)
        values["_agent_host_trusted"] = ast.literal_eval(folders)
        return environment.from_string(trust["ansible.builtin.script"]["cmd"]).render(values)

    def test_the_folder_and_every_checkout_are_trusted_under_the_home(self):
        self.assertEqual(self.task()["become_user"], "{{ agent_host_user }}")
        command = shlex.split(self.command("/home/agent", False))
        self.assertEqual(command, ["claude-trust-folder", "/home/agent/src/osprey", "/home/agent/src/osprey/osprey-core",
                                   "/home/agent/src/osprey/osprey config"])

    def test_check_mode_is_one_line_and_writes_nothing(self):
        """grumpyLab-core#183: --check landed on a line of its own, after a run that wrote."""
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            command = self.command(home, True)
            self.assertNotIn("\n", command)
            words = shlex.split(command)
            self.assertEqual(words[:2], ["claude-trust-folder", "--check"])
            run = subprocess.run(["python3", "-I", str(ROLE / "files" / words[0]), *words[1:]], capture_output=True,
                                 text=True, env={"HOME": str(home), "PATH": os.environ["PATH"]}, check=False)
            self.assertEqual((run.returncode, run.stdout.strip()), (0, "changed"), run.stderr)
            self.assertFalse((home / ".claude.json").exists())
            # The real run writes what the preview said it would.
            command = shlex.split(self.command(home, False))
            subprocess.run(["python3", "-I", str(ROLE / "files" / command[0]), *command[1:]], check=True,
                           capture_output=True, env={"HOME": str(home), "PATH": os.environ["PATH"]})
            self.assertEqual(len(json.loads((home / ".claude.json").read_text())["projects"]), 3)


class TrustFolderTests(unittest.TestCase):
    SCRIPT = ROLE / "files/claude-trust-folder"

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.settings = self.home / ".claude.json"

    def run_script(self, *args):
        result = subprocess.run(["python3", "-I", str(self.SCRIPT), *args], capture_output=True, text=True,
                                env={"HOME": str(self.home), "PATH": os.environ["PATH"]}, check=False)
        return result

    def folder(self, relative):
        return str(self.home / relative)

    def test_marks_the_folder_and_keeps_the_rest(self):
        self.settings.write_text(json.dumps({"userID": "u", "projects": {"/x": {"allowedTools": []}}}))
        osprey = self.folder("src/osprey")
        self.assertEqual(self.run_script(osprey).stdout.strip(), "changed")
        data = json.loads(self.settings.read_text())
        self.assertIs(data["projects"][osprey]["hasTrustDialogAccepted"], True)
        self.assertEqual(data["userID"], "u")
        self.assertEqual(data["projects"]["/x"], {"allowedTools": []})
        self.assertEqual(stat.S_IMODE(self.settings.stat().st_mode), 0o600)
        self.assertEqual(self.run_script(osprey).stdout.strip(), "unchanged")

    def test_creates_the_file_when_there_is_none(self):
        self.assertEqual(self.run_script(self.folder("src/osprey") + "/").stdout.strip(), "changed")
        self.assertIn(self.folder("src/osprey"), json.loads(self.settings.read_text())["projects"])

    def test_check_writes_nothing(self):
        self.assertEqual(self.run_script(self.folder("src/osprey"), "--check").stdout.strip(), "changed")
        self.assertFalse(self.settings.exists())

    def test_refuses_a_relative_folder(self):
        self.assertNotEqual(self.run_script("src/osprey").returncode, 0)

    def test_the_folder_and_every_checkout_in_one_write(self):
        """grumpyLab-core#177: a checkout's record also covers its worktrees."""
        folders = [self.folder("src/osprey"), self.folder("src/osprey/osprey-core"),
                   self.folder("src/osprey/osprey-config")]
        self.assertEqual(self.run_script(*folders).stdout.strip(), "changed")
        projects = json.loads(self.settings.read_text())["projects"]
        self.assertEqual(sorted(projects), sorted(folders))
        self.assertTrue(all(projects[f]["hasTrustDialogAccepted"] is True for f in folders))
        self.assertEqual(self.run_script(*folders).stdout.strip(), "unchanged")
        # One more checkout is a change; the others stay as they are.
        self.assertEqual(self.run_script(*folders, self.folder("src/osprey/other")).stdout.strip(), "changed")

    def test_trusts_nothing_outside_the_home(self):
        for outside in ("/home/someone-else/src", "/", "/tmp/x", str(self.home), self.folder("src/../../x")):
            with self.subTest(outside=outside):
                result = self.run_script(self.folder("src/osprey"), outside)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(self.settings.exists())


class WorkspacePathTests(unittest.TestCase):
    """The folder check of tasks/workspace.yml, as Ansible's match evaluates it (re.match)."""

    def pattern(self):
        tasks = yaml.safe_load((ROLE / "tasks/workspace.yml").read_text())
        condition = tasks[0]["ansible.builtin.assert"]["that"][0]
        literal = condition.split("is match(", 1)[1].rsplit(")", 1)[0]
        return jinja2.Environment().from_string("{{ " + literal + " }}").render()

    def test_a_folder_under_the_home_passes(self):
        for folder in ("src/grumpyLab", "src", "work/osprey-org"):
            with self.subTest(folder=folder):
                self.assertIsNotNone(re.match(self.pattern(), folder))

    def test_absolute_or_unsafe_folders_fail(self):
        for folder in ("/home/agent/src", "src/a b", "src/$HOME", "src/`x`", "src/'x'", ""):
            with self.subTest(folder=folder):
                self.assertIsNone(re.match(self.pattern(), folder))
