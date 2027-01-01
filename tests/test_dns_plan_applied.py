"""An apply does what the plan showed. octoDNS runs in-process, from YAML to YAML in a temporary folder."""

from pathlib import Path
import tempfile
import unittest

from octodns.manager import Manager, ManagerException

CONFIG = """
manager: {{enable_checksum: true}}
providers:
  source: {{class: octodns.provider.yaml.YamlProvider, directory: {root}/source, enforce_order: false}}
  target: {{class: octodns.provider.yaml.YamlProvider, directory: {root}/target, enforce_order: false}}
zones:
  example.net.: {{sources: [source], targets: [target]}}
"""
SERVED = "{'': {type: TXT, value: old}, home: {type: A, value: 192.0.2.9}}\n"


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in ("source", "target"):
            (self.root / name).mkdir()
        self.served = self.root / "target/example.net.yaml"
        self.served.write_text(SERVED)

    def sync(self, wanted, **options):
        (self.root / "config.yaml").write_text(CONFIG.format(root=self.root))
        (self.root / "source/example.net.yaml").write_text(wanted)
        return Manager(str(self.root / "config.yaml")).sync(**options)

    def test_a_plan_that_changed_since_is_refused(self):
        wanted = SERVED.replace("old", "new")
        with self.assertLogs("Checksum") as logged:
            self.sync(wanted)
        checksum = logged.records[0].getMessage().removeprefix("checksum=")
        self.served.write_text(SERVED.replace("old", "by-hand"))
        with self.assertRaisesRegex(ManagerException, "does not match"):
            self.sync(wanted, dry_run=False, force=True, checksum=checksum)
        self.served.write_text(SERVED)
        self.assertEqual(self.sync(wanted, dry_run=False, checksum=checksum), 1)


if __name__ == "__main__":
    unittest.main()
