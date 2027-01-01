"""tests/configuration.py: the configuration the tests are given, and make config-check's real checks."""

from pathlib import Path
import os
import contextlib
import io
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
import configuration  # noqa: E402  (the configuration the tests are given)


class RealConfigurationTests(unittest.TestCase):
    def test_the_mark_is_there_for_the_runner(self):
        @configuration.real_configuration
        def check(self):
            pass
        self.assertTrue(check.real_configuration)
        self.assertEqual(getattr(check, "__unittest_skip__", False), not configuration.REAL)

    def test_an_example_skips_the_real_checks_by_name(self):
        env = {**configuration.scrubbed(os.environ), "GRUMPYLAB_CONFIG_DIR": str(configuration.TEST_DATA)}
        result = subprocess.run([sys.executable, str(ROOT / "tests/configuration.py"), "real-checks"], env=env,
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("is an example", result.stdout)

    def real_checks(self, *modules):
        """real-checks on a folder of test modules, as if the configuration given were real."""
        with tempfile.TemporaryDirectory() as folder:
            for name, text in modules:
                (Path(folder) / name).write_text(textwrap.dedent(text))
            stderr = io.StringIO()
            names = [Path(name).stem for name, _ in modules]
            self.addCleanup(lambda: [sys.modules.pop(name, None) for name in names])
            self.addCleanup(lambda: folder in sys.path and sys.path.remove(folder))
            with mock.patch.object(configuration, "REAL", True), contextlib.redirect_stderr(stderr), \
                    contextlib.redirect_stdout(io.StringIO()):
                return configuration.real_checks(Path(folder)), stderr.getvalue()

    CHECK = """\
        import unittest
        import configuration

        class Checks(unittest.TestCase):
            @configuration.real_configuration
            def test_a_value(self):
                pass
        """

    def test_real_checks_run_the_marked_tests(self):
        code, stderr = self.real_checks(("test_rc_one.py", self.CHECK))
        self.assertEqual(code, 0, stderr)

    def test_a_check_that_fails_is_counted_and_nothing_says_passed(self):
        code, stderr = self.real_checks(("test_rc_three.py", self.CHECK.replace("pass\n", "self.fail()\n")))
        self.assertEqual(code, 1)
        self.assertIn("real-configuration checks: 1 of 1 failed", stderr)

    def test_a_test_module_that_does_not_load_fails_the_real_checks(self):
        # With another number of nodes, an unpacking at import would raise like this.
        code, stderr = self.real_checks(("test_rc_two.py", self.CHECK),
                                        ("test_rc_broken.py", "A, B, C = [1, 2]\n"))
        self.assertEqual(code, 1)
        self.assertIn("test_rc_broken", stderr)
        self.assertIn("did not load", stderr)

    def test_the_environment_of_a_live_test_holds_no_credential(self):
        environ = {"PATH": "/bin", "BWS_ACCESS_TOKEN": "x", "GRUMPYLAB_ENV_FILE": "/e", "CLOUDFLARE_TOKEN": "y",
                   "SOME_SECRET": "z", "HOME": "/h"}
        self.assertEqual(configuration.scrubbed(environ), {"PATH": "/bin", "HOME": "/h"})

    def test_a_live_test_finds_no_real_program(self):
        configuration.live_copy(self)
        result = subprocess.run(["ssh", "-V"], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 127)
        self.assertIn("no fake for ssh", result.stderr)
