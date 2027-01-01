import base64
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


WRAPPER = Path(__file__).resolve().parents[1] / "scripts/octodns"


import configuration  # noqa: E402  (the configuration the tests are given)

# The targets here reach live systems: run them on a live copy, with fakes only.
def setUpModule():
    configuration.live_copy()


class OctodnsEnvironmentTests(unittest.TestCase):
    def run_wrapper(self, file_contents, inherited, expected, extra=""):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".env").write_text(file_contents)
            tool = root / "octodns-sync"
            tool.write_text(
                "#!/bin/bash\n"
                '[[ "${CLOUDFLARE_TOKEN-unset}" == "$EXPECTED_TOKEN" ]] || exit 1\n'
                + extra
            )
            tool.chmod(0o700)
            environment = {
                "PATH": f"{root}:{os.environ.get('PATH', '/usr/bin:/bin')}",
                "GRUMPYLAB_CONFIG_DIR": os.environ["GRUMPYLAB_CONFIG_DIR"],
                "TMPDIR": os.environ.get("TMPDIR", str(root)),
                "EXPECTED_TOKEN": expected,
                # The fake tool on PATH, never the checkout's .venv, which may or may not exist.
                "GRUMPYLAB_TOOLBOX": "1",
                **inherited,
            }
            return subprocess.run(
                ["/bin/bash", str(WRAPPER), "plan"],
                cwd=root,
                env=environment,
                capture_output=True,
                check=False,
            )

    def test_injected_values_survive_empty_and_placeholder_env_entries(self):
        result = self.run_wrapper(
            "CLOUDFLARE_TOKEN=replace-me\n",
            {"CLOUDFLARE_TOKEN": "injected-token"},
            "injected-token",
        )
        self.assertEqual(result.returncode, 0)

    def test_file_values_are_used_when_not_inherited(self):
        result = self.run_wrapper(
            "CLOUDFLARE_TOKEN=local-token\nOTHER_SERVICE_TOKEN=other\n",
            {},
            "local-token",
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode())

    def test_a_placeholder_is_fetched_and_stops_without_the_read_token(self):
        # The wrapper declares the Cloudflare token itself, as the dns-* targets do.
        result = self.run_wrapper("CLOUDFLARE_TOKEN=replace-me\n", {}, "unset")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("CLOUDFLARE_TOKEN", result.stderr.decode())

    def test_a_caller_can_neither_widen_nor_unfilter(self):
        tool = "[[ \"${OTHER_SERVICE_TOKEN-unset}\" == unset ]] || exit 1\n"
        for inherited in ({"GRUMPYLAB_SECRETS": "OTHER_SERVICE_TOKEN"},):
            with self.subTest(inherited=inherited):
                result = self.run_wrapper(
                    "CLOUDFLARE_TOKEN=local-token\nOTHER_SERVICE_TOKEN=other\n",
                    inherited, "local-token", extra=tool)
                self.assertEqual(result.returncode, 0, result.stderr.decode())

    def test_file_values_are_literal_and_not_executed(self):
        result = self.run_wrapper(
            "CLOUDFLARE_TOKEN='file-$(bad)-$value'\n",
            {},
            "file-$(bad)-$value",
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode())

    def test_an_account_email_in_the_file_no_longer_reaches_octodns(self):
        # A scoped token goes alone: with an email the provider would send it as the global key.
        tool = "[[ \"${CLOUDFLARE_EMAIL-unset}\" == unset ]] || exit 1\n"
        result = self.run_wrapper("CLOUDFLARE_EMAIL=someone@example.test\nCLOUDFLARE_TOKEN=local-token\n", {},
                                  "local-token", extra=tool)
        self.assertEqual(result.returncode, 0, result.stderr.decode())

    def run_with_config(self, config, stored=(), action="plan", env_file="", options=(), tool=""):
        """The wrapper on a config file of its own, with a fetched set that holds `stored`; prints what octoDNS got."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".env").write_text(env_file)
            (root / "config.yaml").write_text(config)
            secrets = root / "set"
            secrets.mkdir()
            for name in stored:
                (secrets / name).write_text(f"stored-{name}")
            for name in ("octodns-sync", "octodns-validate"):
                (root / name).write_text('#!/bin/bash\necho "key=${INTERNAL_DNS_KEY_SECRET-unset} token=${CLOUDFLARE_TOKEN-unset}"\n' + tool)
                (root / name).chmod(0o700)
            environment = {"PATH": f"{root}:{os.environ.get('PATH', '/usr/bin:/bin')}", "TMPDIR": str(root),
                           "GRUMPYLAB_CONFIG_DIR": os.environ["GRUMPYLAB_CONFIG_DIR"], "GRUMPYLAB_TOOLBOX": "1",
                           "GRUMPYLAB_ENV_FILE": str(root / ".env"), "ANSIBLE_PRIVATE_KEY_FILE": str(root / "none"),
                           "GRUMPYLAB_AGENT_SECRETS": str(secrets)}
            return subprocess.run(["/bin/bash", str(WRAPPER), action, str(root / "config.yaml"), *options], cwd=root,
                                  env=environment, capture_output=True, text=True, check=False)

    USES_KEY = "providers:\n  live:\n    key_secret: env/INTERNAL_DNS_KEY_SECRET\n"

    def test_validating_reaches_no_server_and_gets_a_dummy_key(self):
        result = self.run_with_config(self.USES_KEY, ("CLOUDFLARE_TOKEN",), "validate",
                                      env_file="INTERNAL_DNS_KEY_SECRET=left-over\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        key = result.stdout.split()[0].removeprefix("key=")
        self.assertEqual(base64.b64decode(key, validate=True), bytes(32))

    def test_a_plan_with_the_key_asks_the_primary_and_stops_without_it(self):
        # Neither the fetched set nor .env supplies it; octoDNS never starts. The rest is in test_dns_update_key.py.
        result = self.run_with_config(self.USES_KEY, ("CLOUDFLARE_TOKEN", "INTERNAL_DNS_KEY_SECRET"),
                                      env_file="INTERNAL_DNS_KEY_SECRET=left-over\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("DNS update key: ", result.stderr)

    def test_another_installation_needs_no_internal_key(self):
        for config in ("providers: {}\n", "  # key_secret: env/INTERNAL_DNS_KEY_SECRET\n",
                       "providers:\n  x:\n    y: env/INTERNAL_DNS_KEY_SECRET_OLD\n"):
            result = self.run_with_config(config, ("CLOUDFLARE_TOKEN",))
            self.assertEqual((result.returncode, result.stdout), (0, "key=unset token=stored-CLOUDFLARE_TOKEN\n"), result.stderr)

    def test_an_apply_needs_a_checksum_that_is_compared_and_a_plan_takes_none(self):
        checksum = ("--checksum", "a" * 64)
        for compared, action, options, passes in (
                ("true", "apply", checksum, True), ("true", "force", checksum, True), ("true", "apply", (), False),
                ("true", "force", ("--checksum", ""), False), ("false", "apply", checksum, False), ("true", "plan", checksum, False)):
            with self.subTest(compared=compared, action=action, options=options):
                result = self.run_with_config(f"manager: {{enable_checksum: {compared}}}\n", ("CLOUDFLARE_TOKEN",), action, options=options)
                self.assertEqual((result.returncode, bool(result.stdout)), (0, True) if passes else (2, False), result.stderr)

    def test_a_plan_ends_with_the_command_that_applies_it_or_says_why_not(self):
        log = f"echo '2027-01-01T00:00:00  [1] INFO    Checksum checksum={'a' * 64}' >&2"
        for compared, tool, status, last in (
                ("true", log, 0, rf"make dns-apply DNS_CHECKSUM={'a' * 64} DNS_CONFIG=\S+/config\.yaml$"),
                ("false", "echo plan >&2", 0, "needs enable_checksum: true"), ("true", "echo none >&2", 0, "^none$"),
                ("true", f"{log}; exit 3", 3, f"checksum={'a' * 64}$")):
            with self.subTest(tool=tool, compared=compared):
                result = self.run_with_config(f"manager: {{enable_checksum: {compared}}}\n", ("CLOUDFLARE_TOKEN",), tool=tool)
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertRegex(result.stderr.splitlines()[-1], last)

    def test_a_missing_config_file_is_named(self):
        result = subprocess.run(["/bin/bash", str(WRAPPER), "plan", "/nonexistent/config.yaml"],
                                env={**os.environ, "CLOUDFLARE_TOKEN": "x"}, capture_output=True, text=True, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("/nonexistent/config.yaml", result.stderr)


if __name__ == "__main__":
    unittest.main()
