"""scripts/command_token.py: one token for one command, for one repository, always revoked (#307).

Runs against the local stand-in for GitHub's API from test_agent_host_github, with a key
made in the test. No GitHub, no real key, and nothing in the checkout's key folder.
"""

import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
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



def still_runs(number: int) -> str:
    """What the process with this number is, or "" when it has ended.

    One read of /proc tells it. Asked in two steps, a process that is cleaned up between them seems to run (#395).
    A zombie has ended: only its parent, or init, hasn't cleaned it up yet.
    """
    folder = Path(f"/proc/{number}")
    try:
        # The name stands in brackets and can hold spaces: number (name) state parent group session ...
        state, parent, group, session = (folder / "stat").read_text().rpartition(")")[2].split()[:4]
        command = (folder / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
    except (FileNotFoundError, ProcessLookupError):
        return ""
    return "" if state in "ZX" else f"process {number}, state {state}, parent {parent}, group {group}, session {session}: {command}"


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
    # In short pieces: Python acts on a signal that comes just before a sleep only once that sleep ends.
    for _ in range(300):
        time.sleep(0.1)
"""
# A program that a setting could start: it writes down whether it was given the token.
SPY = """#!/bin/sh
if env | grep -q "ghs_"; then echo "$0 has the token" >> {log}; else echo "$0 without" >> {log}; fi
exit 0
"""


class GitServer:
    """The Git address of a repository: asks for a login, writes down which one it gets, and gives nothing."""

    def __init__(self):
        self.seen = seen = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                seen.append((self.path.split("?")[0], self.headers.get("Authorization")))
                self.send_response(403 if self.headers.get("Authorization") else 401)
                self.send_header("WWW-Authenticate", 'Basic realm="x"')
                self.send_header("Content-Length", "0")
                self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


@unittest.skipIf(rsa is None, "needs cryptography (the toolbox has it)")
class CommandTokenTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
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

    def checkout(self, name="checkout"):
        checkout = self.folder / name
        subprocess.run(["git", "init", "-q", "-b", "main", str(checkout)], check=True)
        self.commit(checkout, "start")
        return checkout

    def commit(self, checkout, text):
        subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.net", "-c", "commit.gpgSign=false",
                        "commit", "-q", "--allow-empty", "-m", text], cwd=checkout, check=True)
        return self.head(checkout)

    def head(self, checkout, ref="HEAD"):
        return subprocess.run(["git", "rev-parse", ref], cwd=checkout, check=True, capture_output=True,
                              text=True).stdout.strip()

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

    def test_a_signal_that_reaches_the_command_revokes_too(self):
        """From inside the container. A closed terminal outside it sends none: then the command runs to its end."""
        script = COMMAND.format(scripts=str(ROOT / "scripts"), url=self.github.url, settings=self.settings,
                                folder=str(self.folder))
        for count, number in enumerate((signal.SIGTERM, signal.SIGHUP, signal.SIGINT), 1):
            with self.subTest(signal=number):
                process = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE,
                                           stderr=subprocess.DEVNULL, text=True)
                self.addCleanup(process.stdout.close)
                self.assertEqual(process.stdout.readline(), "ready\n")
                process.send_signal(number)
                self.assertNotEqual(process.wait(timeout=120), 0)
                self.assert_revoked(count)

    def test_a_hanging_command_is_ended_with_all_that_it_started(self):
        self.program("gh", f"#!/bin/sh\nsleep 60 &\necho $! > {self.folder}/child\nwait\n")
        number = self.folder / "child"
        for count, limit in enumerate((1, 10, 40), 1):  # on a busy machine the program needs longer to start at all (#511)
            with mock.patch.object(ct, "TIME_LIMIT", limit), self.assertRaisesRegex(ct.CoordinatorError, f"took more than {limit} seconds"):
                with ct.command_token("example-config", ct.READ) as github:
                    github.gh(["api", "x"])
            self.assert_revoked(count)
            if number.exists() and number.read_text().endswith("\n"):
                break
        child = int(number.read_text())
        end = time.monotonic() + 30
        while (seen := still_runs(child)) and time.monotonic() < end:
            time.sleep(0.1)
        # Another program under the same number by now would show itself here by its command.
        self.assertEqual(seen, "", "what the command started is still running")

    def test_a_process_that_has_ended_never_seems_to_run(self):
        with subprocess.Popen(["sleep", "60"], start_new_session=True) as process:
            try:
                # Just after its start /proc can still show the program that started it (#511).
                end = time.monotonic() + 60
                while not (seen := still_runs(process.pid)).endswith("sleep 60") and time.monotonic() < end:
                    time.sleep(0.01)
                self.assertRegex(seen, rf"^process {process.pid}, state \w, parent {os.getpid()}, group {process.pid}, session \d+: sleep 60$")
            finally:
                process.kill()
            os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT)  # ended, and not cleaned up yet
            self.assertEqual(still_runs(process.pid), "")
            real = Path.read_text

            def cleaned_up_first(path, *args, **options):
                process.wait()
                return real(path, *args, **options)
            with mock.patch.object(Path, "read_text", cleaned_up_first):
                self.assertEqual(still_runs(process.pid), "")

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

    def test_gh_gets_the_token_and_nothing_else_of_the_callers(self):
        out = self.folder / "seen"
        self.program("gh", f'#!/bin/sh\nenv > {out}\nls -A "$HOME" > {out}.home\n'
                           f'tr "\\0" " " < /proc/$$/cmdline > {out}.line\n'
                           'echo "says $GH_TOKEN"; echo "fails $GH_TOKEN" >&2\n'
                           f'echo "sends {base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()}"; exit 3\n')
        theirs = {"GITHUB_TOKEN": "theirs", "GH_HOST": "theirs", "GH_CONFIG_DIR": "/theirs", "HOME": "/theirs",
                  "XDG_CONFIG_HOME": "/theirs", "GIT_TRACE_CURL": "theirs", "GIT_DIR": "/theirs", "SSL_CERT_FILE": "/theirs",
                  "SOMETHING_ELSE": "theirs"}
        with mock.patch.dict(os.environ, theirs), ct.command_token("example-config", ct.READ) as github:
            result = github.gh(["api", "x"])
            self.assertNotIn(TOKEN, repr(github))
        seen = dict(line.split("=", 1) for line in out.read_text().splitlines() if "=" in line)
        self.assertEqual(seen["GH_TOKEN"], TOKEN)
        self.assertEqual([name for name, value in seen.items() if "theirs" in value], [])
        self.assertEqual(Path(f"{out}.home").read_text(), "")
        self.assertFalse(Path(seen["HOME"]).exists(), "the home folder outlived the command")
        if Path("/proc/self/cmdline").exists():
            self.assertNotIn(TOKEN, Path(f"{out}.line").read_text())
        self.assertNotIn("GH_TOKEN", os.environ)
        # Whatever gh says comes back without it, also in the form in which Git sends it.
        self.assertEqual((result.returncode, result.stdout, result.stderr), (3, "says [token]\nsends [token]\n", "fails [token]\n"))

    def test_git_sends_this_token_and_no_other_login_whatever_the_settings_say(self):
        """Settings in the checkout, the caller's home folder and the environment: invented logins, and programs."""
        server = GitServer()
        self.addCleanup(server.stop)
        home, log, checkout = self.folder / "home", self.folder / "log", self.checkout()
        home.mkdir()
        spies = {name: self.folder / f"spy-{name}" for name in ("fsmonitor", "gpg", "helper", "askpass", "ssh", "pager")}
        hooks = checkout / ".git/hooks"
        hooks.mkdir(exist_ok=True)
        for path in (*spies.values(), *(hooks / name for name in ("pre-push", "reference-transaction", "pre-auto-gc"))):
            path.write_text(SPY.format(log=log))
            path.chmod(0o755)
        wrong = base64.b64encode(b"somebody:else").decode()
        settings = f"""
[http]
	extraHeader = Authorization: Basic {wrong}
	sslVerify = false
	cookieFile = {self.folder}/cookies
	proxy = http://127.0.0.1:9
[http "{server.url}/"]
	extraHeader = Authorization: Basic {wrong}
[credential]
	helper = {spies["helper"]}
[credential "{server.url}"]
	helper = {spies["helper"]}
	username = somebody
[core]
	fsmonitor = {spies["fsmonitor"]}
	askPass = {spies["askpass"]}
	sshCommand = {spies["ssh"]}
	pager = {spies["pager"]}
[commit]
	gpgSign = true
[push]
	gpgSign = if-asked
[gpg]
	program = {spies["gpg"]}
"""
        with (checkout / ".git/config").open("a") as config:
            config.write(settings)
        (home / ".gitconfig").write_text(settings)
        (home / ".netrc").write_text("machine 127.0.0.1 login somebody password else\n")
        (home / ".netrc").chmod(0o600)
        environ = {"HOME": str(home), "GIT_ASKPASS": str(spies["askpass"]), "SSH_ASKPASS": str(spies["askpass"]),
                   "GIT_SSH_COMMAND": str(spies["ssh"]), "GIT_CONFIG_PARAMETERS": f"'http.extraheader=Authorization: Basic {wrong}'",
                   "GIT_TRACE_CURL": f"{log}.curl", "GIT_TRACE_REDACT": "0", "GIT_TRACE": f"{log}.trace"}
        right = "Basic " + base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
        path = f"/{ORG}/example-config.git/info/refs"
        with mock.patch.dict(os.environ, environ), mock.patch.object(ct, "REMOTE", server.url), \
                ct.command_token("example-config", ct.READ) as github:
            for step in (lambda: github.fetch_main(checkout), lambda: github.push_new(checkout, "pins/x")):
                server.seen.clear()
                with self.assertRaises(ct.CoordinatorError) as refused:
                    step()
                self.assertNotIn(TOKEN, str(refused.exception))
                self.assertEqual(server.seen, [(path, None), (path, right)])
            # What Git goes by while it has the token: this command's own repository and settings, and no other file.
            listed = github._remote_git("config", "--list", "--show-origin", "--null").split("\0")
            self.assertEqual({origin for origin in listed[::2] if origin}, {"file:config", "command line:"})
        ran = log.read_text().splitlines() if log.exists() else []
        self.assertEqual([line for line in ran if "has the token" in line], [])
        for name in (".curl", ".trace"):
            trace = Path(f"{log}{name}")
            self.assertFalse(trace.exists() and TOKEN in trace.read_text())

    def test_the_spies_would_notice(self):
        """The same settings, with the token given to Git in the checkout itself: what this design keeps from happening."""
        checkout, log = self.checkout(), self.folder / "log"
        spy = self.folder / "spy"
        spy.write_text(SPY.format(log=log))
        spy.chmod(0o755)
        with (checkout / ".git/config").open("a") as config:
            config.write(f"[core]\n\tfsmonitor = {spy}\n")
        subprocess.run(["git", "status"], cwd=checkout, env={**os.environ, "GH_TOKEN": TOKEN}, capture_output=True)
        self.assertIn("has the token", log.read_text())

    def test_fetch_and_push_do_their_work_through_a_repository_of_their_own(self):
        (self.folder / "github" / ORG).mkdir(parents=True)
        origin = self.folder / "github" / ORG / "example-config.git"
        checkout = self.checkout()
        subprocess.run(["git", "clone", "-q", "--bare", str(checkout), str(origin)], check=True)
        other = self.folder / "other"
        subprocess.run(["git", "clone", "-q", str(origin), str(other)], check=True)
        newer, before = self.commit(other, "on GitHub"), self.head(checkout)
        subprocess.run(["git", "fetch", "-q", str(other), "main:main"], cwd=origin, check=True)
        with mock.patch.object(ct, "REMOTE", f"file://{self.folder}/github"), \
                ct.command_token("example-config", ct.WRITE) as github:
            self.assertEqual(github.fetch_main(checkout), newer)
            self.assertEqual((self.head(checkout, "refs/remotes/origin/main"), self.head(checkout)), (newer, before))
            mine = self.commit(checkout, "mine")
            github.push_new(checkout, "pins/x")
            self.assertEqual(self.head(origin, "refs/heads/pins/x"), mine)
            self.commit(checkout, "more")
            with self.assertRaisesRegex(ct.CoordinatorError, "git push"):
                github.push_new(checkout, "pins/x")
            self.assertEqual(self.head(origin, "refs/heads/pins/x"), mine, "an existing branch was changed")
            for branch in ("main", "x", "refs/heads/main", "a/b:refs/heads/main", "../main", "a/b/c", "A/b", ""):
                with self.subTest(branch=branch), self.assertRaisesRegex(ct.CoordinatorError, "no new branch"):
                    github.push_new(checkout, branch)
        self.assertEqual(self.head(origin, "refs/heads/main"), newer)
        self.assertNotIn("command-token", (checkout / ".git/config").read_text())

    def test_git_gets_the_token_for_no_other_address(self):
        with ct.command_token("example-config", ct.READ) as github:
            url = github.url
        env = ct.environment(self.folder, url, TOKEN)

        def fill(address):
            out = io.StringIO()
            protocol, rest = address.split("://")
            host, _, path = rest.partition("/")
            with mock.patch("sys.stderr", io.StringIO()):
                ct.credential(["get"], io.StringIO(f"protocol={protocol}\nhost={host}\npath={path}\n\n"), out, env)
            return out.getvalue()

        self.assertEqual(url, f"https://github.com/{ORG}/example-config.git")
        self.assertEqual(fill(url), f"username=x-access-token\npassword={TOKEN}\n")
        for address in (f"https://github.com/{ORG}/other.git", "https://github.com/", f"https://example.org/{ORG}/example-config.git",
                        f"https://github.com/{ORG}/example-config-2.git", f"http://github.com/{ORG}/example-config.git"):
            with self.subTest(address=address):
                self.assertEqual(fill(address), "quit=1\n")
        settings = {env[f"GIT_CONFIG_KEY_{n}"]: env[f"GIT_CONFIG_VALUE_{n}"] for n in range(int(env["GIT_CONFIG_COUNT"]))}
        self.assertEqual((settings["protocol.allow"], settings["protocol.https.allow"], settings["http.followRedirects"]),
                         ("never", "always", "false"))
        # Neither the machine's settings nor anybody's own, and no maintenance that would detach itself.
        self.assertEqual((env["GIT_CONFIG_NOSYSTEM"], env["GIT_CONFIG_GLOBAL"], settings["gc.auto"], settings["maintenance.auto"]),
                         ("1", os.devnull, "0", "false"))

    def test_the_local_step_has_no_token_and_reaches_no_other_machine(self):
        """It works in the checkout, whose hooks and settings may start programs."""
        server = GitServer()
        self.addCleanup(server.stop)
        (self.folder / "github" / ORG).mkdir(parents=True)
        origin = self.folder / "github" / ORG / "example-config.git"
        checkout, log = self.checkout(), self.folder / "log"
        subprocess.run(["git", "clone", "-q", "--bare", str(checkout), str(origin)], check=True)
        hook = checkout / ".git/hooks/reference-transaction"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(SPY.format(log=log))
        hook.chmod(0o755)
        calls, real = [], ct.run_limited

        def recorded(argv, env, *rest):
            calls.append((argv, env))
            return real(argv, env, *rest)

        with mock.patch.dict(os.environ, {"GH_TOKEN": TOKEN, "GITHUB_TOKEN": TOKEN}), mock.patch.object(ct, "run_limited", recorded), \
                mock.patch.object(ct, "REMOTE", f"file://{self.folder}/github"), \
                ct.command_token("example-config", ct.READ) as github:
            github.fetch_main(checkout)
        self.assertTrue(log.read_text(), "the checkout's hook didn't run, so it shows nothing")
        self.assertNotIn("has the token", log.read_text())
        # Only the one fetch from GitHub has it.
        having = [argv for argv, env in calls if TOKEN in " ".join(env.values())]
        self.assertEqual([argv[1] for argv in having], ["fetch"])
        self.assertIn(f"file://{self.folder}/github/{ORG}/example-config.git", having[0])
        local = [argv for argv, env in calls if env.get("GIT_CONFIG_GLOBAL") != os.devnull]
        self.assertEqual(len(local), 3)
        for argv in local:
            self.assertIn("maintenance.auto=false", argv)
        with self.assertRaises(ct.CoordinatorError):
            ct.local_git(self.folder, "fetch", f"{server.url}/x.git", cwd=checkout)
        self.assertEqual(server.seen, [])

    @unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() == 0, "only root, as in the toolbox, can give a folder away")
    def test_a_checkout_of_another_user_works(self):
        """In the toolbox the process is root, and the checkout can belong to somebody else."""
        (self.folder / "github" / ORG).mkdir(parents=True)
        origin = self.folder / "github" / ORG / "example-config.git"
        checkout = self.checkout()
        subprocess.run(["git", "clone", "-q", "--bare", str(checkout), str(origin)], check=True)
        head = self.head(checkout)
        for folder, _, names in os.walk(checkout):
            for path in (folder, *(os.path.join(folder, name) for name in names)):
                os.lchown(path, 1234, 1234)
        with mock.patch.object(ct, "REMOTE", f"file://{self.folder}/github"), \
                ct.command_token("example-config", ct.WRITE) as github:
            self.assertEqual(github.fetch_main(checkout), head)
            github.push_new(checkout, "pins/x")
        self.assertEqual(self.head(origin, "refs/heads/pins/x"), head)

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
        self.program("gh", '#!/bin/sh\necho "HTTP 404 $GH_TOKEN" >&2; exit 1\n')
        errors = io.StringIO()
        with mock.patch("sys.stderr", errors):
            self.assertEqual(ct.main(["check", "example-config"]), 1)
        self.assertIn("HTTP 404 [token]", errors.getvalue())
        self.assertNotIn(TOKEN, errors.getvalue())
        self.assert_revoked(2)


if __name__ == "__main__":
    unittest.main()
