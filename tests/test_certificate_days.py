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

    def days(self, *renewals, floor=14, checks=(), **settings):
        """None is a certificate without a number of its own. The checks look at the first certificate."""
        self.write(certificate_days.CERTIFICATES, {**settings, "cert_get_put_certificates": [
            {"name": f"c{number}", "names": [f"c{number}.example.net"], **({} if renewal is None else {"renew_before_days": renewal})}
            for number, renewal in enumerate(renewals)]})
        self.write(certificate_days.DIRECTORY, {"identity_server": {"tls_min_days": floor}})
        self.write(certificate_days.WATCHER, {"watcher": {"name": "w", "checks": [
            {"name": f"k{number}", "type": "tls", "days": value, "server_name": "c0.example.net"} for number, value in enumerate(checks)]}})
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

    def test_the_number_for_the_whole_list_counts_for_a_certificate_without_its_own(self):
        for common in (45, "45"):
            [error] = self.days(20, None, cert_get_put_renew_before_days=common)
            self.assertIn("c1: cert_get_put_renew_before_days 45: more than 30 doesn't fit certificates of 45 days", error)
        self.assertEqual(self.days(20, 20, cert_get_put_renew_before_days=45), [])
        [error] = self.days(None, floor=20, cert_get_put_renew_before_days=20)
        self.assertIn("c0: cert_get_put_renew_before_days 20: must be more than 20", error)

    def test_without_any_number_the_collections_own_counts(self):
        self.assertEqual(self.days(None, floor=20), [])
        [error] = self.days(None, floor=21)
        self.assertIn("c0: no renew_before_days, so the collection's 21: must be more than 21", error)

    def test_the_collections_own_number_is_still_the_same(self):
        defaults = ROOT / "orchestration/ansible/collections/ansible_collections/grumpylab/cert_get_put/roles/common/defaults/main.yml"
        if not defaults.is_file():
            self.skipTest("the collection isn't installed (make certificates-collection)")
        self.assertEqual(yaml.safe_load(defaults.read_text())[certificate_days.COMMON], certificate_days.COLLECTION_DEFAULT)

    def test_a_certificate_from_files_is_not_renewed_here(self):
        self.write(certificate_days.DIRECTORY, {"identity_server": {"tls_min_days": 25}})
        self.write(certificate_days.CERTIFICATES, {"cert_get_put_certificates": [
            {"name": "files", "source": {"type": "files"}}, {"name": "bot", "source": {"type": "certbot"}}]})
        self.assertEqual([error.split(": ")[1] for error in certificate_days.validate(self.tree)], ["bot"])

    def test_a_check_counts_only_for_a_certificate_with_its_name(self):
        def check(server_name, names=("web.example.net",)):
            self.days(20)
            self.write(certificate_days.CERTIFICATES, {"cert_get_put_certificates": [{"name": "c0", "names": list(names), "renew_before_days": 20}]})
            self.write(certificate_days.WATCHER, {"watcher": {"checks": [{"name": "k", "type": "https", "days": 25, "server_name": server_name}]}})
            return len(certificate_days.validate(self.tree))

        self.assertEqual(check("web.example.net"), 1)
        self.assertEqual(check("elsewhere.example.org"), 0)
        self.assertEqual(check("web.example.net", ["*.example.net"]), 1)
        self.assertEqual(check("a.web.example.net", ["*.example.net"]), 0)
        self.assertEqual(check("web.example.net", ["Web.Example.net"]), 1)

    def test_a_part_of_the_wrong_kind_is_named_with_its_file_and_key(self):
        for file, content, said in (
                (certificate_days.DIRECTORY, {"identity_server": ["x"]}, "identity_server must be names with values (a mapping)"),
                (certificate_days.WATCHER, {"watcher": "x"}, "watcher must be names with values (a mapping)"),
                (certificate_days.WATCHER, {"watcher": {"checks": {"a": 1}}}, "checks must be a list"),
                (certificate_days.CERTIFICATES, {"cert_get_put_certificates": {"a": 1}}, "cert_get_put_certificates must be a list")):
            with self.subTest(said=said):
                self.days(20)
                self.write(file, content)
                self.assertEqual(certificate_days.validate(self.tree), [f"{file}: {said}"])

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
