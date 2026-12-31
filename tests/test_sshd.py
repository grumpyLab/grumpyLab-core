# check-fast: slow (over 20 s in make check; make check-fast leaves it out)
"""sshd's settings and root's listed keys: the file's check, what a host gets, and the role with a stand-in for sshd."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ANSIBLE = ROOT / "orchestration/ansible"
sys.path[:0] = [str(ROOT / "scripts"), str(ANSIBLE / "playbooks/filter_plugins")]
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
echo "$*" >> "$LAB/asked"
[ ! -e "$LAB/refuses" ] || { echo "Bad configuration option" >&2; exit 255; }
[ "$1" = -T ] || exit 0
cat "$LAB/first" "$LAB/ssh/sshd_config.d/00-grumpylab.conf" 2>/dev/null | sed 's/^ *//' | cat - "$LAB/own" \
  | awk '/^(#|$|Match)/ {next} {name = tolower($1); if (!seen[name]++) {$1 = name; print}}'
'''
SYSTEMD = '#!/bin/sh\necho "$(basename "$0") $*" >> "$LAB/systemd"\n'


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
                    {"all": {"children": {"managed_linux": {"hosts": {"app01": {}, "node02": {}}}, "proxmox": {"hosts": {"node02": {}}}}}}))):
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(text)

            def errors(**change):
                (root / check.CONFIG).write_text(yaml.safe_dump({**DATA, **change}))
                return " ".join(check.validate(root))

            self.assertEqual(errors(), "")
            private = "-----BEGIN OPENSSH {0}----- c2VjcmV0".format("PRIVATE" + " KEY")  # as the scans never see it
            for change, text in (({"sshd": {"all": {"PermitRootLogin": "maybe"}}}, "PermitRootLogin"), ({"sshd": {"all": {"Banner": "x"}}}, "Banner"),
                                 ({"sshd": {"hosts": {"app09": {}}}}, "app09 is not in"), ({"root_keys": None}, "expected"),
                                 ({"root_keys": [{**ONE, "public_key": private}]}, "public_key"), ({"root_keys": [{**ONE, "name": private}]}, "plain name"),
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

    def run_role(self, settings=OFF, keys=(ONE,), *extra):
        role = yaml.safe_load((ANSIBLE / "roles/sshd/tasks/change.yml").read_text())
        # Without systemd here: its module gives way to the stand-in, and the files belong to whoever runs the test.
        text = yaml.safe_dump(role, sort_keys=False).replace("ansible.builtin.systemd_service:\n      name: '{{ sshd_unit }}'\n      state: reloaded",
                                                            "ansible.builtin.command: systemctl reload {{ sshd_unit }}")
        self.assertIn("command: systemctl reload", text)
        copy = self.lab / "roles/sshd"
        subprocess.run(["cp", "-r", str(ANSIBLE / "roles/sshd"), str(copy.parent) if copy.parent.is_dir() else str(copy.parent.mkdir() or copy.parent)], check=True)
        (copy / "tasks/change.yml").write_text(text)
        values = {"sshd_settings": settings, "sshd_root_keys": list(keys), "sshd_penalty_exempt": ["192.0.2.47"], "sshd_folder": str(self.lab / "ssh"),
                  "sshd_program": str(self.lab / "sshd"), "sshd_kept": str(self.lab / "kept/before"), "sshd_replaces": [str(self.lab / "ssh/old.conf")],
                  "ansible_facts": {"os_family": "Debian"}, "ansible_user": "deploy", "ansible_python_interpreter": sys.executable}
        (self.lab / "play.yml").write_text(yaml.safe_dump([{"hosts": "all", "gather_facts": False, "connection": "local", "roles": ["sshd"]}]))
        run = subprocess.run(["ansible-playbook", "-i", "app01,", str(self.lab / "play.yml"), "-e", json.dumps(values), *extra], capture_output=True, text=True,
                             cwd=ANSIBLE, env={**os.environ, "LAB": str(self.lab), "PATH": f"{self.lab}:{os.environ['PATH']}", "ANSIBLE_ROLES_PATH": str(copy.parent)})
        return run.returncode, " ".join((run.stdout + run.stderr).split())

    def test_the_files_and_a_second_run_that_changes_nothing(self):
        (self.lab / "ssh/old.conf").touch()
        code, said = self.run_role()
        self.assertEqual(code, 0, said)
        self.assertEqual(self.settings.read_text().split("\n", 1)[1], "PasswordAuthentication no\nPermitRootLogin prohibit-password\nPerSourcePenaltyExemptList 192.0.2.47\n\n"
                         f"Match User root\n    AuthorizedKeysFile .ssh/authorized_keys {self.keys}\n")
        self.assertIn(f'\nfrom="192.0.2.47,198.51.100.47" {KEY.rsplit(" ", 1)[0]} bastion01\n', self.keys.read_text())
        self.assertFalse((self.lab / "ssh/old.conf").exists() or (self.lab / "kept/before").exists())
        # The way back is armed before sshd takes anything in, and stopped after that.
        self.assertRegex((self.lab / "systemd").read_text(), r"^systemd-run .*--on-active=600 .*\nsystemctl reload ssh.service\nsystemctl stop grumpylab-sshd-back.timer\n$")
        self.assertIn("changed=0", self.run_role()[1])

    def test_a_key_that_left_is_gone(self):
        self.assertEqual(self.run_role()[0], 0)
        self.assertEqual(self.run_role(keys=())[0], 0)
        self.assertNotIn("ssh-ed25519", self.keys.read_text())
        self.assertNotIn("Match", self.settings.read_text())

    def test_a_preview_writes_nothing(self):
        code, said = self.run_role(OFF, (ONE,), "--check", "--diff")
        self.assertEqual(code, 0, said)
        self.assertIn("+PasswordAuthentication no", said)
        self.assertFalse(self.settings.exists() or self.keys.exists() or (self.lab / "systemd").exists())

    def test_a_host_that_would_not_do_it_keeps_its_files(self):
        self.assertEqual(self.run_role({"PermitRootLogin": "prohibit-password"})[0], 0)
        before = self.settings.read_text(), self.keys.read_text()
        (self.lab / "systemd").unlink()
        for name, text, why in (("first", "PasswordAuthentication yes\n", "wants: passwordauthentication no (for root from 192.0.2.1)"), ("first", "PubkeyAuthentication no\n", "wants: a login by key (for deploy from 192.0.2.1)"),
                                ("first", "AllowUsers deploy\n", "wants: a login by key (for root from 192.0.2.47)"), ("first", "AuthorizedKeysFile /etc/keys/%u\n", "wants: a login by key (for root from 192.0.2.47)")):
            with self.subTest(why=text):
                (self.lab / name).write_text(text)
                code, said = self.run_role()
                self.assertNotEqual(code, 0)
                self.assertIn(why, said)
                self.assertIn("A person has to decide.", said)
                self.assertEqual((self.settings.read_text(), self.keys.read_text()), before)
                self.assertFalse((self.lab / "kept/before").exists())
                # Not reloaded: that could switch on a line of the host's own that isn't active yet, and lock everybody out.
                self.assertNotIn("reload", (self.lab / "systemd").read_text())
                (self.lab / name).unlink()

    def test_a_run_that_was_broken_off_is_put_back_first(self):
        kept = self.lab / "kept/before"
        kept.mkdir(parents=True)
        self.settings.write_text("PermitRootLogin no\n")  # what the broken-off run wrote
        (kept / "back").write_text(f"rm {self.settings}; rm -r {kept}\n")
        self.assertEqual(self.run_role()[0], 0)
        self.assertNotIn("PermitRootLogin no", self.settings.read_text())
        self.assertTrue((self.lab / "systemd").read_text().startswith("systemctl stop grumpylab-sshd-back.timer grumpylab-sshd-back.service\n"))


if __name__ == "__main__":
    unittest.main()
