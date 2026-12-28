"""make config-check about the containers' files (scripts/pod_layout_config.py), with invented configurations."""

import copy
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import checkout_paths  # noqa: E402
import pod_layout_config  # noqa: E402

SHARES = {"pods": {"server": "nas", "export": "/a"}, "scratch": {"server": "nas", "export": "/b"}}
ENTRY = {"name": "demo", "host": "app01", "uid": 70501, "dns_name": "demo.lab.example.net", "parts": ["config", "data", "export"],
         "local": {"data": {"reason": "cannot-run-from-nas", "proof": "https://example.org/why"}},
         "database": {"part": "data", "copied_with": "sqlite3 .backup"}}
OWN = {"address": "192.0.2.99", "reason": "something-points-to-the-number"}
RECORDS = """demo:
  ttl: 300
  type: CNAME
  value: app01.lab.example.net.
own:
  ttl: 300
  type: A
  value: 192.0.2.99
"""


class PodLayoutConfigTests(unittest.TestCase):
    def setUp(self):
        self.config = Path(self.enterContext(tempfile.TemporaryDirectory())) / "config"
        shutil.copytree(ROOT / "tests/config", self.config)
        zone = self.config / "services/dns/zones/lab.example.net.yaml"
        zone.write_text(zone.read_text() + RECORDS)

    def change(self, name, **values):
        path = self.config / name
        data = yaml.safe_load(path.read_text()) if path.is_file() else {}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump({**data, **values}))

    def result(self, *entries, shares=SHARES, **more):
        self.change(pod_layout_config.SERVICES, podman_pod_services=list(entries), podman_pod_shares=shares, **more)
        return pod_layout_config.validate(checkout_paths.tree(ROOT, self.config))

    def test_a_configuration_without_entries_passes_as_before(self):
        self.assertEqual(pod_layout_config.validate(checkout_paths.tree(ROOT, self.config))[0], [])

    def test_right_entries(self):
        self.assertEqual(self.result(ENTRY)[0], [])
        self.assertEqual(self.result({**ENTRY, "dns_name": "own.lab.example.net", "own_address": OWN})[0], [])

    def test_each_refusal(self):
        for change, why in (
                ({"local": {"data": {"reason": "it is a database"}}}, "a part and its reason"),
                ({"local": {"data": {"reason": "cannot-run-from-nas"}}}, "the proof is missing"),
                ({"local": {"secrets": {"reason": "runs-without-nas"}}, "parts": ["secrets", "data", "export"]}, "have their place"),
                ({"parts": ["cache", "data", "export"]}, "cache_max_gb"),
                ({"parts": ["config", "data"]}, "no export/ for its copy"),
                ({"database": {"part": "data"}}, "copied_with, its own tool"),
                ({"uid": 999}, "70500 to 70999"), ({"uid": 70777}, "belonged to a service that is gone"),
                ({"host": "app09"}, "isn't in the inventory group podman_hosts"),
                ({"dns_name": "nobody.lab.example.net"}, "isn't in a zone"), ({"dns_name": "demo.example.org"}, "isn't in a zone"),
                ({"dns_name": "infra01.lab.example.net"}, "a CNAME to app01"), ({"dns_name": "own.lab.example.net"}, "a CNAME to app01"),
                ({"own_address": OWN}, "an A record with 192.0.2.99"),
                ({"own_address": {"address": "192.0.2.99"}}, "an address and its reason"),
                ({"own_address": {**OWN, "reason": "it is nicer"}}, "an address and its reason"),
                ({"own_address": {**OWN, "address": "nas"}}, "the address isn't one")):
            with self.subTest(change=change):
                errors = self.result({**copy.deepcopy(ENTRY), **change}, podman_pod_numbers_gone=[70777])[0]
                self.assertIn(why, "; ".join(errors))
        self.assertIn("no other service has", "; ".join(self.result(ENTRY, {**ENTRY, "name": "other"})[0]))
        self.assertIn("is a list of entries", "; ".join(self.result("demo")[0]))

    def test_a_network_drive_never_covers_a_local_part(self):
        for mountpoint, refused in (("/local", True), ("/local/pods/demo/data", True), ("/vol/media", False), ("/localstuff", False)):
            with self.subTest(mountpoint=mountpoint):
                self.change(pod_layout_config.MOUNTS, autofs_client_mounts=[{"mountpoint": mountpoint, "server": "nas", "export": "/x"}])
                self.assertEqual(any("network drive" in error for error in self.result(ENTRY)[0]), refused)

    def test_a_setting_that_names_a_place(self):
        self.change(pod_layout_config.CERTIFICATES, cert_get_put_dns_credentials_file="/etc/cert_get_put/credentials")
        errors, notes = self.result(ENTRY)
        self.assertEqual(errors, [])
        self.assertIn("cert_get_put_dns_credentials_file in certificates.yaml names a place itself; it goes with #465", notes)
        self.change(pod_layout_config.CERTIFICATES, cert_get_put_timer_dir="/srv/timer")
        self.assertIn("the layout says where this lies", "; ".join(self.result(ENTRY)[0]))


if __name__ == "__main__":
    unittest.main()
