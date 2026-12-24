"""scripts/command_token.py: one token for one command, for one repository, always revoked (#307).

Runs against the local stand-in for GitHub's API from test_agent_host_github, with a key
made in the test. No GitHub, no real key, and nothing in the checkout's key folder.
"""

import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import command_token as ct  # noqa: E402
import coordinator_github as cg  # noqa: E402
import configuration  # noqa: E402,F401  (the configuration the tests are given)
from test_agent_host_github import FakeGitHub, ORG, PERMISSIONS, TOKEN, rsa  # noqa: E402
from test_coordinator_github import new_key, pem  # noqa: E402

# A command as a script of its own, for the ways in which it can end from outside.
COMMAND = """
import sys, time
sys.path[:0] = [{scripts!r}]
import command_token as ct, coordinator_github as cg
from pathlib import Path
cg.API_URL = {url!r}
cg.app_settings = lambda: {settings!r}
cg.token_dir = lambda: Path({folder!r}) / cg.FOLDER
with ct.command_token("example-config", ct.READ) as github:
    print("ready", flush=True)
    time.sleep(30)
"""


@unittest.skipIf(rsa is None, "needs cryptography (the toolbox has it)")
class CommandTokenTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        key = new_key()
        (self.folder / "app.pem").write_bytes(pem(key))
        (self.folder / "app.pem").chmod(0o600)
        self.settings = {"app": "example-coordinator", "app_id": "12345", "installation_id": "678", "org": ORG,
                         "permissions": {**PERMISSIONS, "issues": "write"}, "key_file": "app.pem"}
        self.github = FakeGitHub(key.public_key(), app="example-coordinator")
        self.addCleanup(self.github.stop)
        self.enterContext(mock.patch.object(cg, "app_settings", lambda: self.settings))
        self.enterContext(mock.patch.object(cg, "token_dir", lambda: self.folder / cg.FOLDER))
        self.enterContext(mock.patch.object(cg, "API_URL", self.github.url))
        self.enterContext(mock.patch.dict(os.environ, {"GRUMPYLAB_TOOLBOX": "1"}))
        self.programs = self.folder / "bin"
        self.programs.mkdir()

    def program(self, name, text):
        (self.programs / name).write_text(text)
        (self.programs / name).chmod(0o755)
        self.enterContext(mock.patch.dict(os.environ, {"PATH": f"{self.programs}{os.pathsep}{os.environ['PATH']}"}))

    def assert_revoked(self, times=1):
        self.assertEqual(self.github.revoked, [("/installation/token", f"token {TOKEN}")] * times)

    def test_it_asks_for_one_repository_and_the_named_rights_and_revokes(self):
        with ct.command_token("example-config", ct.WRITE) as github:
            self.assertEqual(github.url, f"https://github.com/{ORG}/example-config.git")
            self.assertEqual(self.github.revoked, [])
        [(path, _, body)] = self.github.requests
        self.assertEqual(path, "/app/installations/678/access_tokens")
        self.assertEqual(body, {"repositories": ["example-config"], "permissions": ct.WRITE})
        self.assert_revoked()

    def test_a_failed_or_interrupted_command_revokes_too(self):
        for error in (ValueError, KeyboardInterrupt, SystemExit):
            with self.subTest(error=error), self.assertRaises(error):
                with ct.command_token("example-config", ct.READ):
                    raise error("x")
        self.assert_revoked(3)

    def test_a_kill_and_a_closed_terminal_revoke_too(self):
        script = COMMAND.format(scripts=str(ROOT / "scripts"), url=self.github.url, settings=self.settings,
                                folder=str(self.folder))
        for count, number in enumerate((signal.SIGTERM, signal.SIGHUP, signal.SIGINT), 1):
            with self.subTest(signal=number):
                process = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE,
                                           stderr=subprocess.DEVNULL, text=True)
                self.addCleanup(process.stdout.close)
                self.assertEqual(process.stdout.readline(), "ready\n")
                process.send_signal(number)
                self.assertNotEqual(process.wait(timeout=20), 0)
                self.assert_revoked(count)

    def test_a_token_that_can_do_more_is_revoked_and_never_handed_over(self):
        for change, message in (({"repository_selection": "all", "repositories": None}, "isn't for example-config alone"),
                                ({"repositories": [{"name": "example-config"}, {"name": "other"}]}, "alone"),
                                ({"permissions": {**ct.READ, "contents": "write"}}, "not asked for: contents"),
                                ({"permissions": {**ct.READ, "administration": "read"}}, "not asked for: administration"),
                                ({"permissions": {**ct.READ, "contents": "admin"}}, "not asked for: contents")):
            with self.subTest(change=change):
                self.github.revoked.clear()
                self.github.change = change
                with self.assertRaisesRegex(ct.CoordinatorError, message):
                    with ct.command_token("example-config", ct.READ):
                        self.fail("the token was handed over")
                self.assert_revoked()

    def test_nothing_is_asked_of_github_outside_the_toolbox_or_beyond_the_app(self):
        with mock.patch.dict(os.environ, {"GRUMPYLAB_TOOLBOX": ""}), \
                self.assertRaisesRegex(ct.CoordinatorError, "runs in the toolbox"):
            ct.command_token("example-config", ct.READ).__enter__()
        for name in ("", "a/b", "../x", "a b"):
            with self.subTest(name=name), self.assertRaisesRegex(ct.CoordinatorError, "not a repository's name"):
                ct.command_token(name, ct.READ).__enter__()
        with self.assertRaisesRegex(ct.CoordinatorError, "doesn't have these rights: administration"):
            ct.command_token("example-config", {"administration": "write"}).__enter__()
        self.assertEqual(self.github.requests, [])

    def test_a_revocation_that_fails_is_said_and_shows_no_token(self):
        errors = io.StringIO()
        with mock.patch("sys.stderr", errors), ct.command_token("example-config", ct.READ):
            self.github.stop()
        self.assertIn("could not be revoked", errors.getvalue())
        self.assertIn("it ends by itself at 20", errors.getvalue())
        self.assertNotIn(TOKEN, errors.getvalue())

    def test_only_git_and_gh_get_the_token_and_nothing_else_of_the_callers(self):
        self.program("gh", '#!/bin/sh\nenv > "$OUT"\nls -A "$GH_CONFIG_DIR" > "$OUT.settings"\n'
                           'tr "\\0" " " < /proc/$$/cmdline > "$OUT.line"\n')
        out = self.folder / "seen"
        theirs = {"OUT": str(out), "GITHUB_TOKEN": "theirs", "GH_HOST": "example.org", "GH_CONFIG_DIR": "/theirs",
                  "GIT_TRACE_CURL": "1", "GIT_DIR": "/theirs"}
        with mock.patch.dict(os.environ, theirs), ct.command_token("example-config", ct.READ) as github:
            github.run(["gh", "api", "x"], check=True)
            with self.assertRaisesRegex(ct.CoordinatorError, "only git and gh get the token"):
                github.run(["env"])
            self.assertNotIn(TOKEN, repr(github))
        seen = dict(line.split("=", 1) for line in out.read_text().splitlines() if "=" in line)
        self.assertEqual((seen["GH_TOKEN"], seen["GH_REPO"]), (TOKEN, f"{ORG}/example-config"))
        for name in ("GITHUB_TOKEN", "GH_HOST", "GIT_TRACE_CURL", "GIT_DIR"):
            self.assertNotIn(name, seen)
        self.assertFalse(Path(seen["GH_CONFIG_DIR"]).exists(), "the settings folder outlived the command")
        self.assertEqual(Path(f"{out}.settings").read_text(), "")
        if Path("/proc/self/cmdline").exists():
            self.assertNotIn(TOKEN, Path(f"{out}.line").read_text())
        self.assertNotIn("GH_TOKEN", os.environ)

    def test_git_gets_it_for_this_repository_only_and_runs_no_hook(self):
        repository = self.folder / "checkout"
        subprocess.run(["git", "init", "-q", str(repository)], check=True)
        hook = repository / ".git/hooks/post-checkout"
        hook.write_text(f"#!/bin/sh\ntouch {self.folder}/hook-ran\n")
        hook.chmod(0o755)

        def fill(github, address):
            result = github.run(["git", "credential", "fill"], cwd=repository, input=f"url={address}\n\n",
                                capture_output=True, text=True)
            return result.returncode, result.stdout

        with ct.command_token("example-config", ct.READ) as github:
            code, answer = fill(github, github.url)
            self.assertEqual(code, 0)
            self.assertIn(f"username=x-access-token\npassword={TOKEN}\n", answer)
            for address in (f"https://github.com/{ORG}/other.git", "https://github.com/", "https://example.org/x",
                            f"https://github.com/{ORG}/example-config-2.git", f"http://github.com/{ORG}/example-config.git"):
                with self.subTest(address=address):
                    code, answer = fill(github, address)
                    self.assertNotEqual(code, 0)
                    self.assertNotIn(TOKEN, answer)
            github.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.net", "commit", "-q", "--allow-empty", "-m", "x"],
                       cwd=repository, check=True)
            github.run(["git", "checkout", "-q", "-b", "y"], cwd=repository, check=True)
        self.assertFalse((self.folder / "hook-ran").exists())

    def test_nothing_is_written_beside_the_key(self):
        before = sorted(path.name for path in self.folder.iterdir())
        with ct.command_token("example-config", ct.READ):
            pass
        self.assertEqual(sorted(path.name for path in self.folder.iterdir()), before)

    def test_the_check_reads_the_repository_and_gives_the_token_back(self):
        self.program("gh", "#!/bin/sh\n" + f"""echo '{json.dumps({"full_name": f"{ORG}/example-config"})}'\n""")
        output = io.StringIO()
        with mock.patch("sys.stdout", output):
            self.assertEqual(ct.main(["check", "example-config"]), 0)
        self.assertIn(f"a token for {ORG}/example-config alone was made", output.getvalue())
        self.assertNotIn(TOKEN, output.getvalue())
        self.assert_revoked()
        self.program("gh", "#!/bin/sh\necho 'HTTP 404' >&2; exit 1\n")
        errors = io.StringIO()
        with mock.patch("sys.stderr", errors):
            self.assertEqual(ct.main(["check", "example-config"]), 1)
        self.assertIn("gh could not read", errors.getvalue())
        self.assert_revoked(2)


if __name__ == "__main__":
    unittest.main()
