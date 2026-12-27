"""The days around a certificate's renewal fit together (scripts/certificate_days.py). Invented numbers."""

from pathlib import Path
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import certificate_days  # noqa: E402
import config_check  # noqa: E402


class CertificateDaysTests(unittest.TestCase):
    def setUp(self):
        self.tree = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def write(self, name, data):
        path = self.tree / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(data))

    def days(self, *renewals, floor=14, checks=()):
        self.write(certificate_days.CERTIFICATES, {"cert_get_put_certificates": [
            {"name": f"c{number}", "renew_before_days": renewal} for number, renewal in enumerate(renewals)]})
        self.write(certificate_days.DIRECTORY, {"identity_server": {"tls_min_days": floor}})
        self.write(certificate_days.WATCHER, {"watcher": {"name": "w", "checks": [
            {"name": f"k{number}", "type": "tls", "days": value} for number, value in enumerate(checks)]}})
        return certificate_days.validate(self.tree)

    def test_the_numbers_in_use_pass(self):
        self.assertEqual(self.days(20, 20, checks=[14, 5]), [])
        self.assertEqual(self.days(30), [])

    def test_a_window_that_a_certificate_of_45_days_never_leaves_is_refused(self):
        for renewal in (31, 45, 90):
            [error] = self.days(renewal)
            self.assertIn(f"c0: renew_before_days {renewal}: more than 30 doesn't fit certificates of 45 days", error)

    def test_a_warning_before_the_renewal_is_refused(self):
        [error] = self.days(25, floor=25)
        self.assertIn("must be more than 25 (metadata/config/private/ldap/directory.yaml: tls_min_days)", error)
        [error] = self.days(20, checks=[3, 20])
        self.assertIn("must be more than 20 (metadata/config/private/watcher.yaml: days of the check k1)", error)
        errors = self.days(20, 14)  # the directory's floor and the watcher's own number, for the second one only
        self.assertEqual([error.split(": ")[1] for error in errors], ["c1", "c1"])

    def test_without_a_list_a_directory_or_a_watcher_there_is_nothing_to_compare(self):
        self.assertEqual(certificate_days.validate(self.tree), [])
        self.write(certificate_days.WATCHER, {"watcher": {"checks": None}})
        self.write(certificate_days.CERTIFICATES, {"cert_get_put_certificates": [{"name": "a", "renew_before_days": "20"}, "x"]})
        self.assertEqual(certificate_days.validate(self.tree), [])

    def test_config_check_asks_it(self):
        self.days(45)
        self.assertTrue([error for error in config_check.check(self.tree, []) if "renew_before_days 45" in error])


if __name__ == "__main__":
    unittest.main()
