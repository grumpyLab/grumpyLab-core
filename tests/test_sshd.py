# check-fast: slow (158 s)
"""sshd's settings and root's listed keys: the file's check, what a host gets, and the role with a stand-in for sshd."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ANSIBLE = ROOT / "orchestration/ansible"
sys.path[:0] = [str(ROOT / "scripts"), str(ANSIBLE / "playbooks/filter_plugins")]
import config_check  # noqa: E402
import sshd_config as check  # noqa: E402
from sshd_for_host import sshd_for_host  # noqa: E402

# Made for this test.
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKuT5hZZMuxwYPcptulctJ6KyeJNrsy7XivQLM1c1Tum someone@example"
ONE = {"name": "bastion01", "public_key": KEY, "addresses": ["192.0.2.47", "198.51.100.47"], "hosts": ["managed_linux"]}
OFF = {"PermitRootLogin": "prohibit-password", "PasswordAuthentication": False}
DATA = {"sshd": {"all": OFF, "groups": {"proxmox": {"PasswordAuthentication": None}}, "hosts": {"node02": {"PasswordAuthentication": "yes"}}},
        "root_keys": [ONE]}

# Answers as sshd does: the first value counts, its own ones come last; $LAB/first holds lines that come before all files.
SSHD = r'''#!/bin/sh
echo "$*" $(ls "$LAB/ssh/sshd_config.d") >> "$LAB/asked"
[ "$1" != -t ] || [ ! -e "$LAB/refuses" ] || { echo "Bad configuration option" >&2; exit 255; }
[ "$1" = -T ] || exit 0
user=${3#user=}
{ cat "$LAB/first" "$LAB/ssh/sshd_config.d/00-grumpylab.conf" "$LAB/ssh/sshd_config.d/10-grumpylab-agents.conf" "$LAB/ssh/sshd_config.d/10-grumpylab-agent-host.conf" 2>/dev/null; echo Match; cat "$LAB/own"; } | awk -v "user=${user%%,*}" '
  /^(#|$)/ {next} $1 == "Match" {other = $3 != "" && ($3 ~ /^[*]/ ? index($3 ",", ",!" user ",") : !index("," $3 ",", "," user ",")); next} other {next}
  tolower($1) == "allowusers" {for (i = 2; i <= NF; i++) print "allowusers " $i; next}
  {name = tolower($1); if (!seen[name]++) {$1 = name; print}}'
'''
SYSTEMD = '#!/bin/sh\necho "$(basename "$0") $*" >> "$LAB/systemd"\n[ "$1" != reload ] || [ ! -e "$LAB/no-reload" ]\n'


class FileTests(unittest.TestCase):
    def test_all_then_group_then_host_and_null_leaves_it_to_the_host(self):
        self.assertEqual(sshd_for_host(DATA, "app01", ["managed_linux"]), {"settings": OFF, "root_keys": [{k: ONE[k] for k in ("name", "public_key", "addresses")}]})
        self.assertEqual(sshd_for_host(DATA, "node01", ["proxmox"]), {"settings": {"PermitRootLogin": "prohibit-password"}, "root_keys": []})
        self.assertEqual(sshd_for_host(DATA, "node02", ["proxmox"])["settings"]["PasswordAuthentication"], "yes")
        self.assertEqual(sshd_for_host({}, "app01", []), {"settings": {}, "root_keys": []})

    def test_the_check_refuses_what_is_wrong_and_shows_no_key(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for path, text in ((check.CONFIG, ""), (check.inventory.__globals__["INVENTORY"], yaml.safe_dump(
                    {"all": {"children": {"managed_linux": {"hosts": {"app01": {}, "node02": {}, "bastion01": {}}}, "proxmox": {"hosts": {"node02": {}}}}}}))):
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(text)

            def errors(flow=None, **change):
                (root / check.CONFIG).write_text(yaml.safe_dump({**DATA, **change}, default_flow_style=flow, width=999))
                return " ".join(config_check.check(root, [("**", False, config_check.pattern("**"))]))

            self.assertEqual(errors(), "")
            self.assertIn("can't read root_keys", errors(flow=True))  # right, but not as the sudo grant reads it
            (root / check.HOSTS).parent.mkdir(parents=True)
            (root / check.HOSTS).write_text("host_defaults: {ansible_user: deploy}")
            for users, text in (("[]", "must list"), ("[agent]", "lacks Ansible's login (deploy)"), ("[agent, deploy]", "")):
                (root / check.AGENT_HOSTS).write_text(f"{{agent_host_user: agent, agent_host_ssh_users: {users}}}")
                self.assertIn(text, errors())
            self.assertEqual(errors(), "")
            private = "-----BEGIN OPENSSH {0}----- c2VjcmV0".format("PRIVATE" + " KEY")  # as the scans never see it
            for change, text in (({"sshd": {"all": {"PermitRootLogin": "maybe"}}}, "PermitRootLogin"), ({"sshd": {"all": {"Banner": "x"}}}, "Banner"),
                                 ({"sshd": {"hosts": {"app09": {}}}}, "app09 is not in"), ({"root_keys": None}, "expected"),
                                 ({"root_keys": [{**ONE, "public_key": private}]}, "public_key"), ({"root_keys": [{**ONE, "name": private}]}, "plain name"),
                                 ({"root_keys": [{**ONE, "name": "gate01"}]}, "private half"),
                                 ({"root_keys": [{**ONE, "addresses": []}]}, "addresses"), ({"root_keys": [{**ONE, "addresses": ["192.0.2.0/24"]}]}, "addresses"),
                                 ({"root_keys": [{**ONE, "hosts": ["app09"]}]}, "hosts")):
                with self.subTest(change=text):
                    self.assertIn(text, errors(**change))
                    self.assertNotIn("c2VjcmV0", errors(**change))


class RoleTests(unittest.TestCase):
    def setUp(self):
        self.lab = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (self.lab / "ssh/sshd_config.d").mkdir(parents=True)
        (self.lab / "ssh/authorized_keys.d").mkdir()
        (self.lab / "ssh/sshd_config").write_text("Include /etc/ssh/sshd_config.d/*.conf\n")
        self.own("PasswordAuthentication yes\nPermitRootLogin yes\nPubkeyAuthentication yes\nAuthorizedKeysFile .ssh/authorized_keys\nPerSourcePenaltyExemptList none\n")
        for name, text in (("sshd", SSHD), ("systemctl", SYSTEMD), ("systemd-run", SYSTEMD)):
            (self.lab / name).write_text(text)
            (self.lab / name).chmod(0o755)
        self.settings, self.keys = self.lab / "ssh/sshd_config.d/00-grumpylab.conf", self.lab / "ssh/authorized_keys.d/root"

    def own(self, text):
        (self.lab / "own").write_text(text)

    def run_role(self, settings=OFF, keys=(ONE,), *extra, accounts=("agent-ro",), tasks="main", directory=False, allow=None):
        copy = self.lab / "roles/sshd"
        subprocess.run(["cp", "-r", str(ANSIBLE / "roles/sshd"), str(copy.parent) if copy.parent.is_dir() else str(copy.parent.mkdir() or copy.parent)], check=True)
        for name in ("change.yml", "accounts.yml"):
            # Without systemd here: its module gives way to the stand-in, and the files belong to whoever runs the test.
            text = yaml.safe_dump(yaml.safe_load((copy / "tasks" / name).read_text()), sort_keys=False)
            (copy / "tasks" / name).write_text(text.replace("ansible.builtin.systemd_service:\n      name: '{{ sshd_unit }}'\n      state: reloaded",
                                                            "ansible.builtin.command: systemctl reload {{ sshd_unit }}"))
            self.assertIn("command: systemctl reload", (copy / "tasks" / name).read_text())
        values = {"sshd_settings": settings, "sshd_root_keys": list(keys), "sshd_allow_users": allow, "sshd_penalty_exempt": ["192.0.2.47"], "sshd_folder": str(self.lab / "ssh"),
                  "sshd_program": str(self.lab / "sshd"), "sshd_kept": str(self.lab / "kept/before"), "sshd_accounts": list(accounts),
                  "sshd_people_records": [str(self.lab / "people"), str(self.lab / "people-old")], "sshd_people_from_directory": directory,
                  "ansible_facts": {"os_family": "Debian"}, "ansible_user": "deploy", "ansible_python_interpreter": sys.executable}
        (self.lab / "play.yml").write_text(yaml.safe_dump([{"hosts": "all", "gather_facts": False, "connection": "local",
                                                            "tasks": [{"include_role": {"name": "sshd", "tasks_from": tasks}}]}]))
        run = subprocess.run(["ansible-playbook", "-i", "app01,", str(self.lab / "play.yml"), "-e", json.dumps(values), *extra], capture_output=True, text=True,
                             cwd=ANSIBLE, env={**os.environ, "LAB": str(self.lab), "PATH": f"{self.lab}:{os.environ['PATH']}", "ANSIBLE_ROLES_PATH": str(copy.parent)})
        return run.returncode, " ".join((run.stdout + run.stderr).split())

    def test_the_files_and_a_second_run_that_changes_nothing(self):
        old = [self.lab / "ssh/sshd_config.d" / name for name in ("20-grumpylab-penalty-exempt.conf", "10-grumpylab-agents.conf", "10-grumpylab-agent-agent-ro.conf")]
        for file in old:
            file.touch()
        code, said = self.run_role()
        self.assertEqual(code, 0, said)
        self.assertEqual(self.settings.read_text().split("\n", 1)[1], "PasswordAuthentication no\nPermitRootLogin prohibit-password\nPerSourcePenaltyExemptList 192.0.2.47\n\n"
                         f"Match User agent-ro\n    AuthorizedKeysFile {self.lab}/ssh/authorized_keys.d/%u\n\nMatch User root\n    AuthorizedKeysFile .ssh/authorized_keys {self.keys}\n")
        self.assertIn(f'\nfrom="192.0.2.47,198.51.100.47" {KEY.rsplit(" ", 1)[0]} bastion01\n', self.keys.read_text())
        self.assertFalse(any(file.exists() for file in old) or (self.lab / "kept/before").exists())
        # The way back is armed before sshd takes anything in, and stopped after that.
        self.assertRegex((self.lab / "systemd").read_text(), r"^systemd-run .*--on-active=600 .*\nsystemctl reload ssh.service\nsystemctl stop grumpylab-sshd-back.timer\n$")
        self.assertIn("changed=0", self.run_role()[1])

    @unittest.skipUnless(os.geteuid() == 0, "needs root, as in the toolbox")
    def test_each_account_removes_its_old_key_file_with_its_own_rights(self):
        (self.lab / "getent").write_text('#!/bin/sh\necho "$2:x:1:1::$LAB/$2:/bin/sh"\n')  # two accounts of any system, with homes of this test
        (self.lab / "getent").chmod(0o755)
        self.lab.chmod(0o711)
        for account, owner in (("nobody", "root"), ("daemon", "daemon")):  # the first may not change its folder
            (self.lab / account / ".ssh").mkdir(parents=True)
            (self.lab / account / ".ssh/authorized_keys").touch()
            shutil.chown(self.lab / account / ".ssh", owner)
        code, said = self.run_role(accounts=("nobody", "daemon"))
        self.assertEqual(code, 0, said)
        self.assertEqual([(self.lab / account / ".ssh/authorized_keys").exists() for account in ("nobody", "daemon")], [True, False], said)

    def test_a_line_that_came_later_stops_a_run_without_a_change(self):
        self.assertEqual(self.run_role()[0], 0)
        (self.lab / "first").write_text("Match User agent-ro\nAuthorizedKeysFile /etc/keys/%u\nMatch\n")
        for extra in ((), ("--check",)):
            code, said = self.run_role(OFF, (ONE,), *extra)
            self.assertNotEqual(code, 0)
            self.assertIn("doesn't let agent-ro in only with a key from root's folder", said)

    def test_the_peoples_keys_are_roots_and_a_password_never_lets_them_in(self):
        (self.lab / "people").write_text("optwo\nopone\n")
        (self.lab / "people-old").write_text("opone\nopgone\n")
        (self.lab / "getent").write_text('#!/bin/sh\n[ "$1" != -s ] || printf "%s:x:0:\\n" root deploy:x:1000:1000::/: mail:x:8:8::/:\n')
        (self.lab / "getent").chmod(0o755)
        old = [self.lab / name for name in ("ssh/sshd_config.d/11-grumpylab-operators.conf", "people-sshd.earlier", "people-old-sshd.earlier")]
        for file in old:
            file.touch()
        (self.lab / "first").write_text("AuthenticationMethods any\n")
        code, said = self.run_role()
        self.assertNotEqual(code, 0)
        self.assertIn("wants: a login by key (for opgone from 192.0.2.1)", said)
        self.assertTrue(all(file.exists() for file in old) and not self.settings.exists())
        (self.lab / "first").unlink()
        rule = f"\n    AuthorizedKeysFile {self.lab}/ssh/authorized_keys.d/%u\n    AuthenticationMethods publickey\n"
        for directory, match in ((False, "opgone,opone,optwo"), (True, "*,!agent-ro,!deploy,!root")):  # and with one, nobody else either
            code, said = self.run_role(directory=directory)
            self.assertEqual(code, 0, said)
            self.assertIn(f"\nMatch User {match}{rule}", self.settings.read_text())
        self.assertFalse(any(file.exists() for file in old))
        (self.lab / "first").write_text("Match User opone\nAuthenticationMethods any\nMatch\n")  # came later, and nothing else changes
        self.assertIn("doesn't let opone in only with a key from root's folder", self.run_role(directory=True)[1])

    def test_a_key_that_left_is_gone(self):
        self.assertEqual(self.run_role()[0], 0)
        self.assertEqual(self.run_role(keys=())[0], 0)
        self.assertNotIn("ssh-ed25519", self.keys.read_text())
        self.assertNotIn("Match User root", self.settings.read_text())

    def test_an_agent_host(self):
        strict = yaml.safe_load((ANSIBLE / "playbooks/converge-base.yml").read_text())[0]["vars"]["base_agent_host_sshd"]
        old = self.lab / "ssh/sshd_config.d/10-grumpylab-agent-host.conf"
        old.write_text("AllowUsers agent deploy agent-ro gone\n")
        for allow, missing in (((), "agent, agent-ro, deploy"), (("agent", "agent-ro"), "deploy"), (("agent", "deploy"), "agent-ro")):
            code, said = self.run_role(strict, (), accounts=("agent", "agent-ro"), allow=allow)
            self.assertNotEqual(code, 0)
            self.assertIn(f"(agent_host_ssh_users) lack {missing}. sshd's files are as they were.", said)
            self.assertFalse(self.settings.exists() or (self.lab / "systemd").exists())
        (self.lab / "first").write_text("PasswordAuthentication yes\n")  # refused after the files were written
        self.assertNotEqual(self.run_role(strict, (), accounts=("agent", "agent-ro"), allow=("agent", "deploy", "agent-ro"))[0], 0)
        self.assertEqual((old.read_text(), self.settings.exists()), ("AllowUsers agent deploy agent-ro gone\n", False))
        (self.lab / "first").unlink()
        code, said = self.run_role(strict, (), accounts=("agent", "agent-ro"), allow=("agent", "deploy", "agent-ro"))
        self.assertEqual(code, 0, said)
        for line in ("PasswordAuthentication no", "KbdInteractiveAuthentication no", "PermitRootLogin no", "AllowAgentForwarding no", "X11Forwarding no",
                     "AllowUsers agent deploy agent-ro", "Match User agent,agent-ro"):
            self.assertIn(line, self.settings.read_text().splitlines())
        self.assertFalse(old.exists())
        self.assertNotRegex((self.lab / "asked").read_text(), "(?m)^-t .*agent-host")  # the old file never answers for the new one

    def test_a_preview_writes_nothing(self):
        code, said = self.run_role(OFF, (ONE,), "--check", "--diff")
        self.assertEqual(code, 0, said)
        self.assertIn("+PasswordAuthentication no", said)
        self.assertFalse(self.settings.exists() or self.keys.exists() or (self.lab / "systemd").exists())

    def test_a_host_that_would_not_do_it_keeps_its_files(self):
        self.assertEqual(self.run_role({"PermitRootLogin": "prohibit-password"})[0], 0)
        before = self.settings.read_text(), self.keys.read_text()
        (self.lab / "systemd").unlink()
        for name, text, why, *accounts in (("first", "PasswordAuthentication yes\n", "wants: passwordauthentication no (for root from 192.0.2.1)"), ("first", "PubkeyAuthentication no\n", "wants: a login by key (for deploy from 192.0.2.1)"),
                                ("first", "AllowUsers deploy\n", "wants: a login by key (for root from 192.0.2.47)"), ("first", "AuthorizedKeysFile /etc/keys/%u\n", "wants: a login by key (for root from 192.0.2.47)"),
                                ("first", "AuthorizedKeysFile /etc/keys/%u\n", "wants: a login by key (for agent-ro from 192.0.2.1)", "agent-ro")):
            with self.subTest(why=text, accounts=accounts):
                (self.lab / name).write_text(text)
                code, said = self.run_role(accounts=accounts)
                self.assertNotEqual(code, 0)
                self.assertIn(why, said)
                self.assertIn("A person has to decide.", said)
                self.assertEqual((self.settings.read_text(), self.keys.read_text()), before)
                self.assertFalse((self.lab / "kept/before").exists())
                # Not reloaded: that could switch on a line of the host's own that isn't active yet, and lock everybody out.
                self.assertNotIn("reload", (self.lab / "systemd").read_text())
                (self.lab / name).unlink()

    def test_a_key_that_would_be_good_from_elsewhere_is_refused(self):
        wrong = {"none": [], "network": ["192.0.2.0/24"], "pattern": ["192.0.2.47", "*"], "text": "192.0.2.47"}
        code, said = self.run_role(keys=[{**ONE, "name": name, "addresses": addresses} for name, addresses in wrong.items()])
        self.assertNotEqual(code, 0)
        for name in wrong:
            self.assertIn(f"root_keys, {name}: list one or two", said)
        self.assertFalse(self.settings.exists() or self.keys.exists() or (self.lab / "systemd").exists())

    def test_a_failed_reload_is_called_that_and_the_host_goes_back(self):
        (self.lab / "no-reload").touch()
        code, said = self.run_role()
        self.assertNotEqual(code, 0)
        self.assertIn("sshd on app01 was not reloaded (The command exited with a non-zero return code.).", said)
        self.assertIn("Within 600 seconds the host puts the old ones back", said)
        self.assertNotIn("No new login", said)
        self.assertTrue((self.lab / "kept/before/reloaded").exists())
        self.assertNotIn("stop", (self.lab / "systemd").read_text())

    def test_the_accounts_alone_on_a_new_node(self):
        file = self.lab / "ssh/sshd_config.d/10-grumpylab-agents.conf"
        for name in ("refuses", "first"):  # sshd -t, and a line of the host's own that comes first
            (self.lab / name).write_text("AuthorizedKeysFile /etc/keys/%u\n")
            code, said = self.run_role(tasks="accounts")
            self.assertNotEqual(code, 0)
            self.assertIn("Its settings are as they were.", said)
            self.assertFalse(file.exists() or (self.lab / "systemd").exists())
            (self.lab / name).unlink()
        self.assertEqual(self.run_role(tasks="accounts")[0], 0)
        # Nothing but that: no other login, and no setting for all of them.
        self.assertEqual(file.read_text().split("\n", 1)[1], f"Match User agent-ro\n    AuthorizedKeysFile {self.lab}/ssh/authorized_keys.d/%u\n")
        self.assertFalse(self.settings.exists())
        self.assertEqual((self.lab / "systemd").read_text(), "systemctl reload ssh.service\n")
        self.assertIn("changed=0", self.run_role(tasks="accounts")[1])
        self.assertEqual(self.run_role()[0], 0)  # the base: its file says the same, and this one goes
        self.assertIn("\nMatch User agent-ro\n", self.settings.read_text())
        self.assertFalse(file.exists())

    def test_a_run_that_was_broken_off_is_put_back_first(self):
        kept = self.lab / "kept/before"
        kept.mkdir(parents=True)
        self.settings.write_text("PermitRootLogin no\n")  # what the broken-off run wrote
        (kept / "back").write_text(f"rm {self.settings}; rm -r {kept}\n")
        self.assertEqual(self.run_role()[0], 0)
        self.assertNotIn("PermitRootLogin no", self.settings.read_text())
        self.assertTrue((self.lab / "systemd").read_text().startswith("systemctl stop grumpylab-sshd-back.timer grumpylab-sshd-back.service\n"))
