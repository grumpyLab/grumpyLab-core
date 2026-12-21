"""The core's NoDeletes octoDNS processor (services/dns/processors).

octoDNS runs in-process with a YAML source and a YAML target in a temporary
folder: nothing is reached.
"""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

CORE = Path(__file__).resolve().parents[1]
PROCESSORS = CORE / "services/dns/processors"
sys.path.insert(0, str(PROCESSORS))

from octodns.manager import Manager  # noqa: E402
from octodns.processor.base import ProcessorException  # noqa: E402

import grumpylab_octodns  # noqa: E402

ZONE = "example.net."

CONFIG = textwrap.dedent("""\
    providers:
      source:
        class: octodns.provider.yaml.YamlProvider
        directory: ./source
        enforce_order: false
      target:
        class: octodns.provider.yaml.YamlProvider
        directory: ./target
        enforce_order: false
    processors:
      no-deletes:
        class: grumpylab_octodns.NoDeletes
    zones:
      example.net.:
        sources: [source]
        targets: [target]
        processors: [no-deletes]
    """)

PROVIDER = textwrap.dedent("""\
    '':
      type: TXT
      value: v=spf1 -all
    www:
      type: A
      value: 192.0.2.10
    """)


class NoDeletesTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        (self.root / "source").mkdir()
        (self.root / "target").mkdir()
        (self.root / "config.yaml").write_text(CONFIG)
        (self.root / "target" / f"{ZONE}yaml").write_text(PROVIDER)
        self.cwd = os.getcwd()
        os.chdir(self.root)

    def tearDown(self):
        os.chdir(self.cwd)
        self.directory.cleanup()

    def plan(self, zone_file):
        (self.root / "source" / f"{ZONE}yaml").write_text(textwrap.dedent(zone_file))
        manager = Manager(str(self.root / "config.yaml"))
        # A real sync, into the temporary YAML target: a dry run always returns 0.
        return manager.sync(dry_run=False)

    def test_a_delete_fails_the_plan_and_names_the_record(self):
        with self.assertRaises(ProcessorException) as raised:
            self.plan("""\
                '':
                  type: TXT
                  value: v=spf1 -all
                """)
        message = str(raised.exception)
        self.assertIn("www.example.net. A", message)
        self.assertIn("1 record(s)", message)
        self.assertNotIn("TXT", message)

    def test_creates_and_updates_pass(self):
        changes = self.plan("""\
            '':
              type: TXT
              value: v=spf1 mx -all
            www:
              type: A
              value: 192.0.2.10
            mail:
              type: A
              value: 192.0.2.25
            """)
        self.assertEqual(changes, 2)

    def test_a_record_marked_ignored_is_not_counted(self):
        # The provider's www is kept up by another tool: marked ignored, not left out.
        changes = self.plan("""\
            '':
              type: TXT
              value: v=spf1 -all
            www:
              type: A
              value: 192.0.2.99
              octodns:
                ignored: true
            """)
        self.assertEqual(changes, 0)

    def test_no_plan_passes(self):
        processor = grumpylab_octodns.NoDeletes("no-deletes")
        self.assertIsNone(processor.process_plan(None, [], None))


class WrapperPathTests(unittest.TestCase):
    def test_the_wrapper_puts_the_processors_on_the_python_path(self):
        import configuration  # the configuration the tests are given

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tool = root / "octodns-validate"
            tool.write_text('#!/bin/bash\nprintf %s "$PYTHONPATH"\n')
            tool.chmod(0o700)
            environment = {
                "PATH": f"{root}:{os.environ.get('PATH', '/usr/bin:/bin')}",
                "GRUMPYLAB_CONFIG_DIR": str(configuration.CONFIG),
                "TMPDIR": os.environ.get("TMPDIR", str(root)),
                "GRUMPYLAB_TOOLBOX": "1",
                "PYTHONPATH": "/elsewhere",
            }
            result = subprocess.run(
                ["/bin/bash", str(CORE / "scripts/octodns"), "--operator-env-loaded", "validate"],
                cwd=root, env=environment, capture_output=True, text=True, check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, f"{PROCESSORS}:/elsewhere")


if __name__ == "__main__":
    unittest.main()
