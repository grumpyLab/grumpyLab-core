"""scripts/github_steps.py, and host-key-repin in the toolbox: what each step does on GitHub, and nothing more (#307).

Git is real, against bare repositories in a temporary folder that stand in for
https://github.com. gh is a recorder, the token comes from the local stand-in for
GitHub's API, and the questions are answered by the test. No GitHub and no real key.
"""

import base64
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import command_token  # noqa: E402
import coordinator_github as cg  # noqa: E402
import github_check  # noqa: E402
import github_steps as steps  # noqa: E402
import host_key_repin  # noqa: E402
import configuration  # noqa: E402,F401  (the configuration the tests are given)
from pve_guest import fingerprint  # noqa: E402
from test_agent_host_github import FakeGitHub, ORG, PERMISSIONS, TOKEN, rsa  # noqa: E402
from test_coordinator_github import new_key, pem  # noqa: E402

APP = "example-coordinator"
OLD, NEW = ("ssh-ed25519 " + base64.b64encode(text).decode() for text in (b"old-key", b"new-key"))
CA = f"{steps.CA_FOLDER}/node01.pem"
GH = r'''#!/usr/bin/env python3
import json, os, sys
body = None if sys.stdin.isatty() or "--input" not in sys.argv else json.load(sys.stdin)
with open("FOLDER/gh-calls", "a") as log:
    log.write(json.dumps({"argv": sys.argv[1:], "body": body, "token": os.environ.get("GH_TOKEN")}) + "\n")
if os.path.exists("FOLDER/gh-fails"):
    sys.exit("HTTP 403")
if body is None and "/issues/" in sys.argv[2]:
    print(json.dumps({"state": "open"}))
    sys.exit()
print(json.dumps({"number": 7, "html_url": "https://github.com/x/pull/7"} if sys.argv[2].endswith("/pulls") else [{"name": "hold"}]))
'''


def git(*words, cwd):
    return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.net", *words], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


@unittest.skipIf(rsa is None, "needs cryptography (the toolbox has it)")
class StepTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        key = new_key()
        (self.folder / "app.pem").write_bytes(pem(key))
        (self.folder / "app.pem").chmod(0o600)
        settings = {"app": APP, "app_id": "12345", "installation_id": "678", "org": ORG, "permissions": PERMISSIONS,
                    "key_file": "app.pem"}
        self.github = FakeGitHub(key.public_key(), app=APP)
        self.addCleanup(self.github.stop)
        home, programs = self.folder / "home", self.folder / "bin"
        home.mkdir()
        programs.mkdir()
        (programs / "gh").write_text(GH.replace("FOLDER", str(home)))
        (programs / "gh").chmod(0o755)
        self.home = home
        self.core, self.config = self.clone("example-core", {"README.md": "core\n"}), self.clone("example-config", {
            steps.KNOWN_HOSTS: f"app01.lab.example.net,app01 {OLD}\n", CA: "old ca\n",
            steps.IDENTITIES: 'identities:\n  agents:\n    - "Agent A <1+example-agent-a[bot]@users.noreply.github.com>"\n'
                              f'    - "Coordinator <3000003+{APP}[bot]@users.noreply.github.com>"\n'})
        for patcher in (mock.patch.object(cg, "app_settings", lambda: settings),
                        mock.patch.object(cg, "token_dir", lambda: self.folder / cg.FOLDER),
                        mock.patch.object(cg, "API_URL", self.github.url),
                        # Local repositories stand in for https://github.com.
                        mock.patch.object(command_token, "REMOTE", f"file://{self.folder}/github"),
                        mock.patch.object(steps, "tree", lambda: SimpleNamespace(core=self.core, config=self.config)),
                        mock.patch.object(steps, "config_path", lambda name: self.config / name),
                        mock.patch.object(steps, "require_live", lambda: self.config),
                        mock.patch.dict(os.environ, {"GRUMPYLAB_TOOLBOX": "1", "HOME": str(home),
                                                     "PATH": f"{programs}{os.pathsep}{os.environ['PATH']}"})):
            self.enterContext(patcher)
        self.answer = "open"
        self.enterContext(mock.patch.object(steps, "ask", lambda question: self.answer))

    def clone(self, name, files):
        origin = self.folder / "github" / ORG / f"{name}.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        checkout = self.folder / name
        subprocess.run(["git", "init", "-q", "-b", "main", str(checkout)], check=True)
        for path, text in files.items():
            (checkout / path).parent.mkdir(parents=True, exist_ok=True)
            (checkout / path).write_text(text)
        git("add", ".", cwd=checkout)
        git("commit", "-qm", "start", cwd=checkout)
        git("push", "-q", str(origin), "main", cwd=checkout)
        git("remote", "add", "origin", f"https://github.com/{ORG}/{name}.git", cwd=checkout)
        return checkout

    def origin(self, name):
        return self.folder / "github" / ORG / f"{name}.git"

    def merge_on_github(self, name, files):
        """A commit on GitHub's main that no checkout has yet."""
        with tempfile.TemporaryDirectory() as other:
            subprocess.run(["git", "clone", "-q", str(self.origin(name)), other], check=True)
            for path, text in files.items():
                (Path(other) / path).write_text(text)
            git("add", ".", cwd=other)
            git("commit", "-qm", "later", cwd=other)
            git("push", "-q", "origin", "main", cwd=other)
            return git("rev-parse", "HEAD", cwd=other)

    def run_step(self, *argv, call=None):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            code = call() if call else steps.main(list(argv))
        self.assertNotIn(TOKEN, out.getvalue() + err.getvalue())
        # Every token that was made was given back.
        self.assertEqual(len(self.github.revoked), len(self.github.requests))
        return code, out.getvalue(), err.getvalue()

    def asked(self):
        """The rights of each token that was asked for, and its repositories."""
        return [(body.get("repositories"), body["permissions"]) for _, _, body in self.github.requests]

    def gh_calls(self):
        log = self.home / "gh-calls"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def branches(self):
        return git("for-each-ref", "--format=%(refname:short)", "refs/heads", cwd=self.origin("example-config")).split()

    def test_fetch_shows_both_commits_and_changes_no_file(self):
        commits = {name: self.merge_on_github(name, {"new": "x\n"}) for name in ("example-core", "example-config")}
        code, out, err = self.run_step("fetch")
        self.assertEqual(code, 0, err)
        self.assertEqual(out, f"CORE_MAIN={commits['example-core']}\nCONFIG_MAIN={commits['example-config']}\n")
        for checkout in (self.core, self.config):
            self.assertFalse((checkout / "new").exists())
        # The core is public: one token, for the configuration, that may only read.
        self.assertEqual(self.asked(), [(["example-config"], command_token.READ)])

    def test_update_brings_both_forward(self):
        for name in ("example-core", "example-config"):
            self.merge_on_github(name, {"new": "x\n"})
        code, out, err = self.run_step("update")
        self.assertEqual(code, 0, err)
        self.assertTrue((self.core / "new").exists() and (self.config / "new").exists())
        self.assertIn("up to date", self.run_step("update")[1])

    def test_update_leaves_local_work_alone(self):
        self.merge_on_github("example-config", {"new": "x\n"})
        head = git("rev-parse", "HEAD", cwd=self.config)
        (self.config / steps.KNOWN_HOSTS).write_text("mine\n")
        code, _, err = self.run_step("update")
        self.assertEqual(code, 1)
        self.assertIn("has local changes, so nothing was touched", err)
        self.assertEqual((self.config / steps.KNOWN_HOSTS).read_text(), "mine\n")
        git("checkout", "-q", "--", ".", cwd=self.config)
        git("checkout", "-q", "-b", "work", cwd=self.config)
        self.assertIn("is on work, not main", self.run_step("update")[2])
        git("checkout", "-q", "main", cwd=self.config)
        git("commit", "-q", "--allow-empty", "-m", "local", cwd=self.config)
        self.assertIn("commits that aren't on GitHub", self.run_step("update")[2])
        self.assertEqual(git("rev-parse", "HEAD~1", cwd=self.config), head)

    def test_update_takes_pins_that_were_merged_meanwhile(self):
        pins = {steps.KNOWN_HOSTS: f"app01 {NEW}\n", f"{steps.CA_FOLDER}/node02.pem": "new ca\n"}
        self.merge_on_github("example-config", pins)
        for name, text in pins.items():
            (self.config / name).write_text(text)
        code, _, err = self.run_step("update")
        self.assertEqual(code, 0, err)
        self.assertEqual(git("status", "--porcelain", cwd=self.config), "")
        self.assertEqual((self.config / steps.KNOWN_HOSTS).read_text(), f"app01 {NEW}\n")

    def test_pins_opens_one_held_draft_with_only_the_pins(self):
        (self.config / steps.KNOWN_HOSTS).write_text(f"app01 {NEW}\n")
        (self.config / f"{steps.CA_FOLDER}/node02.pem").write_text("new ca\n")
        (self.config / steps.IDENTITIES).write_text((self.config / steps.IDENTITIES).read_text() + "# another change\n")
        code, out, err = self.run_step("pins")
        self.assertEqual(code, 0, err)
        self.assertIn("https://github.com/x/pull/7", out)
        [branch] = [name for name in self.branches() if name != "main"]
        self.assertRegex(branch, r"^pins/\d{8}-\d{6}$")
        origin = self.origin("example-config")
        self.assertEqual(git("diff", "--name-only", "main", branch, cwd=origin).splitlines(),
                         [f"{steps.CA_FOLDER}/node02.pem", steps.KNOWN_HOSTS])
        self.assertEqual(git("log", "-1", "--format=%an <%ae> %cn", branch, cwd=origin),
                         f"Coordinator <3000003+{APP}[bot]@users.noreply.github.com> Coordinator")
        opened, labelled = self.gh_calls()
        self.assertEqual(opened["argv"][:2], ["api", f"repos/{ORG}/example-config/pulls"])
        self.assertEqual((opened["body"]["draft"], opened["body"]["base"], opened["body"]["head"]), (True, "main", branch))
        self.assertTrue(opened["body"]["title"].startswith("HOLD until "))
        self.assertIn("Opened by `make pins-pr`, which the operator ran in the toolbox.", opened["body"]["body"])
        self.assertEqual((labelled["argv"][1], labelled["body"]), (f"repos/{ORG}/example-config/issues/7/labels", {"labels": ["hold"]}))
        # Reading first; the token that may write comes only after the answer.
        self.assertEqual(self.asked(), [(["example-config"], command_token.READ), (["example-config"], command_token.WRITE)])
        self.assertEqual(git("worktree", "list", cwd=self.config).count("\n"), 0, "the temporary worktree is gone")
        self.assertEqual((self.config / steps.KNOWN_HOSTS).read_text(), f"app01 {NEW}\n", "the checkout keeps its pins")

    def test_pins_without_the_word_asks_for_no_writing_token(self):
        (self.config / steps.KNOWN_HOSTS).write_text(f"app01 {NEW}\n")
        for answer in ("", "yes", None):
            with self.subTest(answer=answer):
                self.answer = answer
                code, _, err = self.run_step("pins")
                self.assertEqual(code, 1)
                self.assertIn("nothing was pushed", err)
        self.assertEqual({tuple(rights.items()) for _, rights in self.asked()}, {tuple(command_token.READ.items())})
        self.assertEqual((self.branches(), self.gh_calls()), (["main"], []))

    def test_pins_never_undoes_what_was_merged_meanwhile(self):
        (self.config / steps.KNOWN_HOSTS).write_text(f"app01 {NEW}\n")
        self.merge_on_github("example-config", {steps.KNOWN_HOSTS: f"app01 {OLD}\nother {OLD}\n"})
        code, _, err = self.run_step("pins")
        self.assertEqual(code, 1)
        self.assertIn("has changed on GitHub since", err)
        self.assertEqual(self.branches(), ["main"])

    def test_no_step_can_push_to_main_or_over_a_branch_or_merge(self):
        for branch in ("main", "pins/", "pins/../main", "pins/x y", "refs/heads/main", "host-key/x:refs/heads/main", "agent-a/x"):
            with self.subTest(branch=branch), self.assertRaisesRegex(cg.CoordinatorError, "no branch that a step may push"):
                steps.propose(self.config, "example-config", branch, "t", "b")
        self.assertEqual(self.github.requests, [])
        git("branch", "pins/taken", "main", cwd=self.origin("example-config"))
        git("commit", "-q", "--allow-empty", "-m", "x", cwd=self.config)
        with self.assertRaisesRegex(cg.CoordinatorError, "git push"):
            steps.propose(self.config, "example-config", "pins/taken", "t", "b")
        for name in ("github_steps.py", "command_token.py", "host_key_repin.py"):
            text = (ROOT / "scripts" / name).read_text()
            for word in ('"pr", "merge"', "/merge\"", "mergePullRequest", "auto_merge"):
                self.assertNotIn(word, text, name)

    def test_a_refusal_by_github_says_that_the_branch_is_there(self):
        (self.config / steps.KNOWN_HOSTS).write_text(f"app01 {NEW}\n")
        (self.home / "gh-fails").touch()
        code, _, err = self.run_step("pins")
        self.assertEqual(code, 1)
        self.assertRegex(err, r"branch pins/\S+ is pushed, but GitHub refused")

    def test_host_key_repin_in_the_toolbox(self):
        data = {"host": "app01.lab.example.net", "node": "node1", "vmid": 1053, "names": ["app01.lab.example.net", "app01"],
                "keys": [{"key": NEW, "fingerprint": fingerprint(NEW)}], "pinned": [fingerprint(OLD)]}
        reads = []

        def run(argv, **options):
            if argv[0] == "make":
                reads.append(argv)
                return subprocess.CompletedProcess(argv, 0, json.dumps(data) + "\n", "")
            return subprocess.run(argv, **options)

        def repin(*more):
            return self.run_step(call=lambda: host_key_repin.main(["app01.lab.example.net", *more], run=run, config=self.config,
                                                                  stamp="20261220-000000"))

        code, _, err = repin("--branch-prefix", "agent-b/")
        self.assertEqual((code, reads), (2, []), err)
        code, out, err = repin("--dry-run")
        self.assertEqual(code, 0, err)
        self.assertEqual({rights["contents"] for _, rights in self.asked()}, {"read"})
        git("branch", "-D", "host-key/app01-20261220-000000", cwd=self.config)
        code, out, err = repin()
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "https://github.com/x/pull/7")
        self.assertEqual(reads[-1][:3], ["make", "-s", "pve-host-key"])
        self.assertIn("host-key/app01-20261220-000000", self.branches())
        self.assertIn("Opened by `make host-key-repin REPIN_HOST=app01.lab.example.net`", self.gh_calls()[0]["body"]["body"])
        self.assertEqual(self.asked()[-1], (["example-config"], command_token.WRITE))

    def test_the_github_check_reads_every_repository_and_can_write_nowhere(self):
        seen = []

        def read(wanted, call):
            seen.append(call(["repos/x"]))
            return {}

        with mock.patch.object(github_check, "read_github", read), mock.patch.object(github_check, "compare", lambda *_: []), \
                mock.patch.object(github_check, "CONFIG", self.config / steps.IDENTITIES), \
                mock.patch.object(github_check.bootstrap_levels, "ticket_problems",
                                  lambda levels, state: seen.append(state("example-org/core#7")) or []):
            code, _, err = self.run_step(call=lambda: github_check.main([]))
        self.assertEqual(code, 0, err)
        [(repositories, rights)] = self.asked()
        self.assertIsNone(repositories)
        self.assertEqual(rights, {name: "read" for name in PERMISSIONS})
        # The tickets of the bootstrap's steps are read with the same token.
        self.assertEqual(seen[-1], "open")
        self.assertEqual([(call["argv"][1], call["token"]) for call in self.gh_calls()],
                         [("repos/x", TOKEN), ("repos/example-org/core/issues/7", TOKEN)])
        with self.assertRaisesRegex(cg.CoordinatorError, "may only read"):
            command_token.command_token(command_token.EVERY_REPOSITORY, command_token.WRITE).__enter__()

    def test_another_origin_or_no_toolbox_stops(self):
        git("remote", "set-url", "origin", "https://github.com/somebody/example-config.git", cwd=self.config)
        self.assertIn("not a repository of", self.run_step("fetch")[2])
        with mock.patch.dict(os.environ, {"GRUMPYLAB_TOOLBOX": ""}):
            self.assertIn("runs in the toolbox", self.run_step("update")[2])
        self.assertEqual(self.github.requests, [])


if __name__ == "__main__":
    unittest.main()
