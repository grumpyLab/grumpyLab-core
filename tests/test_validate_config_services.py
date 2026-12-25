"""validate-config: a service with a runtime carries its operational posture (core#39)."""

import importlib.machinery
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import checkout_paths  # noqa: E402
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


class RunbookTests(unittest.TestCase):
    """A runbook field names a document of the core or the configuration (core#419)."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        core, config = Path(folder.name) / "core", Path(folder.name) / "config"
        (core / "docs/runbooks").mkdir(parents=True)
        (core / "docs/runbooks/app.md").write_text("# App\n")
        (config / "docs").mkdir(parents=True)
        (config / "docs/own.md").write_text("# Own\n")
        self.tree = checkout_paths.Tree(core, config)

    def errors(self, relative, data):
        path = self.tree.config / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(data))
        return validate_config.validate_runbooks(self.tree)

    def test_a_document_that_is_there_passes(self):
        for name in ("docs/runbooks/app.md", "docs/runbooks/app.md#a-section", "docs/own.md"):
            self.assertEqual(self.errors("metadata/config/shared/services.yaml", {"services": {"app": {"runbook": name}}}), [])

    def test_anything_else_is_refused(self):
        for value in ("docs/runbooks/gone.md", "docs/../docs/runbooks/app.md", "/etc/hosts", "docs/runbooks", "", None, ["x"]):
            with self.subTest(value=value):
                [error] = self.errors("metadata/config/shared/services.yaml", {"services": {"app": {"runbook": value}}})
                self.assertIn("services.yaml: services.app.runbook", error)

    def test_a_host_is_named_at_any_depth(self):
        [error] = self.errors("hosts/infra/infra-vms.yaml",
                              {"infra_vms": [{"name": "infra01", "observability": {"runbook": "docs/runbooks/gone.md"}}]})
        self.assertIn("infra-vms.yaml: infra01.observability.runbook", error)

    def test_the_test_data_passes(self):
        self.assertEqual(validate_config.validate_runbooks(checkout_paths.Tree(ROOT, ROOT / "tests/config")), [])


if __name__ == "__main__":
    unittest.main()
