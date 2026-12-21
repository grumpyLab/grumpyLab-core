"""host-key-repin: after a rebuild, pin the new key on a branch and open its PR.

The toolbox read and gh are faked; Git is real, against a bare origin in a
temporary folder.
"""

import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import host_key_repin  # noqa: E402
from pve_guest import fingerprint  # noqa: E402

OLD = "ssh-ed25519 " + base64.b64encode(b"old-key").decode()
NEW = "ssh-ed25519 " + base64.b64encode(b"new-key").decode()
OTHER = "ssh-ed25519 " + base64.b64encode(b"other-host").decode()
KNOWN = "metadata/config/private/ssh/known_hosts"
IDENTITY = {"GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.org",
            "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.org",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def git(*words, cwd):
    return subprocess.run(["git", *words], cwd=cwd, check=True, capture_output=True, text=True).stdout


class RepinTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, IDENTITY)
        self.env.start()
        self.origin = root / "origin.git"
        git("init", "--bare", "-b", "main", str(self.origin), cwd=root)
        self.config = root / "config"
        git("init", "-b", "main", str(self.config), cwd=root)
        (self.config / KNOWN).parent.mkdir(parents=True)
        (self.config / KNOWN).write_text(f"app01.lab.example.net,app01 {OLD}\nother01 {OTHER}\n")
        git("add", ".", cwd=self.config)
        git("commit", "-m", "start", cwd=self.config)
        git("remote", "add", "origin", str(self.origin), cwd=self.config)
        git("push", "-u", "origin", "main", cwd=self.config)
        self.read_key = NEW
        self.calls, self.out, self.err = [], [], []

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def run_fake(self, argv, **kwargs):
        self.calls.append(argv)
        if argv[0].endswith("scripts/toolbox"):
            data = {"host": "app01.lab.example.net", "node": "node1", "vmid": 1053,
                    "names": ["app01.lab.example.net", "app01"],
                    "keys": [{"key": self.read_key, "fingerprint": fingerprint(self.read_key)}],
                    "pinned": [fingerprint(OLD)] if self.read_key != OLD else []}
            stdout = "make[1]: noise\n" + json.dumps(data) + "\n"
            return subprocess.CompletedProcess(argv, 0, stdout, "node1/1053: ssh-ed25519 SHA256:x\n")
        if argv[0] == "gh":
            return subprocess.CompletedProcess(argv, 0, "https://example.org/pull/7\n", "")
        return subprocess.run(argv, **kwargs)

    def repin(self, *argv, environ=None):
        return host_key_repin.main(["app01.lab.example.net", *argv], run=self.run_fake, config=self.config,
                                   environ=environ if environ is not None else {}, out=self.out.append,
                                   err=self.err.append, stamp="20261220-000000")

    def branch_file(self, branch):
        return git("show", f"{branch}:{KNOWN}", cwd=self.origin)

    def test_new_key_is_pinned_on_a_branch_and_a_held_draft_is_opened(self):
        self.assertEqual(self.repin(), 0, self.err)
        text = self.branch_file("host-key/app01-20261220-000000")
        self.assertIn(f"app01.lab.example.net,app01 {NEW}", text)
        self.assertNotIn(OLD, text)
        self.assertIn(f"other01 {OTHER}", text)
        gh = next(call for call in self.calls if call[0] == "gh")
        self.assertIn("--draft", gh)
        self.assertEqual(gh[gh.index("--label") + 1], "hold")
        title, body = gh[gh.index("--title") + 1], gh[gh.index("--body") + 1]
        self.assertTrue(title.startswith("HOLD until reviewed: "))
        self.assertIn(fingerprint(NEW), body)
        self.assertIn(fingerprint(OLD), body)
        self.assertEqual(self.out, ["https://example.org/pull/7"])
        self.assertEqual(git("show", f"main:{KNOWN}", cwd=self.origin).count(OLD), 1, "main is untouched")
        self.assertEqual(git("worktree", "list", cwd=self.config).count("\n"), 1, "the temporary worktree is gone")

    def test_the_read_goes_through_the_toolbox_as_json(self):
        self.repin("--node", "node1")
        read = self.calls[0]
        self.assertTrue(read[0].endswith("scripts/toolbox"))
        self.assertIn("HOST_KEY_ARGS=app01.lab.example.net --json --node node1", read)

    def test_already_pinned_opens_nothing(self):
        self.read_key = OLD
        self.assertEqual(self.repin(), 0, self.err)
        self.assertFalse(any(call[0] == "gh" for call in self.calls))
        self.assertNotIn("host-key/", git("branch", "--list", cwd=self.config))
        self.assertIn("already pinned", self.out[0])

    def test_dry_run_pushes_nothing(self):
        self.assertEqual(self.repin("--dry-run"), 0, self.err)
        self.assertFalse(any(call[0] == "gh" for call in self.calls))
        self.assertEqual(git("for-each-ref", "--format=%(refname:short)", "refs/heads", cwd=self.origin).strip(), "main")
        self.assertIn(NEW.split()[1], "\n".join(self.out))

    def test_branch_prefix_for_an_agent(self):
        self.assertEqual(self.repin("--branch-prefix", "agent-b/host-key-"), 0, self.err)
        self.assertIn(f"app01.lab.example.net,app01 {NEW}", self.branch_file("agent-b/host-key-app01-20261220-000000"))

    def test_refused_in_the_toolbox(self):
        self.assertEqual(self.repin(environ={"GRUMPYLAB_TOOLBOX": "1"}), 2)
        self.assertEqual(self.calls, [])

    def test_a_failed_read_stops_before_git(self):
        def failing(argv, **kwargs):
            self.calls.append(argv)
            return subprocess.CompletedProcess(argv, 1, "", "no VM named 'app01'\n")
        rc = host_key_repin.main(["app01.lab.example.net"], run=failing, config=self.config, environ={},
                                 out=self.out.append, err=self.err.append)
        self.assertEqual(rc, 1)
        self.assertEqual(len(self.calls), 1)

    def test_parse_read_ignores_other_lines(self):
        with self.assertRaises(host_key_repin.RepinError):
            host_key_repin.parse_read("make: nothing\n{}\n")


if __name__ == "__main__":
    unittest.main()
