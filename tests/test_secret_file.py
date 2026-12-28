"""A secret that Ansible writes never lies in a temporary file (orchestration/ansible/plugins/modules/secret_file.py).

The module is called here as Ansible calls it, but without a play. That the tasks use it is read from the playbooks and roles.
"""

import base64
import configparser
import contextlib
import errno
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import socket
import stat
import tempfile
import unittest
from unittest import mock

import yaml

try:
    from ansible.module_utils.testing import patch_module_args
    from ansible.plugins.loader import init_plugin_loader
except ImportError:  # pragma: no cover - the toolbox has ansible-core 2.19+
    patch_module_args = None

from ansible_play import templar_render

ROOT = Path(__file__).resolve().parents[1]
ANSIBLE = ROOT / "orchestration/ansible"
SECRET, OLD = "the-new-secret-value\n", "the-old-secret-value\n"
# What still writes under no_log with a module that makes temporary files, and why. {(file, task): reason}
STAYS = {
    ("roles/podman_bitwarden_secrets/tasks/main.yml", "Deliver Podman secrets to host files"):
        "follows once the changes to the Podman roles that are under way are merged",
}
# What other accounts may read, and why it is no secret. {(file, task): reason}, for each task that names the parameter, whatever its value.
READABLE = {
    ("roles/bind9_server/tasks/dnssec-restore.yml", "Bring the kept keys back"): "a signing key's public half, never the private one",
}
# The modules that put what they write into a temporary file, on the controller, on the host, or both.
WRITERS = {"copy", "template", "lineinfile", "blockinfile", "replace", "assemble", "ini_file", "yaml_file", "htpasswd", "xml",
           "get_url", "unarchive", "script", "synchronize"}
WRITERS_WITH_DEST = {"uri"}  # only when they save the answer


def as_the_controller(out):
    """The answer without the field by which a module tells Ansible which values to hide from now on. Ansible takes it out first."""
    answer = json.loads(out)
    answer.pop("_ansible_new_secrets", None)
    return answer


@unittest.skipUnless(patch_module_args, "needs Ansible")
class ModuleTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.folder / "key"
        spec = importlib.util.spec_from_file_location("secret_file", ANSIBLE / "plugins/modules/secret_file.py")
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)

    def call(self, content=SECRET, fails=False, **arguments):
        """The module's answer, which never shows the secret, neither as it is nor as it travels."""
        encoded = base64.b64encode(content.encode()).decode()
        out, err = io.StringIO(), io.StringIO()
        with patch_module_args({"path": str(self.path), "content": encoded, "mode": "0640", **arguments}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as end:
            self.module.main()
        answer = as_the_controller(out.getvalue())
        for shown in (content.strip(), encoded):
            self.assertNotIn(shown, json.dumps(answer) + err.getvalue())
        self.assertEqual(bool(end.exception.code), fails, answer)
        return answer

    def mode(self, path=None):
        return stat.S_IMODE((path or self.path).stat().st_mode)

    def only_the_file(self):
        self.assertEqual([path.name for path in self.folder.iterdir()], ["key"])

    def test_it_writes_once_and_a_second_run_changes_nothing(self):
        self.assertTrue(self.call()["changed"])
        self.assertEqual((self.path.read_text(), self.mode()), (SECRET, 0o640))
        before = self.path.stat()
        self.assertFalse(self.call()["changed"])
        self.assertEqual(self.path.stat().st_ino, before.st_ino)
        self.only_the_file()

    def test_another_content_or_mode_is_a_change(self):
        self.call(OLD)
        self.assertTrue(self.call()["changed"])
        self.assertTrue(self.call(mode="0400")["changed"])
        self.assertEqual((self.path.read_text(), self.mode()), (SECRET, 0o400))
        self.only_the_file()

    def test_check_mode_with_diff_writes_and_shows_nothing(self):
        answer = self.call(_ansible_check_mode=True, _ansible_diff=True)
        self.assertTrue(answer["changed"])
        self.assertNotIn("diff", answer)
        self.assertEqual(list(self.folder.iterdir()), [])
        self.call(OLD)
        answer = self.call(_ansible_check_mode=True, _ansible_diff=True)
        self.assertTrue(answer["changed"])
        self.assertNotIn(OLD.strip(), json.dumps(answer))
        self.assertEqual(self.path.read_text(), OLD)
        self.only_the_file()
        self.assertFalse(self.call(OLD, _ansible_check_mode=True)["changed"])

    def test_owner_and_mode_are_right_before_the_first_byte(self):
        """Whatever the umask is: private when it is made, then the owner, then the mode, and only then the content."""
        seen = []

        def spy(name):
            real = getattr(os, name)

            def step(handle, *rest):
                found = os.fstat(handle)
                seen.append((name, found.st_size, stat.S_IMODE(found.st_mode), *rest))
                return real(handle, *rest)
            return mock.patch.object(self.module.os, name, step)

        self.addCleanup(os.umask, os.umask(0))
        with spy("fchown"), spy("fchmod"), spy("fsync"):
            self.call(owner=str(os.getuid()), group=str(os.getgid()))
        self.assertEqual(seen, [("fchown", 0, 0o600, os.getuid(), os.getgid()), ("fchmod", 0, 0o600, 0o640), ("fsync", len(SECRET), 0o640)])

    def test_a_write_that_fails_leaves_the_old_file_and_nothing_else(self):
        self.call(OLD)
        for step in ("fchown", "fsync", "rename"):
            with self.subTest(step=step), mock.patch.object(self.module.os, step, side_effect=OSError(errno.ENOSPC, "No space left on device")):
                self.assertIn("No space left", self.call(fails=True)["msg"])
            self.assertEqual((self.path.read_text(), self.mode()), (OLD, 0o640))
            self.only_the_file()

    def test_the_mode_is_four_digits_and_gives_others_nothing(self):
        """416, 384 and 420 are what YAML makes of 0640, 0600 and 0644 without quotes."""
        for mode in (416, 384, 420, "416", "640", "7777", "1640", "-1", "0o640", "0698", "u=rw", "06400", "", " 0640", "0640\n"):
            with self.subTest(mode=mode):
                self.assertIn("four digits in quotes", self.call(fails=True, mode=mode)["msg"])
        for mode, others in (("0644", False), ("0641", False), ("0642", True), ("0646", True), ("0645", True), ("0777", True)):
            with self.subTest(mode=mode, others=others):
                self.assertIn("rights to every account", self.call(fails=True, mode=mode, readable_by_others=others)["msg"])
        self.assertEqual(list(self.folder.iterdir()), [])
        self.call(mode="0644", readable_by_others=True)
        self.assertEqual(self.mode(), 0o644)

    def test_a_wider_file_is_narrowed(self):
        self.path.write_text(SECRET)
        self.path.chmod(0o666)
        self.assertTrue(self.call(mode="0600")["changed"])
        self.assertEqual(self.mode(), 0o600)

    def test_what_a_killed_run_left_goes_also_when_the_file_is_right(self):
        self.call()
        left = self.folder / ".key.part"
        left.write_text(OLD)
        with mock.patch.object(self.module.AnsibleModule, "warn") as warn:  # a warning is shown in spite of no_log
            self.assertTrue(self.call(_ansible_check_mode=True)["changed"])
            self.assertTrue(left.exists())
            self.assertTrue(self.call()["changed"])
            self.only_the_file()
            self.assertFalse(self.call()["changed"])
        said = [call.args[0] for call in warn.call_args_list]
        self.assertEqual(said, [f"{left}: left by a run that was killed, and may hold the secret; {what}" for what in ("a run removes it", "it was removed")])

    def test_what_a_killed_run_left_goes_also_when_the_run_stops(self):
        """And it is said only after it has happened."""
        self.call(OLD)
        left = self.folder / ".key.part"
        for arguments in ({"owner": "nobody-has-this-name"}, {"mode": "0644"}):
            left.write_text(SECRET)
            with self.subTest(arguments=arguments), \
                    mock.patch.object(self.module.AnsibleModule, "warn", side_effect=lambda text: self.assertFalse(left.exists())) as warn:
                self.call(fails=True, **arguments)
                self.assertEqual(warn.call_count, 1)
            self.assertEqual(self.path.read_text(), OLD)
            self.only_the_file()
        left.mkdir()  # can't be removed so: the run stops, and doesn't say that it was
        with mock.patch.object(self.module.AnsibleModule, "warn") as warn:
            self.assertIn(str(left), self.call(fails=True)["msg"])
        warn.assert_not_called()

    def test_only_a_plain_file_is_replaced(self):
        """A pipe is refused at once: opening it would wait for somebody who writes."""
        def bind():
            with socket.socket(socket.AF_UNIX) as one:
                one.bind(str(self.path))
        for make, remove in ((lambda: os.mkfifo(self.path), self.path.unlink), (self.path.mkdir, self.path.rmdir), (bind, self.path.unlink)):
            make()
            before = self.path.lstat()
            for check in (True, False):
                self.assertIn("isn't a plain file", self.call(fails=True, _ansible_check_mode=check)["msg"])
            self.assertEqual(self.path.lstat().st_ino, before.st_ino)
            self.only_the_file()
            remove()

    def test_what_a_killed_run_left_is_replaced(self):
        """Also when it is a link that leads elsewhere."""
        elsewhere = Path(self.enterContext(tempfile.TemporaryDirectory())) / "other"
        elsewhere.write_text("other")
        for left in ("file", "link"):
            beside = self.folder / ".key.part"
            beside.symlink_to(elsewhere) if left == "link" else beside.write_text("half")
            self.path.unlink(missing_ok=True)
            self.call()
            self.assertEqual(self.path.read_text(), SECRET)
            self.only_the_file()
        self.assertEqual(elsewhere.read_text(), "other")

    def test_a_link_is_neither_followed_nor_replaced(self):
        other = self.folder / "other"
        other.write_text("other")
        self.path.symlink_to(other)
        self.assertIn("it is a link", self.call(fails=True)["msg"])
        self.assertTrue(self.path.is_symlink())
        self.assertEqual(other.read_text(), "other")

    def test_a_folder_that_is_a_link_is_followed(self):
        """As copy does."""
        way = Path(self.enterContext(tempfile.TemporaryDirectory())) / "way"
        way.symlink_to(self.folder)
        self.call(path=str(way / "key"))
        self.assertEqual(self.path.read_text(), SECRET)
        self.only_the_file()

    def test_a_missing_folder_or_account_stops_it_but_not_a_preview(self):
        for arguments in ({"path": str(self.folder / "none/key")}, {"owner": "nobody-has-this-name"}, {"group": "nobody-has-this-name"}):
            with self.subTest(arguments=arguments):
                self.call(fails=True, **arguments)
                self.assertTrue(self.call(_ansible_check_mode=True, **arguments)["changed"])
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_content_that_is_not_in_base64_is_refused_and_not_shown(self):
        out = io.StringIO()
        with patch_module_args({"path": str(self.path), "content": SECRET, "mode": "0600"}), contextlib.redirect_stdout(out), \
                self.assertRaises(SystemExit) as end:
            self.module.main()
        self.assertEqual(end.exception.code, 1)
        answer = json.dumps(as_the_controller(out.getvalue()))
        self.assertIn("base64", answer)
        self.assertNotIn(SECRET.strip(), answer)
        self.assertFalse(self.path.exists())


class Loader(yaml.SafeLoader):
    """Reads past Ansible's own tags."""


Loader.add_multi_constructor("!", lambda loader, tag, node: None)


def tasks(node, hidden=False):
    """(module, task, whether no_log holds for it) of every task below, also where only the block or the play has no_log."""
    if isinstance(node, list):
        for one in node:
            yield from tasks(one, hidden)
    elif isinstance(node, dict):
        here = node["no_log"] is not False if "no_log" in node else hidden
        for key in ("tasks", "pre_tasks", "post_tasks", "handlers", "block", "rescue", "always"):
            yield from tasks(node.get(key), here)
        for key, value in node.items():
            if key in ("action", "local_action"):  # the older ways to name the module: in a line, or as "module"
                key = value["module"] if isinstance(value, dict) else str(value).split(" ")[0]
            yield key.split(".")[-1], node, here


def writes(module, task):
    """Whether the task makes a file by way of a temporary one."""
    if module in WRITERS_WITH_DEST:
        arguments = [value for value in task.values() if isinstance(value, (dict, str))]
        return any("dest" in value if isinstance(value, dict) else re.search(r"\bdest=", value) for value in arguments)
    return module in WRITERS


def every_task():
    for path in sorted(ANSIBLE.rglob("*.yml")):
        if path.relative_to(ANSIBLE).parts[0] in ("playbooks", "roles"):
            for module, task, hidden in tasks(list(yaml.load_all(path.read_text(), Loader))):
                yield path.relative_to(ANSIBLE).as_posix(), module, task, hidden


class TaskTests(unittest.TestCase):
    def test_no_hidden_task_writes_through_a_temporary_file(self):
        found = {(name, task.get("name")) for name, module, task, hidden in every_task() if hidden and writes(module, task)}
        self.assertEqual(found - set(STAYS), set(), "writes a secret through a temporary file: use secret_file, or give the reason in STAYS")
        self.assertEqual(set(STAYS) - found, set(), "is no longer there: take it out of STAYS")

    def test_each_secret_file_is_hidden_and_encoded(self):
        used = [(name, task, hidden) for name, module, task, hidden in every_task() if module == "secret_file"]
        self.assertGreater(len(used), 10)
        for name, task, hidden in used:
            with self.subTest(file=name, task=task["name"]):
                self.assertIsInstance(task["secret_file"]["mode"], str, "the mode needs quotes")
                self.assertTrue(hidden, "needs no_log: true")
                content = task["secret_file"]["content"]
                self.assertRegex(content, r"b64encode\s*\}\}\s*$|\.content \}\}$")  # .content: from slurp, which encodes

    def test_what_others_may_read_is_on_the_list(self):
        named = {(name, task["name"]) for name, module, task, _ in every_task() if module == "secret_file" and "readable_by_others" in task["secret_file"]}
        self.assertEqual(named, set(READABLE), "gives other accounts a file: only for one that is no secret, with the reason in READABLE")

    @unittest.skipUnless(patch_module_args, "needs Ansible")
    def test_only_a_signing_keys_public_half_is_readable(self):
        [task] = [task for name, module, task, _ in every_task() if module == "secret_file" and (name, task["name"]) in READABLE]
        for file, readable, mode in (("Kexample.org.+013+00001.private", False, "0600"), ("Kexample.org.+013+00001.key", True, "0644"),
                                     ("Kexample.org.+013+00001.state", True, "0644"), ("Kprivate.example.org.+013+00001.private", False, "0600")):
            with self.subTest(file=file):
                got = [templar_render({"item": {"item": f"/keys/{file}"}}, task["secret_file"][name]) for name in ("readable_by_others", "mode")]
                self.assertEqual(got, [readable, mode])

    def test_the_walk_sees_a_task_in_a_hidden_block(self):
        play = [{"hosts": "all", "tasks": [{"no_log": True, "block": [{"name": "a", "ansible.builtin.copy": {}}]}, {"name": "b", "copy": {}},
                                           {"name": "c", "template": {}, "no_log": "{{ hide }}"}]}]
        self.assertEqual([(task["name"], hidden) for module, task, hidden in tasks(play) if writes(module, task)], [("a", True), ("b", False), ("c", True)])

    def test_each_way_to_write_a_task_is_seen(self):
        for task, seen in (({"action": "copy content=x dest=/a"}, True), ({"action": {"module": "ansible.builtin.template", "dest": "/a"}}, True),
                           ({"local_action": "ansible.builtin.copy content=x dest=/a"}, True), ({"local_action": {"module": "copy"}}, True),
                           ({"copy": "content=x dest=/a"}, True), ({"ansible.builtin.uri": {"url": "u", "dest": "/a"}}, True), ({"uri": "url=u dest=/a"}, True),
                           ({"uri": {"url": "u"}, "args": {"dest": "/a"}}, True), ({"action": {"module": "uri", "url": "u", "dest": "/a"}}, True),
                           ({"uri": {"url": "u"}}, False), ({"ansible.builtin.get_url": {"url": "u"}}, True), ({"unarchive": {}}, True),
                           ({"script": "a.sh"}, True), ({"ansible.posix.synchronize": {}}, True), ({"community.general.yaml_file": {}}, True),
                           ({"action": "command true"}, False), ({"secret_file": {}}, False)):
            with self.subTest(task=task):
                self.assertEqual(any(hidden and writes(module, node) for module, node, hidden in tasks([{"no_log": True, **task}])), seen)

    def test_the_arguments_go_through_standard_input_on_a_host_and_on_the_controller(self):
        """ssh reads both sections, the local connection only the first."""
        settings = configparser.ConfigParser()
        settings.read(ANSIBLE / "ansible.cfg")
        for section in ("connection", "ssh_connection"):
            self.assertTrue(settings.getboolean(section, "pipelining"), section)
        self.assertEqual(settings["defaults"]["library"], "plugins/modules")

    @unittest.skipUnless(patch_module_args, "needs Ansible")
    def test_a_template_comes_out_whole(self):
        """With the note on who manages it and the last line's end, as the template module writes it."""
        init_plugin_loader()  # as ansible-playbook does at its start: without it no lookup has its full name
        key = {"name": "key-one", "algorithm": "hmac-sha256", "secret": "c2VjcmV0"}
        got = templar_render({"bind9_server_update_key": key, "ansible_search_path": [str(ANSIBLE / "roles/bind9_server")]},
                             "{{ lookup('ansible.builtin.template', 'update.key.j2') | b64encode }}")
        self.assertEqual(base64.b64decode(got).decode(), "// Ansible managed (bind9_server role): RFC2136 update key.\n"
                         'key "key-one" {\n    algorithm hmac-sha256;\n    secret "c2VjcmV0";\n};\n')


if __name__ == "__main__":
    unittest.main()
