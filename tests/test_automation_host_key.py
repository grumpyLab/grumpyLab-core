# check-fast: slow (over 20 s in make check; make check-fast leaves it out)
"""An automation host's own keys: made on the host by the role playbook_runner, proposed by automation-host-key (grumpyLab-core#418).

The machine and gh are faked; Git, ssh-keygen and Ansible are real, in temporary folders.
"""

import base64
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
import automation_host_key  # noqa: E402
import automation_host_key_read as reader  # noqa: E402
import checkout_paths  # noqa: E402
import github_steps  # noqa: E402
from pve_guest import fingerprint  # noqa: E402

LIST = "metadata/config/private/ansible-login-keys.yaml"
IDENTITY = {"GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.org", "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.org", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def key(letter):
    """A well-formed public key that nobody has the other half of."""
    fields = (b"ssh-ed25519", letter.encode() * 32)
    return "ssh-ed25519 " + base64.b64encode(b"".join(len(field).to_bytes(4, "big") + field for field in fields)).decode()


OLD, NEW, OTHER, DEPLOY = (key(letter) for letter in "onxd")


def git(*words, cwd):
    return subprocess.run(["git", *words], cwd=cwd, check=True, capture_output=True, text=True).stdout


class TextTests(unittest.TestCase):
    def after(self, text):
        changed = reader.with_entry(text, "runner01", NEW, "192.0.2.40")
        return changed, yaml.safe_load(changed)["ansible_login_keys"]

    def test_a_first_entry(self):
        for text in (None, "ansible_login_keys: []\n", "# why\nansible_login_keys: []  # none yet\nansible_login_keys_not_on: [agents]\n"):
            with self.subTest(text=text):
                changed, entries = self.after(text)
                self.assertEqual(entries, [{"name": "runner01", "public_key": NEW, "address": "192.0.2.40"}])
                if text and "not_on" in text:
                    self.assertTrue(changed.startswith("# why\n"))
                    self.assertTrue(changed.endswith("\nansible_login_keys_not_on: [agents]\n"))

    def test_beside_others_and_in_the_place_of_its_own(self):
        other = f"  # the other one\n  - name: runner02\n    public_key: {OTHER}\n    address: 192.0.2.41\n"
        own = f"  - address: 192.0.2.99\n    name: runner01\n    public_key: {OLD}\n"
        for body in (other, own, other + own, own + other, (own + other).replace("\n  ", "\n")[2:]):
            for rest in ("", "\n# who gets none\nansible_login_keys_not_on:\n  - agents\n"):
                with self.subTest(body=body, rest=rest):
                    changed, entries = self.after(f"---\nansible_login_keys:\n{body}{rest}")
                    self.assertIn({"name": "runner01", "public_key": NEW, "address": "192.0.2.40"}, entries)
                    self.assertEqual(len(entries), body.count("name:") + ("runner01" not in body))
                    self.assertNotIn(OLD, changed)
                    self.assertEqual("# the other one" in changed, "# the other one" in body)
                    self.assertTrue(changed.endswith(rest))

    def test_the_same_entry_changes_nothing(self):
        text = f"ansible_login_keys:\n  - {{name: runner01, public_key: {NEW}, address: 192.0.2.40}}\n"
        self.assertEqual(self.after(text)[0], text)

    def test_what_it_cant_change_is_said_and_never_guessed(self):
        inside = f"ansible_login_keys:\n  - name: runner01\n    # a note\n    public_key: {OLD}\n    address: 192.0.2.40\n"
        for text in (inside, f"ansible_login_keys: [{{name: runner01, public_key: {OLD}, address: 192.0.2.40}}]\n"):
            with self.subTest(text=text), self.assertRaisesRegex(reader.ReadError, "Put the entry in by hand"):
                self.after(text)
        for text in ("keys: []\n", "ansible_login_keys:\n", "ansible_login_keys: [runner01]\n"):
            with self.subTest(text=text), self.assertRaises(reader.ReadError):
                self.after(text)


class StepTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.dict(os.environ, IDENTITY))
        self.origin, self.config = root / "origin.git", root / "config"
        git("init", "-q", "--bare", "-b", "main", str(self.origin), cwd=root)
        shutil.copytree(ROOT / "tests/config", self.config)
        git("init", "-q", "-b", "main", cwd=self.config)
        git("add", ".", cwd=self.config)
        git("commit", "-qm", "start", cwd=self.config)
        git("remote", "add", "origin", str(self.origin), cwd=self.config)
        git("push", "-qu", "origin", "main", cwd=self.config)
        self.tree = checkout_paths.Tree(ROOT, self.config)
        self.shown = f"{NEW} runner01\n{DEPLOY} runner01\n"
        self.asked, self.calls, self.out, self.err = [], [], [], []

    def put_list(self, text):
        (self.config / LIST).write_text(text)
        git("add", ".", cwd=self.config)
        git("commit", "-qm", "list", cwd=self.config)
        git("push", "-q", "origin", "main", cwd=self.config)

    def read(self, host="runner01"):
        def asker(name):
            self.asked.append(name)
            return self.shown
        return reader.read(self.tree, host, asker)

    def run_fake(self, argv, **options):
        self.calls.append(argv)
        if argv[0].endswith("scripts/toolbox"):
            try:
                return subprocess.CompletedProcess(argv, 0, "make: noise\n" + json.dumps(self.read()) + "\n", "")
            except reader.ReadError as exc:
                return subprocess.CompletedProcess(argv, 1, "", str(exc))
        if argv[0] == "gh":
            return subprocess.CompletedProcess(argv, 0, "https://example.org/pull/7\n", "")
        return subprocess.run(argv, **options)

    def step(self, *more):
        return automation_host_key.main(["runner01", *more], run=self.run_fake, config=self.config, environ={}, out=self.out.append,
                                        err=self.err.append, stamp="20261225-000000")

    def test_the_entry_comes_from_the_host_and_the_inventory(self):
        data = self.read()
        self.assertEqual(self.asked, ["runner01.lab.example.net"])
        self.assertEqual((data["key"], data["address"], data["changed"], data["old"]), (NEW, "192.0.2.40", True, []))
        self.assertEqual(data["repository"], "git@github.com:example-lab/lab-config.git")

    def test_only_an_automation_host_with_two_good_keys(self):
        with self.assertRaisesRegex(reader.ReadError, "not in the inventory group automation_hosts"):
            self.read("infra01")
        for shown in ("", f"{NEW}\n", f"{NEW}\n{NEW}\n", f"{NEW}\n{DEPLOY[:40]}\n", f"{NEW}\n{DEPLOY}\n{OTHER}\n",
                      f'from="192.0.2.1" {NEW}\n{DEPLOY}\n', "-----BEGIN OPENSSH {0}-----\nx\n".format("PRIVATE" + " KEY")):
            with self.subTest(shown=shown):
                self.shown = shown
                with self.assertRaises(reader.ReadError) as caught:
                    self.read()
                self.assertNotIn("BEGIN", str(caught.exception))
        self.assertEqual(self.asked.count("infra01.lab.example.net"), 0)

    def test_a_key_that_another_host_has_is_refused(self):
        self.put_list(f"ansible_login_keys:\n  - name: runner02\n    public_key: {NEW}\n    address: 192.0.2.41\n")
        with self.assertRaisesRegex(reader.ReadError, "the key is listed twice"):
            self.read()

    def test_a_held_draft_replaces_the_old_key(self):
        self.put_list(f"ansible_login_keys:\n  - name: runner01\n    public_key: {OLD}\n    address: 192.0.2.40\n")
        self.assertEqual(self.step(), 0, self.err)
        branch = "automation-key/runner01-20261225-000000"
        text = git("show", f"{branch}:{LIST}", cwd=self.origin)
        self.assertIn(NEW, text)
        self.assertNotIn(OLD, text)
        self.assertEqual(git("diff", "--name-only", "main", branch, cwd=self.origin).split(), [LIST])
        gh = next(call for call in self.calls if call[0] == "gh")
        self.assertIn("--draft", gh)
        self.assertEqual(gh[gh.index("--label") + 1], "hold")
        body = gh[gh.index("--body") + 1]
        for part in (fingerprint(NEW), fingerprint(OLD), "from 192.0.2.40", "https://github.com/example-lab/lab-config/settings/keys", DEPLOY,
                     'Leave "Allow write access" off'):
            self.assertIn(part, body)
        self.assertIn(DEPLOY, self.out[-1])
        self.assertEqual(git("worktree", "list", cwd=self.config).count("\n"), 1, "the temporary worktree is gone")

    def test_a_dry_run_shows_the_entry_and_pushes_nothing(self):
        self.assertEqual(self.step("--dry-run"), 0, self.err)
        said = "\n".join(self.out)
        for line in ("+  - name: runner01", f"+    public_key: {NEW}", "+    address: 192.0.2.40", DEPLOY):
            self.assertIn(line, said)
        self.assertFalse(any(call[0] == "gh" for call in self.calls))
        self.assertEqual(git("branch", "--list", cwd=self.origin).split(), ["*", "main"])

    def test_a_listed_key_opens_nothing_and_still_shows_the_deploy_key(self):
        self.put_list(f"ansible_login_keys:\n  - name: runner01\n    public_key: {NEW}\n    address: 192.0.2.40\n")
        self.assertEqual(self.step(), 0, self.err)
        self.assertFalse(any(call[0] == "gh" for call in self.calls))
        self.assertIn("nothing to open", self.out[0])
        self.assertIn(DEPLOY, self.out[-1])

    def test_a_host_that_shows_nothing_stops_before_a_branch(self):
        self.shown = ""
        self.assertEqual(self.step(), 1)
        self.assertIn("doesn't show two", self.err[0])
        self.assertEqual(self.out, [])
        self.assertEqual(git("branch", "--list", cwd=self.config).split(), ["*", "main"])

    def test_the_name_is_checked_before_it_goes_into_a_command(self):
        for name in ("runner01;id", "Runner01", "$(id)", "-x", "a b"):
            with self.subTest(name=name), mock.patch("sys.stderr"), self.assertRaises(SystemExit):
                automation_host_key.main([name], run=self.fail)

    def test_the_toolbox_may_push_its_branches(self):
        self.assertTrue(github_steps.BRANCH.fullmatch("automation-key/runner01-20261225-000000"))


class RoleTests(unittest.TestCase):
    """The role's own tasks for a key, with its folders moved into this test's."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.private, self.public = self.root / "etc", self.root / "share"
        self.private.mkdir(mode=0o700)
        role = ROOT / "orchestration/ansible/roles/playbook_runner/tasks"
        moved = (role / "key.yml").read_text().replace("/usr/local/share/playbook-runner", str(self.public))
        tasks = yaml.safe_load(moved)

        def without_owner(task):
            for name, value in task.items():
                if isinstance(value, dict):
                    value.pop("owner", None)
                    value.pop("group", None)
                if name == "block":
                    for one in value:
                        without_owner(one)
        for task in tasks:
            without_owner(task)
        (self.root / "key.yml").write_text(yaml.safe_dump(tasks))
        call = next(task for task in yaml.safe_load((role / "main.yml").read_text()) if task.get("ansible.builtin.include_tasks") == "key.yml")
        call["ansible.builtin.include_tasks"] = str(self.root / "key.yml")
        self.folders = [pair["folder"] for pair in call["loop"]]
        for pair in call["loop"]:
            pair["folder"] = str(self.private)
        (self.root / "play.yml").write_text(yaml.safe_dump([{"hosts": "all", "gather_facts": False, "connection": "local", "tasks": [call]}]))

    def converge(self, *more):
        run = subprocess.run(["ansible-playbook", "-i", "runner01,", str(self.root / "play.yml"), *more], cwd=ROOT / "orchestration/ansible",
                             capture_output=True, text=True)
        return run.returncode, " ".join((run.stdout + run.stderr).split())

    def test_both_are_made_once_and_only_the_public_halves_are_shown(self):
        code, said = self.converge("--check")
        self.assertEqual((code, list(self.private.iterdir())), (0, []), said)
        self.assertIn("NOT PREVIEWED", said)
        (self.private / "key.new").write_text("half a key")  # a run that broke off
        code, said = self.converge()
        self.assertEqual(code, 0, said)
        self.assertEqual(sorted(path.name for path in self.private.iterdir()), ["deploy-key", "key"])
        first = {path.name: path.read_bytes() for path in self.private.iterdir()}
        self.assertEqual({path.stat().st_mode & 0o777 for path in self.private.iterdir()}, {0o600})
        shown = [(self.public / name).read_text() for name in ("ansible-login.pub", "deploy-key.pub")]
        self.assertNotEqual(*(line.split()[1] for line in shown))
        for line in shown:
            self.assertRegex(line, r"^ssh-ed25519 \S+ runner01\n$")
        self.assertEqual({(self.public / name).stat().st_mode & 0o777 for name in ("ansible-login.pub", "deploy-key.pub")}, {0o644})
        for more in ((), ("--check",)):
            code, said = self.converge(*more, "-vvv")
            self.assertEqual(code, 0, said)
            self.assertIn("changed=0", said)
            self.assertNotIn("PRIVATE KEY", said)
        self.assertEqual({path.name: path.read_bytes() for path in self.private.iterdir()}, first)

    def test_a_key_that_is_there_is_never_replaced(self):
        for what in (b"", b"damaged\n"):
            with self.subTest(what=what):
                (self.private / "key").write_bytes(what)
                code, said = self.converge()
                self.assertNotEqual(code, 0)
                self.assertIn("It was left as it is", said)
                self.assertEqual((self.private / "key").read_bytes(), what)
        (self.private / "key").unlink()
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "a passphrase", "-f", str(self.private / "key")], check=True)
        before = (self.private / "key").read_bytes()
        code, said = self.converge()
        self.assertNotEqual(code, 0)
        self.assertIn("without a passphrase", said)
        self.assertEqual((self.private / "key").read_bytes(), before)

    def test_the_paths_are_the_same_everywhere(self):
        pairs = next(task["loop"] for task in yaml.safe_load((ROOT / "orchestration/ansible/roles/playbook_runner/tasks/main.yml").read_text())
                     if task.get("ansible.builtin.include_tasks") == "key.yml")
        self.assertEqual(reader.PUBLIC, [f"/usr/local/share/playbook-runner/{pair['public']}" for pair in pairs])
        self.assertEqual([pair["file"] for pair in pairs], ["key", "deploy-key"])
        # Only the first one goes into the container.
        self.assertEqual(self.folders, ["{{ playbook_runner_local }}/playbook-runner/secrets", "/etc/playbook-runner"])


if __name__ == "__main__":
    unittest.main()
