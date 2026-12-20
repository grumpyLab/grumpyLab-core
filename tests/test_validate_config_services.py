"""validate-config: a service with a runtime carries its operational posture (core#39)."""

import importlib.machinery
import importlib.util
from pathlib import Path
import sys
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
_loader = importlib.machinery.SourceFileLoader("validate_config", str(ROOT / "scripts/validate-config.py"))
_spec = importlib.util.spec_from_loader("validate_config", _loader)
validate_config = importlib.util.module_from_spec(_spec)
_loader.exec_module(validate_config)

FULL = {"runtime": "podman", "owner": "platform", "fqdn": "app.lab.example.net", "health_check": "http",
        "logging": "journald", "metrics": "none", "backup": "rebuild", "runbook": "docs/runbooks/app.md"}


class OperationalFieldsTests(unittest.TestCase):
    def test_a_complete_service_passes(self):
        self.assertEqual(validate_config.validate_operational_fields({"app": FULL}), [])

    def test_a_missing_or_empty_field_fails(self):
        for field in validate_config.OPERATIONAL_FIELDS:
            for value in (None, ""):
                service = {**FULL, field: value} if value == "" else {k: v for k, v in FULL.items() if k != field}
                with self.subTest(field=field, value=value):
                    [error] = validate_config.validate_operational_fields({"app": service})
                    self.assertIn(field, error)

    def test_a_service_without_a_runtime_needs_none(self):
        self.assertEqual(validate_config.validate_operational_fields({"plan": {"exposure": "private"}}), [])

    def test_the_test_data_passes(self):
        services = yaml.safe_load((ROOT / "tests/config/metadata/config/shared/services.yaml").read_text())["services"]
        self.assertEqual(validate_config.validate_operational_fields(services), [])


if __name__ == "__main__":
    unittest.main()
