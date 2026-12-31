"""Every live Ansible run from the Makefile accepts only pinned host keys.

ansible.cfg refuses a host without a pinned key. The configuration's pinned file reaches
a run through PINNED_PLAYBOOK or PINNED_ANSIBLE, or its playbook names it itself
(StrictHostKeyChecking=yes with the pinned known_hosts, in the playbook or a connection
task it includes), or it never logs in over SSH (connection: local).

A strict run also shares no SSH connection with another run, because a key is checked only
when a connection is opened (docs/specifications/technical-specification.md#ssh-host-keys-in-ansible-runs).
"""

import configparser
import importlib.util
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest

import yaml

import configuration  # the configuration the tests are given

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
    def test_ansible_checks_host_keys_by_default_and_never_asks(self):
        settings = configparser.ConfigParser(interpolation=None)
        settings.read(ROOT / "orchestration/ansible/ansible.cfg")
        self.assertTrue(settings.getboolean("defaults", "host_key_checking"))
        self.assertEqual(settings["ssh_connection"]["ssh_common_args"], "-o StrictHostKeyChecking=yes")

    def test_a_single_module_uses_the_pinned_keys_too(self):
        text = (ROOT / "Makefile").read_text()
        self.assertEqual(re.findall(r"(?m)^\t@?ansible\s.*", text), [], "run it through $(PINNED_ANSIBLE)")
        configuration.live_copy(self)  # the target refuses an example configuration, also with -n
        shown = subprocess.run(["make", "-n", "podman-logs"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
        [line] = [line for line in shown.splitlines() if "journalctl" in line]
        for part in ("ANSIBLE_HOST_KEY_CHECKING=True ansible -i ", "-o StrictHostKeyChecking=yes -o UserKnownHostsFile=/", OWN):
            self.assertIn(part, line)

    @unittest.skipUnless(importlib.util.find_spec("ansible"), "needs ansible-core")
    def test_ansible_accepts_both_pinned_command_lines(self):
        """Read by Ansible's own parsers, which run nothing: `ansible` has an option -o of its own."""
        from ansible.cli.adhoc import AdHocCLI
        from ansible.cli.playbook import PlaybookCLI
        configuration.live_copy(self)
        for target, program, cli in (("podman-logs", "ansible", AdHocCLI), ("ansible-ping-private", "ansible", AdHocCLI),
                                     ("podman-validate", "ansible-playbook", PlaybookCLI)):
            with self.subTest(target=target):
                shown = subprocess.run(["make", "-n", target], cwd=ROOT, capture_output=True, text=True, check=True).stdout
                [line] = [line for line in shown.replace("\\\n", " ").splitlines() if " --ssh-common-args" in line]
                words = shlex.split(line.split("ANSIBLE_HOST_KEY_CHECKING=True ", 1)[1])
                self.assertEqual(words[0], program)
                parser = cli(words)
                parser.init_parser()
                options = parser.parser.parse_args(words[1:])
                self.assertRegex(options.ssh_common_args, r"^-o StrictHostKeyChecking=yes -o UserKnownHostsFile=/\S+/known_hosts "
                                                          r"-o GlobalKnownHostsFile=/dev/null$")

    def test_a_missing_file_of_pinned_keys_is_named_before_anything_runs(self):
        configuration.live_copy(self)  # and any Ansible program that is started fails
        with tempfile.TemporaryDirectory() as tmp:
            empty = Path(tmp) / "empty"
            empty.touch()
            for path in (empty, Path(tmp) / "missing"):
                for target in ("proxmox-converge", "ansible-validate-proxmox", "agent-access-bootstrap", "sandbox-host-converge"):
                    with self.subTest(target=target, path=path.name):
                        done = subprocess.run(["make", target, f"AGENT_KNOWN_HOSTS={path}", "PROXMOX_LIMIT=node01"], cwd=ROOT, capture_output=True, text=True)
                        self.assertNotEqual(done.returncode, 0)
                        self.assertIn(f"No pinned SSH host keys: {path} is missing or empty", done.stderr)
                        self.assertNotIn("no fake for", done.stderr)
        text = (ROOT / "Makefile").read_text()
        self.assertIn("PINNED_PLAYBOOK = $(PINNED_KEYS_THERE) && ", text)
        # Each target whose playbook names the pinned file itself checks for it on a line of its own.
        own = [name for how, name in self.runs() if how != "$(PINNED_PLAYBOOK)" and not
               re.search(r"^\s*connection:\s*local\b", (PLAYBOOKS / name).read_text(), re.M)]
        self.assertEqual(text.count("\t@$(PINNED_KEYS_THERE)\n"), len(own), own)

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

    def test_every_script_with_strict_ssh_options_asks_ansible_for_the_check_too(self):
        """Without it Ansible puts StrictHostKeyChecking=no ahead of the script's options, and ssh takes the first."""
        texts = {path.name: path.read_text(errors="replace") for path in (ROOT / "scripts").iterdir() if path.is_file()}
        # The guard reads other programs' commands and runs none.
        strict = {name for name, text in texts.items() if name != "agent-guard"
                  and ("--ssh-common-args" in text or '"ansible_ssh_common_args"' in text)}
        self.assertLessEqual({"agent-access-sudo", "proxmox-patch-apply", "pve_templates.py", "sandbox_converge.py"}, strict)
        asks = re.compile(r'"ANSIBLE_HOST_KEY_CHECKING"(?:: |\] = )"True"|ANSIBLE_HOST_KEY_CHECKING=True')
        self.assertEqual(sorted(name for name in strict if not asks.search(texts[name])), [])

    def test_a_run_without_pinning_is_found(self):
        self.assertFalse(pins_itself(PLAYBOOKS / "converge-base.yml"))


OWN = "vars/own-connections.yml"
FOLDER = "lookup('grumpylab_run_folder')"
# How a file asks Ansible for strict checking: the variable, the environment, or the options,
# in a playbook also on the lines that follow ansible_ssh_common_args.
STRICT = re.compile(r'ansible_host_key_checking: true|ANSIBLE_HOST_KEY_CHECKING=True|--ssh-common-args'
                    r'|"ansible_host_key_checking": True'
                    r'|ansible_ssh_common_args:[^\n]*(?:\n\s+-o [^\n]*)*?StrictHostKeyChecking=yes')


class OwnConnectionTests(unittest.TestCase):
    def test_each_way_to_ask_for_strict_checking_is_found(self):
        for text in ("    ansible_host_key_checking: true\n", "\tANSIBLE_HOST_KEY_CHECKING=True ansible -i x all\n",
                     '    command += ["--ssh-common-args", options]\n', 'run --ssh-common-args "$options" play.yml\n',
                     "    ansible_ssh_common_args: -o StrictHostKeyChecking=yes\n",
                     "    ansible_ssh_common_args: >-\n      -o IdentitiesOnly=yes\n      -o StrictHostKeyChecking=yes\n"):
            with self.subTest(text=text):
                self.assertRegex(text, STRICT)
        # A plain ssh command in a task is no Ansible connection.
        self.assertNotRegex("    ansible_ssh_common_args: -o IdentitiesOnly=yes\n  tasks:\n"
                            "    - command: ssh -o StrictHostKeyChecking=yes host true\n", STRICT)

    def test_every_strict_place_keeps_its_connections_to_itself(self):
        """Every file that asks Ansible for strict checking, found by its text, so that a new one is found too."""
        files = [ROOT / "Makefile", *PLAYBOOKS.rglob("*.yml"),
                 *(path for path in (ROOT / "scripts").iterdir() if path.is_file() and path.name != "agent-guard")]
        found = {str(path.relative_to(ROOT)): text for path in files if STRICT.search(text := path.read_text(errors="replace"))}
        self.assertGreaterEqual(len(found), 9, sorted(found))
        shared = sorted(name for name, text in found.items()
                        if OWN not in text and FOLDER not in text and "-o ControlPath=none" not in text)
        self.assertEqual(shared, [], f"add -e @.../{OWN}, or ansible_control_path_dir with the same lookup")

    @unittest.skipUnless(shutil.which("ansible-playbook"), "needs ansible-playbook")
    def test_one_private_folder_per_run(self):
        """All tasks, hosts and workers of a run get the same folder; the next run gets another; it is gone at the end."""
        play = [{"hosts": "all", "gather_facts": False, "strategy": "free", "tasks": [
            {"ansible.builtin.shell": "echo {{ ansible_control_path_dir }} $(stat -c %a {{ ansible_control_path_dir }}) >> {{ out }}",
             "loop": [1, 2]},
            {"ansible.builtin.shell": "echo {{ ansible_control_path_dir }} 700 >> {{ out }}", "delegate_to": "localhost"}]}]
        folders = []
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "play.yml").write_text(yaml.safe_dump(play))
            for run in ("one", "two"):
                out = Path(tmp) / run
                done = subprocess.run(["ansible-playbook", "-i", "a,b,c,", "-c", "local", "-e", f"@{PLAYBOOKS / OWN}",
                                       "-e", f"out={out}", f"{tmp}/play.yml"], capture_output=True, text=True,
                                      env={**os.environ, "ANSIBLE_CONFIG": str(ROOT / "orchestration/ansible/ansible.cfg")})
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                lines = out.read_text().splitlines()
                self.assertEqual(len(lines), 9)
                [line] = set(lines)
                folder, mode = line.split()
                self.assertEqual(mode, "700")
                self.assertFalse(Path(folder).exists())
                folders.append(folder)
        self.assertNotEqual(*folders)

    @unittest.skipUnless(importlib.util.find_spec("ansible"), "needs ansible-core")
    def test_a_path_too_long_for_a_socket_gets_a_short_folder(self):
        spec = importlib.util.spec_from_file_location("run_folder", ROOT / "orchestration/ansible/plugins/lookup/grumpylab_run_folder.py")
        plugin = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(plugin)
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(plugin.run_folder("/short/one", tmp), "/short/one")
            long = "/" + "x" * plugin.MAX_FOLDER
            folder = plugin.run_folder(long, tmp)
            self.assertEqual(plugin.run_folder(long, tmp), folder)
            self.assertEqual(Path(folder).stat().st_mode & 0o777, 0o700)
            self.assertLessEqual(len(folder) - len(tmp), 30)
            Path(folder).chmod(0o755)  # not private: refused
            with self.assertRaises(plugin.AnsibleError):
                plugin.run_folder(long, tmp)


if __name__ == "__main__":
    unittest.main()
