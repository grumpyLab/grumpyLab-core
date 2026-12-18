"""The coordinator's GitHub App (scripts/coordinator_github.py): token, gh, Git and the session's environment.

Runs against the local stand-in for GitHub's API from test_agent_host_github, with
keys made in the test; no GitHub, no real key, and nothing in the checkout's key folder.
"""

import datetime as dt
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import coordinator_github as cg  # noqa: E402
import configuration  # noqa: E402  (the configuration the tests are given)
from test_agent_host_github import FakeGitHub, ORG, PERMISSIONS, TOKEN, rsa, serialization  # noqa: E402

SETTINGS = {"app": "example-coordinator", "app_id": "12345", "installation_id": "678", "org": ORG,
            "permissions": PERMISSIONS}


def new_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def pem(key) -> bytes:
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())


def write_token(folder: Path, minutes: int, token: str = TOKEN) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "token").write_text(token)
    expires = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=minutes)).strftime(cg.TIME_FORMAT)
    (folder / "status.json").write_text(json.dumps({"app": SETTINGS["app"], "org": ORG, "expires_at": expires}))


class Folder(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())) / cg.FOLDER


@unittest.skipIf(rsa is None, "needs cryptography (the toolbox has it)")
class MintTests(Folder):
    def setUp(self):
        super().setUp()
        self.key = new_key()
        self.github = FakeGitHub(self.key.public_key(), app=SETTINGS["app"])
        self.addCleanup(self.github.server.server_close)
        self.addCleanup(self.github.server.shutdown)

    def test_a_token_is_kept_private_with_its_expiry(self):
        expires = cg.mint(SETTINGS, pem(self.key), self.folder, self.github.url)
        self.assertEqual((self.folder / "token").read_text(), TOKEN)
        status = json.loads((self.folder / "status.json").read_text())
        self.assertEqual((status["app"], status["org"], status["expires_at"]), (SETTINGS["app"], ORG, expires))
        for path in (self.folder / "token", self.folder / "status.json"):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.folder.stat().st_mode), 0o700)
        path, _, body = self.github.requests[-1]
        self.assertEqual((path, body["permissions"]), ("/app/installations/678/access_tokens", PERMISSIONS))

    def test_another_apps_key_is_refused_and_nothing_is_written(self):
        with self.assertRaisesRegex(cg.CoordinatorError, "not a key of example-coordinator"):
            cg.mint(SETTINGS, pem(new_key()), self.folder, self.github.url)
        self.assertFalse(self.folder.exists())

    def test_the_check_writes_nothing_and_shows_no_token(self):
        message = cg.check(SETTINGS, pem(self.key), self.github.url)
        self.assertIn("the key of example-coordinator works (SHA256:", message)
        self.assertNotIn(TOKEN, message)
        self.assertFalse(self.folder.exists())

    def test_the_key_comes_from_its_file_only(self):
        key_file = self.folder.parent / "app.pem"
        key_file.write_bytes(pem(self.key))
        key_file.chmod(0o600)
        self.assertEqual(cg.key_from(key_file), pem(self.key))
        key_file.chmod(0o640)
        with self.assertRaisesRegex(cg.CoordinatorError, "can be read by others"):
            cg.key_from(key_file)
        key_file.write_text("hello\n")
        key_file.chmod(0o600)
        with self.assertRaisesRegex(cg.CoordinatorError, "no PEM private key"):
            cg.key_from(key_file)
        with self.assertRaisesRegex(cg.CoordinatorError, "no key at"):
            cg.key_from(self.folder / "missing.pem")

    def test_main_mints_with_the_settings_and_the_key(self):
        key_file = self.folder.parent / "app.pem"
        key_file.write_bytes(pem(self.key))
        key_file.chmod(0o600)
        with mock.patch.object(cg, "app_settings", return_value={**SETTINGS, "key_file": "app.pem"}), \
                mock.patch.object(cg, "token_dir", return_value=self.folder), \
                mock.patch.object(cg, "API_URL", self.github.url):
            output = io.StringIO()
            with mock.patch("sys.stdout", output):
                self.assertEqual(cg.main(["mint"]), 0)
        self.assertIn("new token, valid until", output.getvalue())
        self.assertNotIn(TOKEN, output.getvalue())


@unittest.skipIf(rsa is None, "needs cryptography (the toolbox has it)")
class ClockTests(Folder):
    """A refused request is blamed on the clock when GitHub's Date says it's wrong, else on the key."""

    def setUp(self):
        super().setUp()
        self.github = FakeGitHub(new_key().public_key(), app=SETTINGS["app"])  # refuses this test's key
        self.addCleanup(self.github.server.server_close)
        self.addCleanup(self.github.server.shutdown)
        self.key = pem(new_key())

    def refusal(self, offset_minutes):
        later = dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=offset_minutes)
        with mock.patch.object(cg, "utc_now", return_value=later), \
                self.assertRaises(cg.CoordinatorError) as caught:
            cg.check(SETTINGS, self.key, self.github.url)
        return str(caught.exception)

    def test_a_slow_clock_is_named_with_the_fix(self):
        message = self.refusal(-10)
        self.assertRegex(message, r"this clock is (59[0-9]|60[0-9]) seconds behind GitHub's")
        self.assertIn("the key may well be fine", message)
        self.assertIn("chronyc -a makestep", message)

    def test_a_fast_clock_too(self):
        self.assertIn("seconds ahead of GitHub's", self.refusal(+2))

    def test_a_clock_behind_by_less_than_the_token_lasts_is_not_blamed(self):
        # The token is valid until nine minutes after this clock's now, so five behind still works.
        message = self.refusal(-5)
        self.assertIn("not a key of example-coordinator", message)
        self.assertNotIn("clock", message)

    def test_the_fix_sets_the_clock_from_the_mac_when_chrony_does_nothing(self):
        self.assertIn('podman machine ssh "sudo date -u -s @$(date -u +%s)"', self.refusal(-10))

    def test_with_the_right_time_the_key_is_blamed(self):
        message = self.refusal(0)
        self.assertIn("not a key of example-coordinator", message)
        self.assertNotIn("clock", message)

    def test_without_an_answer_the_key_is_blamed(self):
        with mock.patch.object(cg, "clock_skew", return_value=None), self.assertRaises(cg.CoordinatorError) as caught:
            cg.check(SETTINGS, self.key, self.github.url)
        self.assertIn("not a key of", str(caught.exception))


class ToolboxHintTests(unittest.TestCase):
    def test_without_the_toolbox_modules_it_says_to_use_the_toolbox(self):
        for command, target in (("check", "check"), ("mint", "token")):
            err = io.StringIO()
            with mock.patch.dict(sys.modules, {"yaml": None}), mock.patch("sys.stderr", err):
                self.assertEqual(cg.main([command]), 1)
            self.assertIn("yaml is not installed here", err.getvalue())
            self.assertIn(f"scripts/toolbox make coordinator-github-{target}", err.getvalue())
            self.assertNotIn("Traceback", err.getvalue())


class SettingsTests(unittest.TestCase):
    def test_the_app_comes_with_the_agents_organization_and_permissions(self):
        settings = cg.app_settings(configuration.TEST_DATA / cg.SETTINGS)  # invented, complete
        self.assertEqual(settings["app"], "example-coordinator")
        self.assertEqual(settings["org"], "example-org")
        self.assertEqual(settings["key_file"], "example-coordinator.pem")
        self.assertIn("contents", settings["permissions"])

    def test_a_missing_value_is_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "agent-hosts.yaml"
            path.write_text("agent_host_github_org: example-org\n"
                            "coordinator_github_app: {name: example-coordinator, app_id: 1, installation_id:}\n")
            with self.assertRaisesRegex(cg.CoordinatorError,
                                        "coordinator_github_app.installation_id, agent_host_github_permissions"):
                cg.app_settings(path)

    def test_the_key_file_is_a_name_in_the_key_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "agent-hosts.yaml"
            path.write_text("agent_host_github_org: example-org\nagent_host_github_permissions: {contents: write}\n"
                            "coordinator_github_app: {name: c, app_id: 1, installation_id: 2, key_file: ../x.pem}\n")
            with self.assertRaisesRegex(cg.CoordinatorError, "a file name in the key folder"):
                cg.app_settings(path)


class TokenTests(Folder):
    def fake_run(self, minutes=60, code=0):
        calls = []

        def run(argv, **kwargs):
            calls.append(argv)
            if code == 0:
                write_token(self.folder, minutes)
            return subprocess.CompletedProcess(argv, code)
        return run, calls

    def test_a_fresh_token_is_used_as_it_is(self):
        write_token(self.folder, 30)
        run, calls = self.fake_run()
        self.assertEqual(cg.ensure_token(self.folder, run=run)["org"], ORG)
        self.assertEqual(calls, [])

    def test_a_missing_or_expiring_token_is_renewed_through_the_toolbox(self):
        for minutes in (None, 5, -5):
            with self.subTest(minutes=minutes):
                shutil.rmtree(self.folder, ignore_errors=True)
                if minutes is not None:
                    write_token(self.folder, minutes)
                run, calls = self.fake_run()
                cg.ensure_token(self.folder, run=run)
                self.assertEqual([argv[-2:] for argv in calls], [["make", "coordinator-github-token"]])
                self.assertTrue(calls[0][0].endswith("scripts/toolbox"))

    def test_a_failed_renewal_says_where_to_look(self):
        run, _ = self.fake_run(code=2)
        with self.assertRaisesRegex(cg.CoordinatorError, "make coordinator-github-check"):
            cg.ensure_token(self.folder, run=run)


class CredentialTests(TokenTests):
    def ask(self, request: str, operation="get"):
        out = io.StringIO()
        run, calls = self.fake_run()
        with mock.patch("sys.stderr", io.StringIO()) as err:
            cg.credential([operation], io.StringIO(request), out, self.folder, run=run)
        return out.getvalue(), err.getvalue(), calls

    def test_the_organization_gets_the_apps_token(self):
        write_token(self.folder, 30)
        out, _, calls = self.ask(f"protocol=https\nhost=github.com\npath={ORG}/repo.git\n\n")
        self.assertEqual(out, f"username=x-access-token\npassword={TOKEN}\n")
        self.assertEqual(calls, [])

    def test_another_organization_or_host_gets_nothing_and_no_prompt(self):
        write_token(self.folder, 30)
        for request in ("protocol=https\nhost=github.com\npath=someone-else/repo.git\n\n",
                        "protocol=https\nhost=gitlab.example\npath=example-org/repo.git\n\n",
                        "protocol=http\nhost=github.com\npath=example-org/repo.git\n\n"):
            with self.subTest(request=request):
                out, err, _ = self.ask(request)
                self.assertEqual(out, "quit=1\n")
                self.assertNotIn(TOKEN, out + err)

    def test_another_host_never_starts_a_renewal(self):
        _, _, calls = self.ask("protocol=https\nhost=gitlab.example\npath=x/y\n\n")
        self.assertEqual(calls, [])

    def test_store_and_erase_do_nothing(self):
        for operation in ("store", "erase"):
            out, _, calls = self.ask(f"protocol=https\nhost=github.com\npassword={TOKEN}\n\n", operation)
            self.assertEqual((out, calls), ("", []))


class GhTests(Folder):
    def setUp(self):
        super().setUp()
        bin_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.gh = bin_dir / "gh"
        self.gh.write_text("#!/bin/sh\n")
        self.gh.chmod(0o755)
        self.environ = {"PATH": f"{cg.SHIMS}{os.pathsep}{bin_dir}", "GITHUB_TOKEN": "the-operators",
                        "GH_TOKEN": "the-operators", "HOME": "/home/x"}

    def call(self, argv):
        execute, out, err = mock.Mock(), io.StringIO(), io.StringIO()
        with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            code = cg.run_gh(argv, self.environ, self.folder, run=mock.Mock(side_effect=AssertionError("no renewal")),
                             execute=execute)
        return code, execute, out.getvalue() + err.getvalue()

    def test_a_command_runs_the_installed_gh_with_the_apps_token_only(self):
        write_token(self.folder, 30)
        _, execute, _ = self.call(["pr", "list"])
        path, argv, env = execute.call_args.args
        self.assertEqual((path, argv), (str(self.gh), [str(self.gh), "pr", "list"]))
        self.assertEqual(env["GH_TOKEN"], TOKEN)
        self.assertNotIn("GITHUB_TOKEN", env)
        self.assertEqual(env["GH_CONFIG_DIR"], str(self.folder / "gh-config"))
        self.assertEqual(list((self.folder / "gh-config").iterdir()), [])

    def test_commands_that_would_show_or_store_a_token_are_refused(self):
        for argv in (["auth", "token"], ["auth", "login"], ["auth", "status", "--show-token"], ["alias", "set"]):
            with self.subTest(argv=argv):
                code, execute, text = self.call(argv)
                self.assertEqual(code, 2)
                execute.assert_not_called()
                self.assertIn("coordinator", text)

    def test_auth_status_answers_without_github_and_without_the_token(self):
        write_token(self.folder, 30)
        code, execute, text = self.call(["auth", "status"])
        self.assertEqual(code, 0)
        execute.assert_not_called()
        self.assertIn(f"App: example-coordinator, for the organization {ORG}", text)
        self.assertNotIn(TOKEN, text)

    def test_version_needs_no_token(self):
        _, execute, _ = self.call(["--version"])
        self.assertNotIn("GH_TOKEN", execute.call_args.args[2])

    def test_without_an_installed_gh_it_says_so(self):
        self.environ["PATH"] = str(cg.SHIMS)
        code, execute, text = self.call(["pr", "list"])
        self.assertEqual(code, 1)
        self.assertIn("gh is not installed", text)

    def test_another_checkouts_wrapper_is_not_taken_for_the_installed_gh(self):
        other = Path(self.enterContext(tempfile.TemporaryDirectory()))
        shutil.copy2(cg.SHIMS / "gh", other / "gh")
        installed = self.environ["PATH"].split(os.pathsep)[1]
        write_token(self.folder, 30)
        self.environ["PATH"] = os.pathsep.join([str(cg.SHIMS), str(other), installed])
        _, execute, _ = self.call(["pr", "list"])
        self.assertEqual(execute.call_args.args[0], str(self.gh))
        self.environ["PATH"] = os.pathsep.join([str(other), str(cg.SHIMS)])
        code, execute, text = self.call(["pr", "list"])
        self.assertEqual(code, 1)
        execute.assert_not_called()
        self.assertIn("gh is not installed", text)


class SessionEnvTests(Folder):
    def test_a_session_gets_the_apps_gh_and_git_helper_and_not_the_operators(self):
        script = cg.session_env(self.folder) + (
            'printf "%s\\n" "$PATH" "$GH_CONFIG_DIR" "${GH_TOKEN-unset}"\n'
            "git config --get-all credential.https://github.com.helper\n"
            "git config --get credential.https://github.com.useHttpPath\n")
        env = {"PATH": os.environ["PATH"], "HOME": str(self.folder.parent), "GH_TOKEN": "the-operators",
               "GIT_CONFIG_NOSYSTEM": "1"}
        result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=True)
        path, gh_config, gh_token, *git = result.stdout.splitlines()
        self.assertTrue(path.startswith(f"{cg.SHIMS}:"))
        self.assertEqual((gh_config, gh_token), (str(self.folder / "gh-config"), "unset"))
        self.assertEqual(git, ["", str(cg.SHIMS / "git-credential-grumpylab-coordinator"), "true"])

    def test_the_lines_name_full_paths_whatever_folder_a_session_starts_in(self):
        before = os.getcwd()
        try:
            os.chdir(self.folder.parent)  # a folder above the checkout, as on the workstation
            text = cg.session_env(self.folder)
        finally:
            os.chdir(before)
        self.assertEqual(text, cg.session_env(self.folder))
        self.assertTrue(cg.SHIMS.is_absolute())
        self.assertIn(f"export PATH={cg.SHIMS}:", text)
        self.assertIn(f"GIT_CONFIG_VALUE_1={cg.SHIMS / 'git-credential-grumpylab-coordinator'}", text)
        result = subprocess.run([sys.executable, str(ROOT / "scripts/coordinator_github.py"), "session-env"],
                                cwd=self.folder.parent, capture_output=True, text=True, check=True)
        self.assertIn(f"export PATH={cg.SHIMS}:", result.stdout)

    def test_the_shims_call_this_script(self):
        for name, command in (("gh", "gh"), ("git-credential-grumpylab-coordinator", "credential")):
            text = (cg.SHIMS / name).read_text()
            self.assertIn(f'coordinator_github.py" {command} "$@"', text)
            self.assertTrue(os.access(cg.SHIMS / name, os.X_OK))


if __name__ == "__main__":
    unittest.main()
