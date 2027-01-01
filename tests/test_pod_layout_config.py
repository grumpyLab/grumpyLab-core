"""make config-check about the containers' files (scripts/pod_layout_config.py), with invented configurations."""

import copy
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import checkout_paths  # noqa: E402
import pod_layout_config  # noqa: E402

SHARES = {"pods": {"server": "nas", "export": "/a"}, "scratch": {"server": "nas", "export": "/b", "max_gb": 300}}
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
        # Without the tests' own watcher: these tests give their own entries.
        self.inventory = self.config / "metadata/inventory/private/hosts.yml"
        self.with_watcher = self.inventory.read_text()
        data = yaml.safe_load(self.with_watcher)
        for group in ("lab_watcher", "mail_hub", "package_cache"):
            del data["all"]["children"][group]
        self.inventory.write_text(yaml.safe_dump(data))
        self.entries = yaml.safe_load((self.config / pod_layout_config.SERVICES).read_text())["podman_pod_services"]
        self.change(pod_layout_config.SERVICES, podman_pod_services=[])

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

    def test_what_the_moves_may_say_of_a_place(self):
        moves = pod_layout_config.core_moves()
        self.assertEqual(pod_layout_config.rules.move_errors(moves), [])
        self.assertEqual(sorted((service, pair["to"]) for service, move in moves.items() for pair in move["files"] if pair.get("fetched")),
                         [("playbook-runner", "config/config"), ("playbook-runner", "config/core")])  # nothing else can be fetched again
        self.assertEqual([(service, pair["to"]) for service, move in moves.items() for pair in move["files"] if pair.get("used_up")], [("mail-hub", "data")])
        for pair, why in (({"to": "secrets/login", "fetched": True}, "nobody can fetch a secret or a service's data again"), ({"to": "data", "fetched": True}, "nobody can fetch"),
                          ({"to": "secrets/store", "used_up": True}, "only data can be used up"), ({"to": "config/x", "used_up": True}, "only data"), ({"to": "data", "usedup": True}, "unknown usedup"),
                          ({"to": "config/../secrets/x", "fetched": True}, "without .. in it")):
            with self.subTest(pair=pair), mock.patch.object(pod_layout_config, "core_moves", lambda pair=pair: {"demo": {"files": [{"from": "/x", **pair}]}}):
                self.assertIn(why, "; ".join(self.result()[0]))

    def test_the_caches_fit_into_the_disposable_share(self):
        def cached(number, limit):
            return {"name": f"cached{number}", "host": "app01", "uid": 70600 + number, "dns_name": "demo.lab.example.net", "parts": ["cache"], "cache_max_gb": limit}
        self.assertEqual(self.result(cached(1, 200), cached(2, 100))[0], [])
        self.assertIn("the caches of cached1 (200 GB), cached2 (101 GB) may take 301 GB together, and scratch has max_gb 300", self.result(cached(1, 200), cached(2, 101))[0])
        for size in (None, 0, "300", True):
            scratch = {"server": "nas", "export": "/b", **({} if size is None else {"max_gb": size})}
            with self.subTest(size=size):
                self.assertIn("scratch needs max_gb", "; ".join(self.result(cached(1, 1), shares={**SHARES, "scratch": scratch})[0]))
        self.assertIn("each with server and export, and scratch with its size", "; ".join(self.result(ENTRY, shares={**SHARES, "pods": {**SHARES["pods"], "max_gb": 5}})[0]))

    def test_a_network_drive_never_covers_a_local_part(self):
        for mountpoint, refused in (("/local", True), ("/local/pods/demo/data", True), ("/vol/media", False), ("/localstuff", False),
                                    ("/local/", True), ("/", True), ("//local//pods/", True), ("/local/./pods", True), ("/localstuff/", False)):
            with self.subTest(mountpoint=mountpoint):
                self.change(pod_layout_config.MOUNTS, autofs_client_mounts=[{"mountpoint": mountpoint, "server": "nas", "export": "/x"}])
                self.assertEqual(any("network drive" in error for error in self.result(ENTRY)[0]), refused)

    def test_each_secret_has_its_service(self):
        with_secrets = {**ENTRY, "parts": [*ENTRY["parts"], "secrets"]}
        right = {"key": "TOKEN", "service": "demo", "filename": "token"}
        self.assertEqual(self.result(with_secrets, podman_bitwarden_secrets_entries=[right, {**right, "filename": "demo.env"}])[0], [])
        for entries, why in (([{"key": "TOKEN", "filename": "token"}], "service is missing"), ([{**right, "service": "other"}], "other is no service"),
                             ([right, {**right, "key": "TWO"}], "has a file token already"), ("x", "is a list, each with key, service and filename")):
            self.assertIn(why, "; ".join(self.result(with_secrets, podman_bitwarden_secrets_entries=entries)[0]))
        self.assertIn("demo has no secrets in its parts", "; ".join(self.result(ENTRY, podman_bitwarden_secrets_entries=[right])[0]))

    def test_other_base_folders(self):
        folders = {"local": "/srv/lab/pods"}
        self.assertEqual(self.result(ENTRY, podman_pod_folders=folders)[0], [])
        self.assertIn("/etc is the system's own", "; ".join(self.result(ENTRY, podman_pod_folders={"local": "/etc/pods"})[0]))
        # What the other checks refuse follows them.
        for mountpoint, refused in (("/srv/lab", True), ("/srv/lab/pods/demo", True), ("/local/pods", False)):
            self.change(pod_layout_config.MOUNTS, autofs_client_mounts=[{"mountpoint": mountpoint, "server": "nas", "export": "/x"}])
            self.assertEqual(any("network drive" in error for error in self.result(ENTRY, podman_pod_folders=folders)[0]), refused, mountpoint)
        self.change(pod_layout_config.MOUNTS, autofs_client_mounts=[])
        for value, refused in (("/srv/lab/pods/cert-get-put/secrets/route53.ini", False), ("/local/pods/cert-get-put/secrets/route53.ini", True)):
            self.change(pod_layout_config.CERTIFICATES, cert_get_put_dns_environment_file=value)
            self.assertEqual(any("the certificate job's files are in" in error for error in self.result(ENTRY, podman_pod_folders=folders)[0]), refused, value)

    def test_how_often_a_host_tries_again(self):
        self.assertEqual(self.result(ENTRY, podman_pod_try_again_seconds=300)[0], [])
        self.assertIn("podman_pod_try_again_seconds is a whole number from 60 to 3600", "; ".join(self.result(ENTRY, podman_pod_try_again_seconds=5)[0]))

    def test_no_base_folder_is_among_homes(self):
        def named(local):
            return [error for error in self.result(ENTRY, podman_pod_folders={"local": local})[0] if "has homes in" in error]
        self.change("metadata/config/shared/defaults/agent-access.yaml", agent_access_home_base="/local/home")
        for local, refused in (("/local/home", True), ("/local/home/pods", True), ("/local/homes", False), ("/local/pods", False), ("/srv/people/pods", False)):
            self.assertEqual(bool(named(local)), refused, local)
        # What a configuration sets, in either form of a list, for all or for one host.
        self.change("metadata/config/shared/defaults/agent-access.yaml", agent_access_home_base="/srv/people/")
        (self.config / "metadata/inventory/private/host_vars").mkdir(parents=True, exist_ok=True)
        (self.config / "metadata/inventory/private/host_vars/app02.yml").write_text(
            "# home: /srv/comment/one\nlocal_users_accounts:\n  - {name: one, home: '/data/one/files'}\n  - name: two\n    home: /\n")
        self.assertEqual(named("/srv/people/pods"), ["podman_pod_folders: local is /srv/people/pods, and agent_access_home_base has homes in /srv/people"])
        for local, refused in (("/data/one", True), ("/data/two", False), ("/srv/comment", False), ("/srv/pods", False)):
            self.assertEqual(bool(named(local)), refused, local)

    def test_the_folders_that_hold_homes(self):
        self.assertEqual(self.result(ENTRY, podman_home_folders=["/home", "/srv/people/"])[0], [])
        for wrong in ("/srv/people", ["srv/people"], ["/srv/a b"], ["/srv/../etc"], [5], {"a": "/x"}):
            self.assertIn("podman_home_folders is a list of folders that hold homes", "; ".join(self.result(ENTRY, podman_home_folders=wrong)[0]), wrong)
        self.assertIn("podman_pod_folders: local is /srv/people/pods, and podman_home_folders has homes in /srv/people",
                      self.result(ENTRY, podman_home_folders=["/srv/people/"], podman_pod_folders={"local": "/srv/people/pods"})[0])

    def test_no_host_or_group_has_base_folders_or_an_interval_of_its_own(self):
        for name, setting in (("metadata/inventory/private/host_vars/app01.yml", "podman_pod_folders"), ("metadata/config/shared/defaults/podman.yaml", "podman_pod_folders"),
                              ("metadata/inventory/private/group_vars/podman_hosts.yml", "pod_layout_folders"), ("metadata/inventory/private/host_vars/app01.yml", "podman_home_folders"),
                              ("metadata/inventory/private/host_vars/app01.yml", "podman_pod_try_again_seconds"), ("metadata/config/shared/defaults/podman.yaml", "pod_layout_try_again_seconds")):
            with self.subTest(name=name, setting=setting):
                path = self.config / name
                before = path.read_text() if path.is_file() else None
                self.change(name, **{setting: {"local": "/srv/x/y"}})
                self.assertIn(f"{setting.replace('pod_layout', 'podman_pod')} is set once for all Podman hosts, in {pod_layout_config.SERVICES}, and not in {name}", "; ".join(self.result(ENTRY)[0]))
                path.write_text(before) if before is not None else path.unlink()

    def test_a_setting_that_names_a_place(self):
        self.assertEqual(self.result(ENTRY), ([], []))
        with mock.patch.object(pod_layout_config, "OLD_SETTINGS", ((pod_layout_config.CERTIFICATES, ("some_folder",), "#1"),)):
            self.change(pod_layout_config.CERTIFICATES, some_folder="/srv/x")
            self.assertEqual(self.result(ENTRY), ([], ["some_folder in certificates.yaml names a place itself; it goes with #1"]))
        for name in ("podman_runtime_env_dir", "podman_runtime_secret_dir", "podman_bitwarden_secrets_dir"):
            self.change(pod_layout_config.DEFAULTS, **{name: "/etc/grumpylab/podman/x"})
            self.assertIn(f"{name} in podman.yaml: the layout says where this lies", "; ".join(self.result(ENTRY)[0]))
            self.change(pod_layout_config.DEFAULTS, **{name: None})
        for name in ("cert_get_put_state_dir", "cert_get_put_timer_dir"):
            self.change(pod_layout_config.CERTIFICATES, **{name: "/srv/x"})
            self.assertIn(f"{name} in certificates.yaml: the layout says where this lies", "; ".join(self.result(ENTRY)[0]))
            self.change(pod_layout_config.CERTIFICATES, **{name: None})
        for value, refused in (("/etc/cert_get_put/credentials", True), ("/local/pods/cert-get-put/secrets/route53.ini", False), ("/local/pods/cert-get-put/secrets/../x", True)):
            self.change(pod_layout_config.CERTIFICATES, cert_get_put_dns_environment_file=value)
            self.assertEqual(any("the certificate job's files are in" in error for error in self.result(ENTRY)[0]), refused, value)

    def test_the_get_host_and_the_jobs_entry_are_one_host(self):
        job = {"name": "cert-get-put", "host": "app01", "runs_as_root": "certbot's image", "started_by": "timer", "makes_secrets": "it makes the keys", "parts": ["config", "secrets"]}
        inventory = self.config / "metadata/inventory/private/hosts.yml"
        data = yaml.safe_load(inventory.read_text())
        self.assertIn("isn't", "; ".join(self.result({**job, "host": "app09"})[0]))
        self.assertIn("cert_get has none", "; ".join(self.result(job)[0]))
        data["all"]["children"]["cert_get"] = {"hosts": {"app01": None}}
        inventory.write_text(yaml.safe_dump(data))
        self.assertEqual(self.result(job, shares={})[0], [])
        self.assertIn("needs the entry cert-get-put", "; ".join(self.result(ENTRY)[0]))
        for change in ({"started_by": None}, {"makes_secrets": None}, {"parts": ["secrets"]}):
            wrong = {key: value for key, value in {**job, **change}.items() if value}
            self.assertIn("it runs_as_root, is started_by timer", "; ".join(self.result(wrong)[0]))


    def test_each_own_services_host_and_its_entry_are_one_host(self):
        self.inventory.write_text(self.with_watcher)
        self.assertEqual(self.result(*self.entries)[0], [])
        self.assertEqual({error.split(":")[0] for error in self.result(*self.entries, shares={})[0]}, {"service package-cache"})  # the others are local
        both = "; ".join(self.result(ENTRY)[0])
        for name in ("lab-watcher", "mail-hub", "package-cache"):
            self.assertIn(f"needs the entry {name}", both)
        entries = copy.deepcopy(self.entries)
        entries[2]["dns_name"] = "watcher.lab.example.net"
        self.assertIn("service package-cache: its dns_name is watcher.lab.example.net, and the hosts ask packages.lab.example.net (name in package-cache.yaml)", self.result(*entries)[0])
        for number, group in enumerate(("lab_watcher", "mail_hub", "package_cache")):
            for change in ({"parts": ["config", "tmp"], "tmp_max_gb": 1, "database": None}, {"local": {"data": {"reason": "runs-without-nas"}}}, {"unit": "another"},
                           {"parts": ["config", "cache"], "cache_max_gb": 1, "local": None, "database": None} if group == "lab_watcher" else {"parts": ["config", "secrets", "data", "export"], "database": {"part": "data", "copied_with": "x"}}):
                entries = copy.deepcopy(self.entries)
                entries[number] = {key: value for key, value in {**entries[number], **change}.items() if value}
                self.assertIn(f"service {entries[number]['name']}: it has the parts", "; ".join(self.result(*entries)[0]), change)
            data = yaml.safe_load(self.with_watcher)
            data["all"]["children"][group] = {"hosts": {"infra01": None}}
            self.inventory.write_text(yaml.safe_dump(data))
            self.assertIn(f"its host is app01, and the inventory group {group} has infra01", "; ".join(self.result(*self.entries)[0]))


if __name__ == "__main__":
    unittest.main()
