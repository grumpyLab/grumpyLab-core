import contextlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


WRAPPER = Path(__file__).resolve().parents[1] / "scripts/octodns"


import configuration  # noqa: E402  (the configuration the tests are given)

# The targets here reach live systems: run them on a live copy, with fakes only.
_LIVE = contextlib.ExitStack()


def setUpModule():
    configuration.live_copy(_LIVE)


def tearDownModule():
    _LIVE.close()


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
        for inherited in ({"GRUMPYLAB_SECRETS": "OTHER_SERVICE_TOKEN"}, {"GRUMPYLAB_ENV_ALL": "1"}):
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


if __name__ == "__main__":
    unittest.main()
