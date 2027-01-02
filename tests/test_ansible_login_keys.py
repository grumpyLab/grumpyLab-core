# check-fast: slow (263 s)
"""Extra keys for Ansible's login, each accepted from its own address only (grumpyLab-core#416)."""

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import ansible_login_keys as check  # noqa: E402

ANSIBLE = ROOT / "orchestration/ansible"
ROLE = ANSIBLE / "roles/ansible_login_keys"
# The role's filters have the check's name, so they are loaded by their path.
_spec = importlib.util.spec_from_file_location("login_keys_filters", ROLE / "filter_plugins/ansible_login_keys.py")
login_keys = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(login_keys)
# Made for this test.
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKuT5hZZMuxwYPcptulctJ6KyeJNrsy7XivQLM1c1Tum someone@example"
FIRST = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA first"
OTHER = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAB other"
ONE = {"name": "auto01", "public_key": KEY, "address": "192.0.2.19"}
TWO = {"name": "auto02", "public_key": OTHER, "address": "192.0.2.20"}


class ListTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / check.CONFIG).parent.mkdir(parents=True)

    def errors(self, *entries):
        (self.root / check.CONFIG).write_text(yaml.safe_dump({"ansible_login_keys": list(entries)}))
        return check.validate(self.root)

    def test_good_lists(self):
        self.assertEqual(check.validate(self.root), [])  # no file
        self.assertEqual(self.errors(), [])
        self.assertEqual(self.errors(ONE, TWO), [])
        self.assertEqual(self.errors(ONE, {**TWO, "address": ONE["address"]}), [])  # a new key beside the old one

    def test_each_mistake_is_named_and_no_key_is_shown(self):
        private = "-----BEGIN OPENSSH {0}-----\nc2VjcmV0\n-----END OPENSSH {0}-----".format("PRIVATE" + " KEY")  # as the scans never see it
        for entries, text in (
                ([{**ONE, "address": None}], "exactly one IPv4 address"), ([{k: v for k, v in ONE.items() if k != "address"}], "exactly one IPv4 address"),
                ([{**ONE, "address": "192.0.2.0/24"}], "exactly one IPv4 address"), ([{**ONE, "address": "192.0.2.19,192.0.2.20"}], "exactly one IPv4 address"),
                ([{**ONE, "address": ["192.0.2.19"]}], "exactly one IPv4 address"), ([{**ONE, "address": "*"}], "exactly one IPv4 address"),
                ([{**ONE, "address": '192.0.2.19",command="x'}], "exactly one IPv4 address"), ([{**ONE, "address": "0.0.0.0"}], "a host's own address"),
                ([{**ONE, "address": "127.0.0.1"}], "a host's own address"), ([ONE, {**TWO, "public_key": KEY}], "the key is listed twice"),
                ([ONE, {**TWO, "public_key": KEY.rsplit(" ", 1)[0]}], "the key is listed twice"), ([ONE, {**TWO, "name": "auto01"}], "auto01 is listed twice"),
                ([{**ONE, "public_key": private}], "is not a public key"), ([{**ONE, "public_key": f'from="192.0.2.1" {KEY}'}], "no options before it"),
                ([{**ONE, "public_key": f"{KEY}\n{OTHER}"}], "is not a public key"), ([{**ONE, "public_key": KEY[:40]}], "is damaged"),
                ([{**ONE, "options": "no-pty"}], "too many"), ([{**ONE, "name": "a b"}], "plain name"), (["auto01"], "must be a mapping")):
            with self.subTest(text=text, entries=entries):
                found = self.errors(*entries)
                self.assertTrue(any(text in error for error in found), found)
                self.assertNotIn("c2VjcmV0", "".join(found))
        inventory = self.root / "metadata/inventory/private/hosts.yml"
        inventory.parent.mkdir(parents=True)
        inventory.write_text("all: {children: {agent_hosts: {hosts: {a1: }}}}\n")
        for left_out, text in ((["agent_hosts"], ""), ([], ""), (["agent-hosts"], "agent-hosts is no group"), (["a1"], "a1 is no group"), ("agent_hosts", "must be a list")):
            (self.root / check.CONFIG).write_text(yaml.safe_dump({"ansible_login_keys": [ONE], "ansible_login_keys_not_on": left_out}))
            found = "".join(check.validate(self.root))
            self.assertEqual(bool(found), bool(text), found)
            self.assertIn(text, found)
        for text in ("ansible_login_keys:\n", "keys: []\n", "ansible_login_keys: {}\n", "ansible_login_keys_not_on: []\n"):
            (self.root / check.CONFIG).write_text(text)
            self.assertIn("expected one list", check.validate(self.root)[0])

    def test_the_command_and_both_checks_run_it(self):
        self.errors({**ONE, "address": "*"})
        with mock.patch.object(check, "tree", return_value=self.root), contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual(check.main(), 1)
        self.assertIn("exactly one IPv4 address", said.getvalue())
        self.assertIn("\tpython3 scripts/ansible_login_keys.py\n", (ROOT / "Makefile").read_text())
        self.assertIn("ansible_login_keys.validate(root)", (ROOT / "scripts/validate-config.py").read_text())


class RoleTests(unittest.TestCase):
    """The role itself, on a login whose home is a folder of this test, with a stand-in for sshd."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = self.root / "home/.ssh/authorized_keys"
        self.file.parent.mkdir(parents=True)
        self.file.write_text(f"# from cloud-init\n{FIRST}\n")
        self.file.chmod(0o600)
        self.reads(".ssh/authorized_keys .ssh/authorized_keys2")
        self.environment = {}

    def reads(self, files):
        (self.root / "sshd").write_text(f'#!/bin/sh\necho "$*" >> {self.root}/asked\necho "port 22"\necho "authorizedkeysfile {files}"\n')
        (self.root / "sshd").chmod(0o755)

    def run_role(self, keys, login="deploy", *extra):
        tasks = yaml.safe_load((ROLE / "tasks/keys.yml").read_text().replace("/usr/sbin/sshd", str(self.root / "sshd")))
        # The test can't make a login, so getent's answer is given.
        find = next(task for task in tasks if "ansible.builtin.getent" in task)
        find.clear()
        find["ansible.builtin.set_fact"] = {"test_passwd": {login or self.environment.get("SUDO_USER", "x"): ["x", "1", "1", "", str(self.root / "home"), "/bin/sh"]}}
        role = self.root / "roles/ansible_login_keys"
        shutil.rmtree(role, ignore_errors=True)
        shutil.copytree(ROLE, role)
        (role / "tasks/keys.yml").write_text(yaml.safe_dump(tasks).replace("ansible_facts.getent_passwd", "test_passwd"))
        play = [{"hosts": "all", "gather_facts": False, "connection": "local", "roles": ["ansible_login_keys"]}]
        (self.root / "play.yml").write_text(yaml.safe_dump(play))
        values = {"ansible_login_keys": keys, "ansible_login_keys_user": login}
        run = subprocess.run(["ansible-playbook", "-i", "app01,", str(self.root / "play.yml"), "-e", json.dumps(values), *extra],
                             cwd=ANSIBLE, capture_output=True, text=True, env={**{k: v for k, v in os.environ.items() if k != "SUDO_USER"}, **self.environment,
                                                                      "ANSIBLE_ROLES_PATH": str(self.root / "roles")})
        return run.returncode, " ".join((run.stdout + run.stderr).split())

    def test_each_key_only_from_its_address_and_the_first_stays(self):
        code, said = self.run_role([ONE, TWO])
        self.assertEqual(code, 0, said)
        text = self.file.read_text()
        self.assertTrue(text.startswith(f"# from cloud-init\n{FIRST}\n"), text)
        blob = [key["public_key"].split()[1] for key in (ONE, TWO)]
        self.assertIn(f'\nfrom="192.0.2.19" ssh-ed25519 {blob[0]} auto01\nfrom="192.0.2.20" ssh-ed25519 {blob[1]} auto02\n', text)
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        self.assertIn("-C user=deploy,host=192.0.2.19,addr=192.0.2.19", (self.root / "asked").read_text())
        self.assertIn("changed=0", self.run_role([ONE, TWO])[1])
        # One leaves the list, then the last one.
        self.assertEqual(self.run_role([TWO])[0], 0)
        self.assertNotIn(blob[0], self.file.read_text())
        self.assertIn(blob[1], self.file.read_text())
        self.assertEqual(self.run_role([])[0], 0)
        self.assertEqual(self.file.read_text().strip(), f"# from cloud-init\n{FIRST}")

    def test_an_empty_list_changes_nothing_on_a_host_that_had_none(self):
        before = self.file.read_text()
        code, said = self.run_role([])
        self.assertEqual((code, self.file.read_text()), (0, before), said)
        self.assertIn("changed=0", said)
        self.file.unlink()
        self.assertEqual(self.run_role([])[0], 0)
        self.assertFalse(self.file.exists())

    def test_no_file_in_the_configuration_or_another_login_says_nothing(self):
        self.assertEqual(self.run_role([ONE])[0], 0)
        before = self.file.read_text()
        for keys, login, why in ((None, "deploy", "the configuration has no ansible-login-keys.yaml"), ([], "agent-rw", "logs in as agent-rw"),
                                 ([TWO], "root", "logs in as root"), ([], "", "logs in as nobody it names")):  # as root without sudo
            with self.subTest(login=login, keys=keys):
                code, said = self.run_role(keys, login)
                self.assertEqual((code, self.file.read_text()), (0, before), said)
                self.assertIn(why, said)

    def test_without_a_name_in_the_inventory_it_asks_which_login_the_run_uses(self):
        self.environment = {"SUDO_USER": "x"}
        code, said = self.run_role([ONE], "")
        self.assertEqual(code, 0, said)
        self.assertIn('from="192.0.2.19"', self.file.read_text())

    def test_refusals_change_nothing(self):
        alone = f"# nothing\n{ONE['public_key']}\n"
        for text, files, why in ((f"{FIRST}\n{KEY}\n", ".ssh/authorized_keys", "already accepts auto01 for deploy outside the block"),
                                 (alone, ".ssh/authorized_keys", "already accepts auto01"), ("# nothing\n", ".ssh/authorized_keys", "has no key outside the block"),
                                 (f"{FIRST}\n", "/etc/ssh/authorized_keys.d/%u", "doesn't read"), (f"{FIRST}\n", "none", "doesn't read")):
            with self.subTest(why=why, files=files):
                self.file.write_text(text)
                self.reads(files)
                code, said = self.run_role([ONE])
                self.assertNotEqual(code, 0)
                self.assertIn(why, said)
                self.assertIn("Nothing was changed", said)
                self.assertEqual(self.file.read_text(), text)

    BEGIN, END = "# BEGIN extra keys (ansible_login_keys)", "# END extra keys (ansible_login_keys)"
    OLD = 'from="192.0.2.19" ' + " ".join(KEY.split()[:2]) + " auto01"

    def test_a_damaged_block_is_refused_with_a_list_and_without_one(self):
        begin, end, old = self.BEGIN, self.END, self.OLD
        for name, lines, why in (
                ("END before BEGIN", [end, FIRST, begin], "END stands before BEGIN"),
                ("END before BEGIN, with a key", [FIRST, end, old, begin], "END stands before BEGIN"),
                ("END lost", [FIRST, begin, old], "1 BEGIN and 0 END"), ("BEGIN lost", [FIRST, old, end], "0 BEGIN and 1 END"),
                ("twice", [FIRST, begin, old, end, begin, old, end], "2 BEGIN and 2 END"), ("two BEGIN", [FIRST, begin, begin, old, end], "2 BEGIN and 1 END"),
                ("a space behind", [FIRST, begin + " ", old, end], "a marker line was changed"),
                ("a space before", [FIRST, "  " + begin, old, end], "a marker line was changed"),
                ("Windows line ends", [FIRST, begin + "\r", old, end + "\r"], "a marker line was changed")):
            with self.subTest(name):
                data = ("\n".join(lines) + "\n").encode()
                self.file.write_bytes(data)
                code, said = self.run_role([])  # the check comes before the list is looked at
                self.assertNotEqual(code, 0)
                self.assertIn(why, said)
                self.assertIn("delete every line that has", said)
                self.assertEqual(self.file.read_bytes(), data)
        data = "\n".join([FIRST, begin, old, end]).encode()  # no line break at the end
        self.file.write_bytes(data)
        code, said = self.run_role([TWO])
        self.assertNotEqual(code, 0)
        self.assertIn("no line break", said)
        self.assertEqual(self.file.read_bytes(), data)

    def test_the_first_key_inside_the_block_is_never_lost(self):
        moved, alone, limited = "line 3 stands in the block", "has no key outside the block", f'from="*" {FIRST}'
        for keys, outside, inside, why in (([], [OTHER], [FIRST], moved), ([ONE], [OTHER], [FIRST, self.OLD], moved), ([ONE], [OTHER], [limited], moved),
                                           ([], [OTHER], [self.OLD, FIRST], "line 4 stands in the block"), ([], [], [FIRST], "line 2 stands in the block"),
                                           ([TWO], [], [self.OLD], alone)):
            with self.subTest(keys=[key["name"] for key in keys], outside=len(outside), inside=len(inside)):
                text = "\n".join([*outside, self.BEGIN, *inside, self.END]) + "\n"
                self.file.write_text(text)
                code, said = self.run_role(keys)
                self.assertNotEqual(code, 0)
                self.assertIn(why, said)
                self.assertIn("Nothing was changed", said)
                self.assertIn("Move that line out of the block" if why != alone else "move its line out", said)
                self.assertNotIn(FIRST.split()[1], said)
                self.assertEqual(self.file.read_text(), text)

    def test_the_role_itself_refuses_more_than_one_address(self):
        before = self.file.read_text()
        code, said = self.run_role([ONE, {**TWO, "address": "*"}])
        self.assertNotEqual(code, 0)
        self.assertIn("entry 2: not a plain name, one public key and exactly one IPv4 address", said)
        self.assertEqual(self.file.read_text(), before)

    def test_only_lines_that_the_role_writes_count_as_its_own(self):
        self.assertEqual(login_keys.login_keys_refused([ONE, TWO]), [])
        for change in ({"address": "*"}, {"address": "192.0.2.0/24"}, {"address": "192.0.2.19,192.0.2.20"}, {"address": "192.0.2.999"}, {"address": "!192.0.2.19"},
                       {"address": None}, {"address": ["192.0.2.19"]}, {"address": "192.0.2.19\n"}, {"address": '192.0.2.19",pty="'}, {"address": "2001:db8::1"},
                       {"address": "app01"}, {"name": f"auto01\n{FIRST}"}, {"name": "a b"}, {"public_key": "ssh-ed25519"}, {"public_key": None},
                       {"public_key": f"-----BEGIN {FIRST}"}):
            with self.subTest(change=change):
                self.assertEqual(login_keys.login_keys_refused([TWO, {**ONE, **change}]), [2])
        self.assertEqual(login_keys.login_keys_refused([{k: v for k, v in ONE.items() if k != "address"}, "auto01"]), [1, 2])
        for line in (FIRST, f"{self.OLD} more", f" {self.OLD}", f"{self.OLD}\r", "", "# a note", self.OLD.replace('192.0.2.19', "*"), self.OLD.replace('" ', '",no-pty ')):
            with self.subTest(line=line):
                self.assertEqual(login_keys.login_keys_foreign("\n".join([FIRST, self.BEGIN, self.OLD, line, self.END]) + "\n"), [4])
        self.assertEqual(login_keys.login_keys_foreign("\n".join([FIRST, self.BEGIN, *login_keys.login_keys_lines([ONE, TWO]), self.END]) + "\n"), [])
        self.assertEqual(login_keys.login_keys_foreign(FIRST), [])

    def test_a_sound_block_is_changed_wherever_it_stands(self):
        for lines, ending in (([FIRST, self.BEGIN, self.OLD, self.END], "\n"), ([self.BEGIN, self.OLD, self.END, FIRST], "")):
            with self.subTest(lines=[line[:7] for line in lines], ending=ending):
                self.file.write_text("\n".join(lines) + ending)
                self.assertEqual(self.run_role([TWO])[0], 0)
                text = self.file.read_text()
                self.assertEqual([text.count(part) for part in (FIRST, self.BEGIN, self.END, KEY.split()[1], OTHER.split()[1])], [1, 1, 1, 0, 1])
                self.assertEqual(self.run_role([])[0], 0)
                self.assertEqual([line for line in self.file.read_text().splitlines() if line], [FIRST])

    def test_what_the_role_decides_before_it_writes(self):
        begin, end, old, new = self.BEGIN, self.END, self.OLD, login_keys.login_keys_lines([TWO])[0]
        for lines, damaged in (([], False), ([FIRST], False), ([FIRST, begin, end], False), ([begin, old, end, FIRST], False), ([begin], True), ([end], True),
                               ([end, begin], True), ([begin, end, begin], True), ([begin, end, end], True), ([begin + "x", end], True), ([begin.lower(), end], True)):
            with self.subTest(lines=lines):
                self.assertEqual(bool(login_keys.login_keys_damage("\n".join(lines) + "\n")), damaged)
        # Without the last line break blockinfile doesn't know END: it would write a second block and leave the old key.
        self.assertIn("no line break", login_keys.login_keys_damage("\n".join([FIRST, begin, old, end])))
        self.assertEqual(login_keys.login_keys_damage("\n".join([begin, old, end, FIRST])), "")
        for lines, keys, change in (([FIRST], [], False), ([FIRST], [TWO], True), ([FIRST, begin, old, end], [], True), ([FIRST, begin, old, end], [ONE], False),
                                    ([FIRST, begin, old, end], [TWO], True), ([FIRST, begin, old, new, end], [ONE, TWO], False), ([FIRST, begin, end], [], True)):
            with self.subTest(lines=lines, keys=keys):
                self.assertEqual(login_keys.login_keys_change(keys, "\n".join(lines) + "\n"), change)
        self.assertEqual(login_keys.login_keys_files(["port 22\nauthorizedkeysfile .ssh/a %h/.ssh/b /etc/k/%u none"], "deploy", "/home/deploy"),
                         ["/home/deploy/.ssh/a", "/home/deploy/.ssh/b", "/etc/k/deploy"])

    def test_a_key_in_another_file_that_sshd_reads_is_refused(self):
        second = self.file.with_name("authorized_keys2")
        second.write_text(f"{KEY}\n")
        before = self.file.read_text()
        code, said = self.run_role([ONE])
        self.assertNotEqual(code, 0)
        self.assertIn("already accepts auto01", said)
        self.assertIn(str(second), said)
        self.assertEqual(self.file.read_text(), before)
        self.assertEqual(self.run_role([TWO])[0], 0)  # that one isn't there
        self.reads(".ssh/authorized_keys")  # and a file that sshd doesn't read doesn't count
        self.assertEqual(self.run_role([ONE])[0], 0)

    def test_other_ways_to_name_the_same_file(self):
        for files in ("%h/.ssh/authorized_keys", "/etc/ssh/keys/%u .ssh/authorized_keys", f"{self.root}/home/.ssh/authorized_keys"):
            with self.subTest(files=files):
                self.reads(files)
                self.assertEqual(self.run_role([ONE])[0], 0)

    def test_check_mode_changes_nothing(self):
        before = self.file.read_text()
        code, said = self.run_role([ONE], "deploy", "--check")
        self.assertEqual((code, self.file.read_text()), (0, before), said)
        self.assertIn("changed=1", said)


class ExchangeTests(unittest.TestCase):
    def test_only_a_whole_key_goes_in_and_a_kept_copy_is_never_written_over(self):
        cut = f"ssh-ed25519 {KEY.split()[1][:40]}"
        self.assertEqual([login_keys.login_keys_whole(line) for line in (KEY, "", "ssh-ed25519", cut, f"{KEY}\n{OTHER}")], [True] + 4 * [False])
        here = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (here / "systemd-run").symlink_to("/bin/true")
        (here / "file").write_text(FIRST)
        for first in (True, False):
            done = subprocess.run(["sh", ROLE / "files/exchange-keep", here / "kept", "600", FIRST.split()[1], here / "file"], env={"PATH": f"{here}:{os.environ['PATH']}"}, capture_output=True, check=False)
            self.assertEqual((done.returncode == 0, (here / "kept/1").read_text()), (first, FIRST))
            (here / "file").write_text(f"{FIRST}\n{OTHER}")


class BaseTests(unittest.TestCase):
    """What the base passes to the role, computed by Ansible from the playbook's own expressions."""

    def passed(self, groups, content):
        [play] = yaml.safe_load((ANSIBLE / "playbooks/converge-base.yml").read_text())
        role = next(role for role in play["roles"] if role["role"] == "ansible_login_keys")
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        if content is not None:
            (root / "keys.yaml").write_text(yaml.safe_dump(content))
        out = root / "out"
        tasks = [{"ansible.builtin.copy": {"dest": str(out), "mode": "0600", "content": "{{ {'keys': passed} | to_json }}"},
                  "vars": {"passed": role["ansible_login_keys"]}, "when": role["when"]}]
        inventory = {"all": {"hosts": {"app01": None}, "children": {group: {"hosts": {"app01": None}} for group in groups}}}
        (root / "hosts.yml").write_text(yaml.safe_dump(inventory))
        (root / "play.yml").write_text(yaml.safe_dump([{
            "hosts": "app01", "gather_facts": False, "connection": "local", "tasks": tasks,
            "vars": {"base_login_keys_file": str(root / "keys.yaml"), "base_login_keys": play["vars"]["base_login_keys"]}}]))
        run = subprocess.run(["ansible-playbook", "-i", str(root / "hosts.yml"), str(root / "play.yml")], cwd=ANSIBLE, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return json.loads(out.read_text())["keys"] if out.exists() else "not at all"

    def test_who_gets_the_list(self):
        full = {"ansible_login_keys": [ONE]}
        without = {**full, "ansible_login_keys_not_on": ["agent_hosts", "dns"]}
        for groups, content, wanted in (
                (["cloud_vms"], full, [ONE]), (["cloud_vms"], without, [ONE]), (["cloud_vms", "agent_hosts"], without, []), (["agent_hosts"], full, [ONE]),
                (["cloud_vms"], None, None), (["cloud_vms"], {"ansible_login_keys": []}, []),
                (["proxmox"], full, "not at all"), (["agent_sandbox"], full, "not at all"), (["cloud_vms", "agent_sandbox"], without, "not at all")):
            with self.subTest(groups=groups, content=content):
                self.assertEqual(self.passed(groups, content), wanted)

    def test_the_sandbox_host_is_in_the_group_that_is_left_out(self):
        text = "".join((ANSIBLE / "playbooks" / name).read_text() for name in ("converge-sandbox-host.yml", "tasks/sandbox-host-connection.yml"))
        self.assertRegex(text, r"groups: agent_sandbox\b")


if __name__ == "__main__":
    unittest.main()
