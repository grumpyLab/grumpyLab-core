# check-fast: slow (145 s)
"""The agent host's GitHub access: token service, credential helper and gh wrapper.

Runs against a local stand-in for GitHub's API with a key made in the test; no
GitHub, no real key.
"""

import base64
import datetime as dt
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import grp
import hashlib
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
import configuration  # noqa: E402  (the configuration the tests are given)
FILES, AGENT_FILES = (ROOT / f"orchestration/ansible/roles/{role}/files" for role in ("github_app", "agent_host"))
# No compiled copies next to the role's files: other tests read every file there.
sys.dont_write_bytecode = True

try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
except ImportError:  # pragma: no cover - the toolbox and the hosts have it
    rsa = None


def load(name: str):
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), str((AGENT_FILES if name == "gh-grumpylab" else FILES) / name))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


TOKEN = "ghs_" + "x" * 36
ORG = "example-org"
PERMISSIONS = {"contents": "write", "metadata": "read", "pull_requests": "write"}


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class FakeGitHub:
    """POST .../access_tokens checks the JWT like GitHub; DELETE /installation/token revokes."""

    def __init__(self, public_key, app_id="12345", installation="678", app="example-agent-x"):
        self.public_key, self.app_id, self.installation, self.app = public_key, app_id, installation, app
        self.requests, self.revoked, self.status, self.grant = [], [], 201, None
        self.installed, self.more, self.where = ["lab-config"], {}, ["/app"]
        self.change = {}  # what an answer says differently from what was asked
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path.startswith("/installation/repositories"):
                    return self.reply(200, {"repositories": [{"name": name} for name in fake.installed]})
                if self.path not in ("/app", f"/app/installations/{fake.installation}"):
                    return self.reply(404, {"message": "Not Found"})
                problem = fake.check_jwt(self.headers.get("Authorization", ""))
                if problem:
                    return self.reply(401, {"message": problem})
                return self.reply(200, {"id": int(fake.app_id), "slug": fake.app, "repository_selection": "selected",
                                        "permissions": {**PERMISSIONS, **(fake.more if self.path in fake.where else {})}})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
                if self.path != f"/app/installations/{fake.installation}/access_tokens":
                    return self.reply(404, {"message": "Not Found"})
                problem = fake.check_jwt(self.headers.get("Authorization", ""))
                if problem:
                    return self.reply(401, {"message": problem})
                if fake.status != 201:
                    return self.reply(fake.status, {"message": "Server Error"})
                expires = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
                named = body.get("repositories")
                return self.reply(201, {"token": TOKEN, "expires_at": expires,
                                        "permissions": fake.grant or body["permissions"],
                                        "repository_selection": "selected" if named else "all",
                                        **({"repositories": [{"name": name} for name in named]} if named else {}),
                                        **fake.change})

            def do_DELETE(self):
                fake.revoked.append((self.path, self.headers.get("Authorization")))
                self.send_response(204)
                self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def check_jwt(self, authorization: str) -> str:
        if not authorization.startswith("Bearer "):
            return "no bearer JWT"
        header, payload, signature = authorization.removeprefix("Bearer ").split(".")
        try:
            self.public_key.verify(unb64(signature), f"{header}.{payload}".encode(), padding.PKCS1v15(),
                                   hashes.SHA256())
        except Exception:
            return "bad signature"
        claims, now = json.loads(unb64(payload)), int(dt.datetime.now().timestamp())
        if json.loads(unb64(header)).get("alg") != "RS256" or claims.get("iss") != self.app_id:
            return "wrong issuer or algorithm"
        if not claims["iat"] <= now < claims["exp"] or claims["exp"] - claims["iat"] > 600:
            return "expired or longer than ten minutes"
        return ""

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


@unittest.skipIf(rsa is None, "needs python3-cryptography")
class TokenServiceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        self.service = load("grumpylab-github-token")
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.key = self.tmp / "key.pem"
        self.key.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
        self.github = FakeGitHub(key.public_key())
        self.addCleanup(self.github.stop)
        self.config_path = self.tmp / "config.json"
        self.config = {"app": "example-agent-x", "app_id": "12345", "installation_id": "678", "api_url": self.github.url, "org": ORG,
                       "permissions": PERMISSIONS, "key": str(self.key),
                       "token_dir": str(self.tmp / "run/github"), "group": grp.getgrgid(os.getgid()).gr_name}
        self.config_path.write_text(json.dumps(self.config))
        # Not root here: owners are left as they are, modes are still set.
        patcher = mock.patch.object(self.service.os, "chown")
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_service(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            code = self.service.main(list(argv), self.config_path)
        return code, out.getvalue(), err.getvalue()

    def token_dir(self):
        return Path(self.config["token_dir"])

    def test_a_token_is_made_and_narrowed(self):
        code, out, err = self.run_service()
        self.assertEqual(code, 0, err)
        self.assertEqual((self.token_dir() / "token").read_text(), TOKEN)
        self.assertEqual((self.token_dir() / "token").stat().st_mode & 0o777, 0o440)
        self.assertEqual(self.token_dir().stat().st_mode & 0o777, 0o750)
        status = json.loads((self.token_dir() / "status.json").read_text())
        self.assertEqual(status["last_error"], "")
        self.assertEqual(status["last_success"], status["last_attempt"])
        path, headers, body = self.github.requests[-1]
        # No `repositories`: the token reaches every repository the App is installed on.
        self.assertEqual(body, {"permissions": PERMISSIONS})
        self.assertEqual(headers["x-github-api-version"], "2022-11-28")
        self.assertNotIn(TOKEN, out + err)

    def test_a_token_for_named_repositories_reaches_no_other(self):
        self.config_path.write_text(json.dumps({**self.config, "repositories": ["lab-config"]}))
        self.assertEqual((self.run_service()[0], self.github.requests[-1][2]["repositories"]), (0, ["lab-config"]))
        self.github.change = {"repositories": [{"name": "lab-config"}, {"name": "lab-core"}]}
        self.assertIn("other repositories than asked for", self.run_service("--test", str(self.key))[2])

    def test_the_key_of_an_app_that_can_do_more_is_refused(self):
        self.config_path.write_text(json.dumps({**self.config, "repositories": ["lab-config"]}))
        self.assertEqual(self.run_service("--test", str(self.key))[0], 0)
        self.assertEqual(len(self.github.revoked), 1)  # the token that looked where the App is installed
        self.github.installed.append("lab-core")
        for self.github.where, self.github.more in ((["/app"], {"workflows": "write"}), (["/app/installations/678"], {"metadata": "admin"})):
            [(name, level)] = self.github.more.items()
            said = ", ".join(sorted([f"{name}: {level}", "the repository lab-core"]))
            self.assertIn(f"can do more than this host's settings say: {said}. Take", self.run_service("--test", str(self.key))[2])

    def test_the_jwt_allows_for_a_clock_that_is_off(self):
        header, payload, _ = self.service.jwt("12345", self.key, now=1_000_000).split(".")
        claims = json.loads(unb64(payload))
        self.assertEqual((claims["iat"], claims["exp"], claims["iss"]), (1_000_000 - 60, 1_000_000 + 540, "12345"))
        self.assertLessEqual(claims["exp"] - claims["iat"], 600)

    def test_a_failure_keeps_the_old_token_and_says_why(self):
        self.assertEqual(self.run_service()[0], 0)
        before = json.loads((self.token_dir() / "status.json").read_text())
        self.github.status = 500
        code, out, err = self.run_service()
        self.assertEqual(code, 1)
        self.assertIn("500", err)
        self.assertEqual((self.token_dir() / "token").read_text(), TOKEN)
        status = json.loads((self.token_dir() / "status.json").read_text())
        self.assertIn("500", status["last_error"])
        self.assertEqual(status["expires_at"], before["expires_at"])

    def test_an_unreachable_api_or_a_missing_key_fails_cleanly(self):
        self.github.stop()
        code, _, err = self.run_service()
        self.assertEqual(code, 1)
        self.assertIn("cannot reach", err)
        self.key.unlink()
        code, _, err = self.run_service()
        self.assertIn("no key installed", err)

    def test_wider_permissions_than_asked_are_refused(self):
        self.github.grant = {**PERMISSIONS, "workflows": "write"}
        code, _, err = self.run_service()
        self.assertEqual(code, 1)
        self.assertIn("workflows", err)
        self.assertFalse((self.token_dir() / "token").exists())

    def test_a_key_is_tested_without_writing_anything(self):
        code, out, _ = self.run_service("--test", str(self.key))
        self.assertEqual(code, 0)
        self.assertIn("the key works (SHA256:", out)
        self.assertFalse(self.token_dir().exists())
        other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        wrong = self.tmp / "wrong.pem"
        wrong.write_bytes(other.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                              serialization.NoEncryption()))
        code, _, err = self.run_service("--test", str(wrong))
        self.assertEqual(code, 1)
        self.assertIn("not a key of example-agent-x (App id 12345)", err)
        self.assertIn("401", err)
        self.assertEqual(len(self.github.requests), 1)  # no token was asked for with it

    def test_another_hosts_app_is_refused_even_with_its_own_key(self):
        """The ids of another host's App in this host's settings: key and id match, the name does not."""
        self.github.app = "example-agent-y"
        code, _, err = self.run_service("--test", str(self.key))
        self.assertEqual(code, 1)
        self.assertIn("'example-agent-y' on GitHub, but this host's App is example-agent-x", err)
        self.assertEqual(self.github.requests, [])

    def test_an_outage_is_not_taken_for_a_wrong_key(self):
        self.github.stop()
        code, _, err = self.run_service("--test", str(self.key))
        self.assertEqual(code, 1)
        self.assertIn("cannot reach", err)
        self.assertNotIn("not a key of", err)

    def test_the_fingerprint_is_githubs_and_never_the_key(self):
        code, out, _ = self.run_service("--fingerprint", str(self.key))
        self.assertEqual(code, 0)
        self.assertRegex(out.strip(), r"^SHA256:[A-Za-z0-9+/]{43}=$")
        self.assertNotIn("PRIVATE KEY", out)

    def test_revoke_deletes_the_token_and_tells_github(self):
        self.run_service()
        code, _, _ = self.run_service("--revoke")
        self.assertEqual(code, 0)
        self.assertEqual(self.github.revoked, [("/installation/token", f"token {TOKEN}")])
        self.assertFalse((self.token_dir() / "token").exists())

    def test_missing_settings_are_named(self):
        self.config_path.write_text(json.dumps({**self.config, "app_id": ""}))
        code, _, err = self.run_service()
        self.assertEqual(code, 1)
        self.assertIn("not set: app_id", err)


class CredentialHelperTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        self.helper = load("git-credential-grumpylab")
        folder = self.tmp / "github"
        folder.mkdir()
        (folder / "token").write_text(TOKEN)
        self.expires = dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=50)
        self.status(self.expires)
        self.config_path = self.tmp / "config.json"
        self.config_path.write_text(json.dumps({"org": ORG, "token_dir": str(folder)}))

    def status(self, expires, error=""):
        (self.tmp / "github/status.json").write_text(json.dumps(
            {"expires_at": expires.strftime("%Y-%m-%dT%H:%M:%SZ"), "last_error": error}))

    def ask(self, operation="get", **fields):
        request = "".join(f"{key}={value}\n" for key, value in fields.items()) + "\n"
        out, err = io.StringIO(), io.StringIO()
        code = self.helper.main([operation], io.StringIO(request), out, err, self.config_path)
        return code, out.getvalue(), err.getvalue()

    def test_the_organization_gets_the_token(self):
        for path in (f"{ORG}/lab-core.git", f"{ORG.upper()}/lab-core", f"/{ORG}/x"):
            with self.subTest(path=path):
                code, out, err = self.ask(protocol="https", host="github.com", path=path)
                self.assertEqual(out, f"username=x-access-token\npassword={TOKEN}\n", err)

    def test_anything_else_stops_git_with_a_reason(self):
        cases = [({"protocol": "https", "host": "github.com", "path": f"{ORG}x/repo"}, "organization"),
                 ({"protocol": "https", "host": "github.com", "path": "other/repo"}, "organization"),
                 ({"protocol": "https", "host": "github.com"}, "useHttpPath"),
                 ({"protocol": "https", "host": "gitlab.example.com", "path": f"{ORG}/x"}, "only https://github.com"),
                 ({"protocol": "http", "host": "github.com", "path": f"{ORG}/x"}, "only https://github.com")]
        for fields, reason in cases:
            with self.subTest(fields=fields):
                code, out, err = self.ask(**fields)
                self.assertEqual((code, out), (0, "quit=1\n"))
                self.assertIn(reason, err)
                self.assertNotIn(TOKEN, err)

    def test_an_expired_or_missing_token_stops_git(self):
        self.status(dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=1), error="GitHub answered 500")
        code, out, err = self.ask(protocol="https", host="github.com", path=f"{ORG}/x")
        self.assertEqual(out, "quit=1\n")
        self.assertIn("expired", err)
        self.assertIn("GitHub answered 500", err)
        (self.tmp / "github/token").unlink()
        code, out, err = self.ask(protocol="https", host="github.com", path=f"{ORG}/x")
        self.assertEqual(out, "quit=1\n")
        self.assertIn("no GitHub token on this host yet", err)

    def test_store_and_erase_do_nothing(self):
        for operation in ("store", "erase"):
            self.assertEqual(self.ask(operation, protocol="https", host="github.com", password="p"), (0, "", ""))


class GhWrapperTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        self.wrapper = load("gh-grumpylab")
        folder = self.tmp / "github"
        folder.mkdir()
        (folder / "token").write_text(TOKEN)
        expires = dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=50)
        (folder / "status.json").write_text(json.dumps({"expires_at": expires.strftime("%Y-%m-%dT%H:%M:%SZ")}))
        self.config_path = self.tmp / "config.json"
        self.config_path.write_text(json.dumps({"app": "example-agent-x", "org": ORG, "token_dir": str(folder)}))

    def run_gh(self, *argv, environ=None):
        calls, err, self.out = [], io.StringIO(), io.StringIO()
        with mock.patch("sys.stderr", err), mock.patch("sys.stdout", self.out):
            code = self.wrapper.main(list(argv), environ or {"PATH": "/usr/bin", "GITHUB_TOKEN": "other"},
                                     lambda path, args, env: calls.append((path, args, env)),
                                     self.config_path, FILES / "git-credential-grumpylab", "/opt/gh")
        return code, calls, err.getvalue()

    def test_gh_gets_the_token_for_this_call_only(self):
        code, calls, _ = self.run_gh("pr", "list", "-R", f"{ORG}/lab-core")
        self.assertEqual(calls[0][:2], ("/opt/gh", ["/opt/gh", "pr", "list", "-R", f"{ORG}/lab-core"]))
        env = calls[0][2]
        self.assertEqual(env["GH_TOKEN"], TOKEN)
        self.assertNotIn("GITHUB_TOKEN", env)
        self.assertEqual(env["GH_PROMPT_DISABLED"], "1")

    def test_auth_commands_that_print_or_store_a_token_are_refused(self):
        for argv in (["auth", "token"], ["auth", "status", "--show-token"], ["auth", "status", "-t"],
                     ["auth", "status", "--show-token=true"], ["auth", "status", "-at"], ["auth", "status", "-ht"],
                     ["auth", "login", "--with-token"], ["auth", "refresh"], ["auth", "setup-git"],
                     ["--hostname", "github.com", "auth", "token"]):
            with self.subTest(argv=argv):
                code, calls, err = self.run_gh(*argv)
                self.assertEqual((code, calls), (2, []))
                self.assertIn("is refused on this host", err)

    # Made up, in the form ghs_APPID_JWT that GitHub gives out since 2026, with underscores inside.
    LONG_TOKEN = "ghs_1234567_eyJNQURFIjoiVVAifQ.Zmlyc3RfcGFydA_second-part_third-part.c2ln_fourthpart_lastpart99"

    def assert_no_part_of_the_token(self, text):
        pieces = {self.LONG_TOKEN[i:i + 8] for i in range(len(self.LONG_TOKEN) - 7)}
        self.assertEqual([piece for piece in sorted(pieces) if piece in text], [])

    def test_auth_status_is_answered_without_gh_and_without_the_token(self):
        (self.tmp / "github/token").write_text(self.LONG_TOKEN)
        for argv in (["auth", "status"], ["auth", "status", "-a"], ["auth", "status", "--active"],
                     ["auth", "status", "--hostname", "github.com"], ["--hostname", "github.com", "auth", "status"],
                     ["auth", "--hostname", "status", "token"], ["auth", "status", "--help"]):
            with self.subTest(argv=argv):
                code, calls, err = self.run_gh(*argv)
                self.assertEqual((code, calls, err), (0, [], ""))
                self.assertIn("App: example-agent-x", self.out.getvalue())
                self.assertRegex(self.out.getvalue(), r"valid until \d{4}-")
                self.assert_no_part_of_the_token(self.out.getvalue())

    def test_auth_status_in_other_formats_is_refused_without_the_token(self):
        (self.tmp / "github/token").write_text(self.LONG_TOKEN)
        for argv in (["--json", "hosts"], ["--json=hosts"], ["--jq", ".hosts"], ["--template", "{{.}}"],
                     ["--show-token"], ["-t"], ["--json", "hosts", "--show-token"]):
            with self.subTest(argv=argv):
                code, calls, err = self.run_gh("auth", "status", *argv)
                self.assertEqual((code, calls), (2, []))
                self.assert_no_part_of_the_token(self.out.getvalue() + err)

    def test_auth_status_without_a_usable_token_fails_with_the_reason(self):
        (self.tmp / "github/token").unlink()
        code, calls, err = self.run_gh("auth", "status")
        self.assertEqual((code, calls, self.out.getvalue()), (1, [], ""))
        self.assertIn("no GitHub token", err)

    def test_an_alias_cannot_be_made_for_a_refused_command(self):
        for argv in (["alias", "set", "x", "auth token"], ["alias", "set", "x", "!echo $GH_TOKEN"], ["alias", "import", "f"]):
            with self.subTest(argv=argv):
                code, calls, err = self.run_gh(*argv)
                self.assertEqual((code, calls), (2, []))
                self.assertIn("refused on this host", err)
        self.assertEqual(len(self.run_gh("alias", "list")[1]), 1)

    def test_git_started_by_gh_keeps_its_traces_redacted(self):
        _, calls, _ = self.run_gh("pr", "checkout", "1", environ={"PATH": "/usr/bin", "GIT_TRACE_REDACT": "0"})
        self.assertNotIn("GIT_TRACE_REDACT", calls[0][2])

    def test_no_token_stops_gh_with_the_reason(self):
        (self.tmp / "github/token").unlink()
        code, calls, err = self.run_gh("issue", "list")
        self.assertEqual((code, calls), (1, []))
        self.assertIn("no GitHub token", err)
        code, calls, _ = self.run_gh("--version")
        self.assertEqual(len(calls), 1)
        self.assertNotIn("GH_TOKEN", calls[0][2])


class GitTests(unittest.TestCase):
    """Real Git with the role's /etc/gitconfig: the helper answers, nothing else does, nothing prompts."""

    def setUp(self):
        import jinja2
        import shutil
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        folder = self.tmp / "github"
        folder.mkdir()
        (folder / "token").write_text(TOKEN)
        expires = dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=50)
        (folder / "status.json").write_text(json.dumps({"expires_at": expires.strftime("%Y-%m-%dT%H:%M:%SZ")}))
        config = self.tmp / "config.json"
        config.write_text(json.dumps({"org": ORG, "token_dir": str(folder)}))
        libexec = self.tmp / "libexec"
        libexec.mkdir()
        helper = libexec / "git-credential-grumpylab"
        helper.write_text(f"#!/bin/sh\nexec {sys.executable} {FILES / 'git-credential-grumpylab'} --config {config} \"$@\"\n")
        helper.chmod(0o755)
        template = (ROOT / "orchestration/ansible/roles/agent_host/templates/gitconfig.j2").read_text()
        self.system = self.tmp / "gitconfig"
        self.system.write_text(jinja2.Template(template).render(
            ansible_managed="test", agent_host_libexec_dir=str(libexec),
            agent_host_git_identity={"name": "Agent X", "email": "agent-x@lab.example.com"}))
        # A helper set at the user's level comes before; the empty entry must drop it.
        self.home = self.tmp / "home"
        self.home.mkdir()
        (self.home / ".gitconfig").write_text("[credential]\n\thelper = store\n")
        self.git = shutil.which("git")

    def git_run(self, *args, stdin=""):
        import subprocess
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(self.home),
               "GIT_CONFIG_SYSTEM": str(self.system), "GIT_CONFIG_NOSYSTEM": "0", "LC_ALL": "C"}
        return subprocess.run([self.git, *args], input=stdin, env=env, capture_output=True, text=True,
                              timeout=20, check=False)

    def test_identity_and_helper(self):
        self.assertEqual(self.git_run("config", "user.name").stdout.strip(), "Agent X")
        self.assertEqual(self.git_run("config", "user.useConfigOnly").stdout.strip(), "true")

    def test_a_checkout_copied_as_a_bundle_commits_with_the_hosts_identity(self):
        source, bundle, copy = (str(self.tmp / name) for name in ("source", "source.bundle", "copy"))
        for command in (("init", "-q", source), ("-C", source, "commit", "-q", "--allow-empty", "-m", "first"),
                        ("-C", source, "bundle", "create", "-q", bundle, "HEAD"), ("clone", "-q", bundle, copy),
                        ("-C", copy, "remote", "remove", "origin"), ("-C", copy, "commit", "-q", "--allow-empty", "-m", "second")):
            result = self.git_run(*command)
            self.assertEqual(result.returncode, 0, f"{command}: {result.stderr}")
        self.assertEqual(self.git_run("-C", copy, "remote").stdout, "")
        who = "Agent X <agent-x@lab.example.com>"
        self.assertEqual(self.git_run("-C", copy, "log", "-1", "--format=%an <%ae>|%cn <%ce>").stdout.strip(), f"{who}|{who}")

    def test_the_organization_gets_the_token_from_real_git(self):
        result = self.git_run("credential", "fill", stdin=f"url=https://github.com/{ORG}/lab-core.git\n\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"password={TOKEN}", result.stdout)
        self.assertIn("username=x-access-token", result.stdout)

    def test_another_organization_stops_without_a_prompt(self):
        for url in ("https://github.com/other/repo.git", f"https://github.com/{ORG}x/repo.git"):
            with self.subTest(url=url):
                result = self.git_run("credential", "fill", stdin=f"url={url}\n\n")
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn(TOKEN, result.stdout + result.stderr)
                self.assertIn("organization is served", result.stderr)


class RoleTests(unittest.TestCase):
    """How the role and the configuration put the pieces together."""

    ROLE = ROOT / "orchestration/ansible/roles/agent_host"

    def setUp(self):
        import yaml
        self.yaml = yaml

    def load(self, path):
        return self.yaml.safe_load(Path(path).read_text())

    def test_credentials_come_last_and_only_with_an_organization(self):
        tasks = self.load(self.ROLE / "tasks/main.yml")
        # The credentials are the last tasks: GitHub, then the secrets fetch (test_agent_host_secrets).
        self.assertEqual(tasks[-2]["ansible.builtin.import_tasks"], "credentials.yml")
        self.assertEqual(tasks[-2]["when"], "agent_host_github_org | length > 0")
        self.assertEqual(self.load(self.ROLE / "defaults/main.yml")["agent_host_github_org"], "")

    def test_the_tools_are_executable_and_installed_root_owned(self):
        for path in (FILES / "grumpylab-github-token", FILES / "git-credential-grumpylab", AGENT_FILES / "gh-grumpylab"):
            self.assertTrue(os.access(path, os.X_OK), path)
        text = (FILES.parent / "tasks/main.yml").read_text() + (self.ROLE / "tasks/credentials.yml").read_text()
        self.assertIn('{path: "{{ github_app_key_dir }}", mode: "0700"}', text)
        self.assertNotIn("key.pem\n", text)  # the role never installs a key

    def test_the_service_retries_every_minute_and_renews_every_twenty(self):
        service = (self.ROLE / "templates/grumpylab-github-token.service.j2").read_text()
        timer = (self.ROLE / "templates/grumpylab-github-token.timer.j2").read_text()
        for line in ("Restart=on-failure", "RestartSec=60", "StartLimitIntervalSec=0", "Type=oneshot",
                     "ConditionPathExists={{ agent_host_github_key_dir }}/key.pem"):
            self.assertIn(line, service)
        for line in ("OnBootSec=30s", "OnUnitActiveSec=20min"):
            self.assertIn(line, timer)

    def test_the_sandbox_guest_gets_no_github_access_by_default(self):
        settings = self.load(ROOT / "orchestration/ansible/playbooks/tasks/agent-host-settings.yml")
        stand_ins = [task for task in settings[1]["block"] if task["name"] == "Set the stand-ins"]
        self.assertEqual(stand_ins[0]["ansible.builtin.set_fact"]["agent_host_github_org"], "")

    def test_the_configuration_asks_for_no_workflows_or_administration(self):
        config = self.load(configuration.path("metadata/config/private/agent-hosts.yaml"))
        permissions = config["agent_host_github_permissions"]
        self.assertNotIn("workflows", permissions)
        self.assertNotIn("administration", permissions)
        self.assertEqual(permissions["metadata"], "read")
        self.assertNotIn("agent_host_github_repositories", config)
        hosts = set(config["agent_host_git_identities"])
        for identity in config["agent_host_git_identities"].values():
            # Neither the name nor the address shows a host name or an AI.
            text = f"{identity['name']} {identity['email']}".lower()
            self.assertFalse(any(host.lower() in text for host in hosts), identity)
            self.assertNotRegex(text, r"claude|anthropic|\bai\b|gpt|copilot")

    def test_every_host_has_an_app_of_its_own(self):
        config = self.load(configuration.path("metadata/config/private/agent-hosts.yaml"))
        apps = config["agent_host_github_apps"]
        self.assertEqual(set(apps), set(config["agent_host_git_identities"]))
        for key in ("name", "app_id", "installation_id"):
            values = [str(app[key]) for app in apps.values() if app[key]]
            self.assertEqual(len(values), len(set(values)), key)
        for host, app in apps.items():
            # The App's name is the host's Git identity, in GitHub's spelling; no host name and no AI in it.
            agent = config["agent_host_git_identities"][host]["name"].lower().replace(" ", "-")
            self.assertTrue(app["name"].endswith(f"-{agent}"), app)
            self.assertNotIn(host, app["name"])
            self.assertNotRegex(app["name"], r"claude|anthropic|\bai\b|gpt|copilot")
            self.assertEqual(bool(app["app_id"]), bool(app["installation_id"]), host)

    def test_the_role_refuses_a_shared_app(self):
        tasks = self.load(self.ROLE / "tasks/credentials.yml")
        checks = next(t for t in tasks if t["name"] == "Validate this host's GitHub App")["ansible.builtin.assert"]["that"]
        for values in ("_names", "_app_ids", "_installation_ids"):
            self.assertIn(f"{values} | unique | length == {values} | length", checks)

    def test_the_comparison_leaves_the_app_out_and_wants_it_different(self):
        by_name = {task["name"]: task for task in self.load(self.ROLE / "tasks/credentials-check.yml")}
        access = by_name["Collect this host's GitHub access"]["ansible.builtin.set_fact"]["agent_host_github_access"]
        self.assertIn("['app', 'app_id', 'installation_id']", access["settings"])
        self.assertIn("Assert that the host uses its own App", by_name)
        self.assertIn("Assert that no two agent hosts use the same App", by_name)

    def test_removal_deletes_the_key_before_it_revokes_the_token(self):
        playbook = self.load(ROOT / "orchestration/ansible/playbooks/install-github-app-key.yml")[0]
        remove = next(task for task in playbook["tasks"] if task["name"] == "Remove the key")
        names = [task["name"] for task in remove["block"]]
        stop = names.index("Stop the token service and its timer for the removal")
        self.assertLess(stop, names.index("Delete the key"))
        self.assertLess(names.index("Delete the key"), names.index("Revoke the current token and delete it"))
        self.assertLess(names.index("Revoke the current token and delete it"), names.index("Check that no token came back"))

    def test_the_comparison_is_skipped_only_for_a_limited_run(self):
        tasks = self.load(self.ROLE / "tasks/credentials-check.yml")
        by_name = {task["name"]: task for task in tasks}
        self.assertIn("ansible_limit", " ".join(by_name["Say that a run limited to one host is not compared"]["when"]))
        every = by_name["Assert that every agent host is in the play"]
        self.assertEqual(every["ansible.builtin.assert"]["that"], "ansible_play_hosts_all | length >= 2")
        self.assertIn("ansible_limit", " ".join(every["when"]))

    COMPARED = ("Read the GitHub files' owners, modes and checksums",
                "Read /etc/gitconfig, the token's status and the GitHub settings (none holds a secret)",
                "Start from no file facts", "Collect each file's owner, group, mode and checksum",
                "Collect this host's GitHub access")

    def compare_two_hosts(self, folder: Path, changed: dict[str, str]):
        """The check's own tasks on two hosts, which share the paths but not the files' contents.

        `changed` are the files that differ on the second host, next to its key, token and settings.
        """
        by_name = {task["name"]: task for task in self.load(self.ROLE / "tasks/credentials-check.yml")}
        files = folder / "host"
        contents = {}
        for host, letter in (("one", "a"), ("two", "b")):
            settings = {"app": f"example-agent-{letter}", "app_id": letter, "installation_id": letter, "org": ORG}
            contents[host] = {"key/key.pem": f"key of {host}", "token/token": f"token of {host}",
                              "config/config.json": json.dumps(settings), "token/status.json": "{}",
                              "libexec/grumpylab-github-token": "service", "libexec/git-credential-grumpylab": "helper",
                              **(changed if host == "two" else {})}
        answers = [{"rc": 0, "stdout": "", "stdout_lines": []}] * 7
        play = [{
            "hosts": "all", "gather_facts": False, "serial": 1, "tasks": [
                {"name": "Put this host's files in place", "ansible.builtin.copy": {
                    "dest": str(files) + "/{{ item.key }}", "content": "{{ item.value | string }}", "mode": "0400"},
                 "loop": "{{ contents[inventory_hostname] | dict2items }}", "no_log": True},
                {"name": "Stand in for the account's answers",
                 "ansible.builtin.set_fact": {"agent_host_github_asked": {"results": answers}}},
                *(by_name[name] for name in self.COMPARED)]},
            {"hosts": "all", "gather_facts": False,
             "tasks": [by_name["Assert that all agent hosts have the same GitHub access"]]}]
        variables = {"contents": contents, "agent_host_github_permissions": PERMISSIONS,
                     "agent_host_github_key_dir": f"{files}/key", "agent_host_github_token_dir": f"{files}/token",
                     "agent_host_github_config_dir": f"{files}/config", "agent_host_libexec_dir": f"{files}/libexec"}
        for name in ("key", "token", "config", "libexec"):
            (files / name).mkdir(parents=True)
        (folder / "play.yml").write_text(json.dumps(play))
        (folder / "vars.json").write_text(json.dumps(variables))
        (folder / "ansible.cfg").write_text("[defaults]\n")
        run = subprocess.run(["ansible-playbook", "-v", "-i", "one,two,", "-c", "local", "-e", "@vars.json", "play.yml"],
                             cwd=folder, env={**os.environ, "ANSIBLE_CONFIG": str(folder / "ansible.cfg"),
                                              "ANSIBLE_NOCOLOR": "1"}, capture_output=True, text=True)
        return run.returncode, run.stdout + run.stderr

    @unittest.skipUnless(shutil.which("ansible-playbook"), "needs ansible-playbook")
    def test_two_hosts_may_differ_in_key_token_and_app(self):
        with tempfile.TemporaryDirectory() as folder:
            code, output = self.compare_two_hosts(Path(folder), {})
        self.assertEqual(code, 0, output)
        self.assertIn("All assertions passed", output)
        for host in ("one", "two"):
            for secret in (f"key of {host}", f"token of {host}"):
                self.assertNotIn(hashlib.sha256(secret.encode()).hexdigest(), output)

    @unittest.skipUnless(shutil.which("ansible-playbook"), "needs ansible-playbook")
    def test_two_hosts_may_not_differ_in_anything_else(self):
        other = json.dumps({"app": "example-agent-b", "app_id": "b", "installation_id": "b", "org": "other-org"})
        for name, content in (("libexec/grumpylab-github-token", "changed"), ("config/config.json", other)):
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                code, output = self.compare_two_hosts(Path(folder), {name: content})
                self.assertEqual(code, 2, output)
                self.assertIn("GitHub access differs", output)

    @unittest.skipUnless(shutil.which("ansible-playbook"), "needs ansible-playbook")
    def test_a_failed_install_says_what_happened_to_the_key(self):
        """The playbook's own block, with every module replaced and one step failing."""
        playbook = self.load(ROOT / "orchestration/ansible/playbooks/install-github-app-key.yml")[0]
        install = next(task for task in playbook["tasks"] if task["name"] == "Install the key")
        kept = "unchanged."
        cases = {
            "Copy the key as a candidate, root only": ("not installed: this step failed: Copy the key", kept),
            "Try the candidate with GitHub before it replaces the key in use": ("not installed: refused by the test", kept),
            "Put the candidate in use": ("not installed: this step failed: Put the candidate", kept),
            "Make a token with it now": ("The key is in use, but a later step failed (Make a token", "systemctl status"),
        }

        def stand_in(task, failing):
            script = "echo refused by the test >&2; exit 1" if task["name"] == failing else "true"
            return {"name": task["name"], "ansible.builtin.command": {"argv": ["sh", "-c", script]},
                    **{key: task[key] for key in ("register", "no_log") if key in task}}

        for failing, expected in cases.items():
            with self.subTest(failing), tempfile.TemporaryDirectory() as folder:
                self.assertIn(failing, [task["name"] for task in install["block"]])
                drop, stop = install["rescue"]
                play = [{"hosts": "localhost", "gather_facts": False, "tasks": [{
                    "name": "Install", "block": [stand_in(task, failing) for task in install["block"]],
                    "rescue": [stand_in(drop, None), stop]}]}]
                path = Path(folder) / "play.yml"
                path.write_text(json.dumps(play))
                config = Path(folder) / "ansible.cfg"
                config.write_text("[defaults]\n")
                run = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", str(path)], cwd=folder,
                                     env={**os.environ, "ANSIBLE_CONFIG": str(config), "ANSIBLE_NOCOLOR": "1"},
                                     capture_output=True, text=True)
                shown = " ".join((run.stdout + run.stderr).split())
                self.assertEqual(run.returncode, 2, shown)
                for text in expected:
                    self.assertIn(text, shown)
                self.assertNotIn("undefined", shown)

    def test_the_key_playbook_never_logs_the_key(self):
        playbook = self.load(ROOT / "orchestration/ansible/playbooks/install-github-app-key.yml")[0]
        install = next(task for task in playbook["tasks"] if task["name"] == "Install the key")
        write = install["block"][0]
        self.assertEqual(write["secret_file"]["mode"], "0400")
        self.assertIs(write["no_log"], True)
        self.assertEqual(install["block"][1]["ansible.builtin.command"]["argv"][2], "--test")


if __name__ == "__main__":
    unittest.main()
