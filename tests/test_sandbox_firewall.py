"""The sandbox's test firewall (grumpyLab-core#31): the order of a build and of a test, with fakes."""

from __future__ import annotations

import base64
import bz2
import contextlib
import datetime as dt
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
from urllib import parse
from urllib.error import URLError

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import cloud_images as ci  # noqa: E402
import sandbox_firewall as fw  # noqa: E402
from sandbox_vms import Guest, SandboxError  # noqa: E402

_loader = importlib.machinery.SourceFileLoader("sandbox_cli", str(ROOT / "scripts/sandbox"))
cli = importlib.util.module_from_spec(importlib.util.spec_from_loader("sandbox_cli", _loader))
_loader.exec_module(cli)

NOW = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)
OLD = {"vmid": 9040, "name": fw.TEMPLATE_NAME, "template": 1, "tags": f"{fw.TEMPLATE_TAG};built-202512010000"}


class SlotTests(unittest.TestCase):
    def test_no_image_of_the_catalog_can_take_the_templates_slot(self):
        """The catalog's check refuses an image in a reserved slot, so neither side moves without the other."""
        catalog = yaml.safe_load((ROOT / "metadata/virtual-machines/images/cloud-images.yaml").read_text())
        self.assertIn(fw.TEMPLATE_SLOT, catalog["reserved_slots"])
        self.assertIn("firewall", catalog["reserved_slots"][fw.TEMPLATE_SLOT])
        self.assertNotIn(fw.TEMPLATE_SLOT, [image["vmid_slot"] for image in catalog["images"]])


class FakeApi:
    def __init__(self, vms=(), bridges=("vmbr10", "vmbr11"), fail=""):
        self.vms = {vm["vmid"]: dict(vm) for vm in vms}
        self.bridges, self.fail = bridges, fail
        self.calls: list[tuple] = []

    def digest(self, vmid):
        return str(sorted(self.vms.get(vmid, {}).items()))

    def get(self, path, params=None):
        if path.endswith("/config"):
            vmid = int(path.split("/")[-2])
            return {**self.vms.get(vmid, {}), "digest": self.digest(vmid)}
        if path.endswith("/qemu"):
            return list(self.vms.values())
        return [{"iface": name, "type": "bridge"} for name in self.bridges]

    def call(self, method, node, path, data=None, timeout=None):
        self.calls.append((method, path.split("/qemu")[1], data or {}))
        parts = path.split("/qemu")[1].strip("/").split("/")
        if self.fail and self.fail in path:
            raise SandboxError("no space")
        if "digest" in (data or {}) and data["digest"] != self.digest(int(parts[0])):
            raise SandboxError("checksum mismatch")
        if method == "POST" and parts == [""]:
            self.vms[data["vmid"]] = {"vmid": data["vmid"], "name": data["name"], "status": "stopped"}
        elif method == "POST" and parts[-1] == "clone":
            tags = self.vms.get(int(parts[0]), {}).get("tags")
            self.vms[data["newid"]] = {"vmid": data["newid"], "name": data["name"], "tags": tags}
        elif method == "POST" and parts[-1] == "config" and "tags" in data:
            self.vms[int(parts[0])]["tags"] = data["tags"]
        elif method == "POST" and parts[-1] == "template":
            self.vms[int(parts[0])]["template"] = 1
        elif method == "DELETE":
            del self.vms[int(parts[0])]


class FakeService:
    node = "testbed01"
    vmids = range(6000, 7000)
    inner = {"test_bridge": "vmbr11", "storage": "local", "pool": "sandbox", "nat": {"bridge": "vmbr10"}}
    target = SimpleNamespace(vmid_block=SimpleNamespace(start=9000, end=9099), template_pool="templates")

    def __init__(self, api):
        self.api = api
        self.time = NOW
        self.quota: list[int] = []

    def now(self):
        return self.time

    def reap_expired(self):
        for vmid, vm in list(self.api.vms.items()):
            if "expired" in ci.parse_tags(vm.get("tags")):
                del self.api.vms[vmid]

    def guests(self):
        found = []
        for vm in self.api.vms.values():
            tags = ci.parse_tags(vm.get("tags"))
            if "sandbox" in tags:
                found.append(Guest(vm["vmid"], vm["name"], vm.get("status", "stopped"), tags, 3072, 8))
        return found

    def _check_quota(self, guests, memory, disk):
        self.quota.append(memory)

    def guest(self, vmid):
        return next(g for g in self.guests() if g.vmid == vmid)

    def _clone(self, source, name, expires, claim=None, timeout=1800):
        vmid = next(n for n in range(6000, 7000) if n not in self.api.vms)
        claim(vmid)
        self.api.vms[vmid] = {"vmid": vmid, "name": name, "status": "stopped", "tags": fw.TEMPLATE_TAG}
        return vmid

    def destroy(self, vmid, force=False, expect=None):
        if "sandbox" not in ci.parse_tags(self.api.vms[vmid].get("tags")):
            raise SandboxError(f"no sandbox guest with VMID {vmid}")
        self.api.calls.append(("DELETE", f"/{vmid}", {}))
        del self.api.vms[vmid]


class FakeDriver:
    def __init__(self, root: Path, api: FakeApi, fail: str = "", during=None):
        self.root, self.api, self.fail, self.during = root, api, fail, during
        self.on_create = self.on_host = None
        self.timeouts: list[float] = []
        self.calls: list[tuple] = []

    def create(self, name, extra, claim, ttl_hours):
        self.ttl = ttl_hours
        self.calls.append(("create", name, extra))
        if self.fail == "create":
            raise SandboxError("the client did not start")
        vmid = next(n for n in range(6001, 7000) if n not in self.api.vms)
        claim(vmid)
        tags = {"sandbox", fw.expiry_tag(NOW + dt.timedelta(hours=ttl_hours)), "owner-wt"}
        self.api.vms[vmid] = {"vmid": vmid, "name": f"sbx-{name}", "status": "running", "tags": ci.tags_value(tags)}
        if self.on_create:
            self.on_create()
        return Guest(vmid, f"sbx-{name}", "running", tags, 2048, 20)

    def wait(self, guest, timeout):
        self.calls.append(("wait", guest.name))
        if self.fail == "wait":
            raise SandboxError("the client did not answer")

    def removed(self):
        self.calls.append(("removed",))

    def script(self, guest, script, arguments, timeout):
        self.calls.append(("script", arguments, script))
        self.timeouts.append(timeout)
        if self.during:
            self.during()
        return 1 if self.fail in ("script", script) else 0

    def push(self, guest, source, remote, timeout):
        return 0

    def pull(self, guest, remote, timeout):
        path = self.root / "pulled.json"
        path.write_text('{"new": true}')
        return path

    def host(self, script, arguments, timeout):
        self.calls.append(("host", arguments))
        if self.on_host:
            self.on_host()
        return 1 if self.fail == "host" else 0


class FirewallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def firewall(self, api=None, fail="", during=None):
        api = api or FakeApi()
        driver = FakeDriver(self.root, api, fail, during)
        image = fw.load_image()
        return fw.Firewall(FakeService(api), driver, self.root, image, log=lambda _: None), api, driver

    def credentials(self, expires=None):
        path = self.root / fw.CREDENTIALS
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"expires": expires}))

    def test_the_image_is_pinned_and_fetched_over_https(self):
        image = fw.load_image()
        self.assertRegex(image["sha256"], r"^[0-9a-f]{64}$")
        for name in ("url", "signature_url"):
            self.assertEqual(parse.urlparse(image[name]).scheme, "https")
            self.assertIn(image["version"], image[name])

    def test_the_host_script_checks_the_cache_at_every_use(self):
        """The script runs here with stand-ins for curl and bunzip2."""
        source, cache, target = (self.root / n for n in ("source.bz2", "cache/image.bz2", "import/image.raw"))
        source.write_bytes(bz2.compress(b"disk"))
        sha = subprocess.run(["sha256sum", str(source)], capture_output=True, text=True, check=True).stdout.split()[0]
        key, public, signature = (self.root / n for n in ("key.pem", "key.pub", "image.sig"))

        def openssl(*args):
            return subprocess.run(["openssl", *map(str, args)], capture_output=True, check=True).stdout

        openssl("genpkey", "-algorithm", "RSA", "-out", key)
        openssl("pkey", "-in", key, "-pubout", "-out", public)
        (self.root / "disk").write_bytes(b"disk")
        openssl("dgst", "-sha256", "-sign", key, "-out", self.root / "sig.bin", self.root / "disk")
        signature.write_bytes(openssl("base64", "-in", self.root / "sig.bin"))
        curl = self.root / "bin/curl"
        curl.parent.mkdir()
        curl.write_text('#!/bin/sh\nwhile [ "$1" != --output ]; do shift; done\n'
                        f'case "$3" in *.sig) cp "{signature}" "$2";; *) cp "{source}" "$2";; esac\n')
        curl.chmod(0o755)
        bunzip2 = curl.parent / "bunzip2"  # the toolbox has none; the sandbox host does
        bunzip2.write_text(f'#!/bin/sh\nexec "{sys.executable}" -c "import bz2,sys;'
                           'sys.stdout.buffer.write(bz2.decompress(open(sys.argv[1],\'rb\').read()))" "$2"\n')
        bunzip2.chmod(0o755)
        env = {**os.environ, "PATH": f"{curl.parent}:{os.environ['PATH']}"}

        def run(digest):
            return subprocess.run(["bash", "-s", "--", "https://x.example/i", digest, str(target), str(cache),
                                   "https://x.example/i.sig", base64.b64encode(public.read_bytes()).decode()],
                                  input=fw.FETCH_IMAGE, text=True, capture_output=True, env=env, check=False)

        self.assertEqual(run(sha).returncode, 0)
        self.assertEqual(target.read_bytes(), b"disk")
        cache.write_bytes(b"spoiled")  # not the pinned image any more: fetched again
        self.assertEqual(run(sha).returncode, 0)
        self.assertEqual(cache.read_bytes(), source.read_bytes())
        self.assertNotEqual(run("0" * 64).returncode, 0)
        signature.write_bytes(openssl("base64", "-in", self.root / "disk"))  # not the project's signature
        target.unlink()
        self.assertNotEqual(run(sha).returncode, 0)
        self.assertFalse(target.exists())
        openssl("genpkey", "-algorithm", "RSA", "-out", self.root / "other.pem")
        openssl("dgst", "-sha256", "-sign", self.root / "other.pem", "-out", self.root / "other.bin", self.root / "disk")
        signature.write_bytes(openssl("base64", "-in", self.root / "other.bin"))  # another key
        self.assertNotEqual(run(sha).returncode, 0)
        signature.unlink()  # no signature to fetch
        self.assertNotEqual(run(sha).returncode, 0)
        self.assertFalse(target.exists())

    def test_build_keeps_the_wan_unplugged_until_the_seed_is_done(self):
        firewall, api, driver = self.firewall()
        self.assertEqual(firewall.build("wt"), 9040)
        created = next(data for method, path, data in api.calls if method == "POST" and path == "")
        self.assertEqual(created["net0"], "virtio,bridge=vmbr11")  # the image's LAN
        self.assertEqual(created["net1"], "virtio,bridge=vmbr10,link_down=1")
        paths = [path for _, path, _ in api.calls]
        self.assertLess(paths.index("/6000/config"), paths.index("/6000/status/start"))
        plugged = next(i for i, (_, _, data) in enumerate(api.calls) if data.get("net1") == "virtio,bridge=vmbr10")
        self.assertGreater(plugged, paths.index("/6000/status/shutdown"))
        self.assertEqual(firewall.service.quota, [3072])
        self.assertEqual(sorted(api.vms), [9040])
        self.assertEqual(driver.calls[-1], ("removed",))
        self.assertEqual((self.root / fw.CREDENTIALS).stat().st_mode & 0o777, 0o600)

    def test_the_build_guest_expires_and_is_one_gc_sees(self):
        firewall, api, _ = self.firewall()
        firewall.build("wt")
        tags = ci.parse_tags(next(data for _, path, data in api.calls if path == "/6000/config")["tags"])
        self.assertIn("sandbox", tags)
        self.assertIn("expires-20260101t0300z", tags)

    def test_replace_removes_the_old_template_only_after_the_new_one(self):
        firewall, api, _ = self.firewall(FakeApi([OLD]))
        self.assertEqual(firewall.build("wt", replace=True), 9041)
        self.assertEqual(sorted(api.vms), [9041])

    def test_a_failed_build_keeps_the_old_template_and_its_credentials(self):
        for fail, where in (("create", ""), ("wait", ""), ("script", ""), ("", "/resize"), ("", "/clone"), ("", "/template")):
            with self.subTest(fail=fail or where):
                self.credentials(expires=1)
                before = (self.root / fw.CREDENTIALS).read_text()
                firewall, api, driver = self.firewall(FakeApi([OLD], fail=where), fail=fail)
                with self.assertRaises(SandboxError):
                    firewall.build("wt", replace=True)
                self.assertEqual(sorted(api.vms), [9040])
                self.assertEqual((self.root / fw.CREDENTIALS).read_text(), before)

    def test_every_way_out_of_a_build_removes_the_guest(self):
        ends = {"Ctrl-C": lambda: signal.raise_signal(signal.SIGINT),
                "a request to end": lambda: signal.raise_signal(signal.SIGTERM),
                "an exit": lambda: sys.exit(3)}
        for name, end in ends.items():
            with self.subTest(name):
                firewall, api, driver = self.firewall(during=end)
                with self.assertRaises((KeyboardInterrupt, SystemExit)):
                    firewall.build("wt")
                self.assertEqual(api.vms, {})

    def test_no_firewall_starts_beside_a_guest_on_its_network(self):
        web = {"vmid": 6100, "name": "sbx-web", "status": "stopped", "tags": "sandbox;owner-other",
               "net1": "virtio=02:00:00:00:00:01,bridge=vmbr11"}
        firewall, api, driver = self.firewall(FakeApi([web]))
        with self.assertRaisesRegex(SandboxError, r"sbx-web \(6100\) of other is on the isolated test network"):
            firewall.build("wt")
        self.assertEqual(driver.calls, [])
        firewall, api, driver = self.firewall()  # the guest comes while the run's client is being created
        driver.on_create = lambda: api.vms.update({6100: web})
        with self.assertRaisesRegex(SandboxError, "is on the isolated test network"):
            firewall.build("wt")
        self.assertEqual(sorted(api.vms), [6100])

    OWN = "sbx-fw-build-aaaaaa"

    def unfinished(self, record=6000, name=OWN, **vm):
        """What a killed build leaves behind: the record, and a VM without tags."""
        path = self.root / fw.RECORDS / "build.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"vmid": record, "name": self.OWN}))
        return {"vmid": 6000, "name": name, "status": "stopped", **vm}

    def test_the_next_build_removes_an_untagged_guest_of_its_own(self):
        firewall, api, _ = self.firewall(FakeApi([self.unfinished()]))
        firewall.build("wt")
        self.assertEqual(sorted(api.vms), [9040])
        self.assertFalse((self.root / fw.RECORDS / "build.json").exists())

    def test_a_guest_that_is_not_provably_this_runs_is_left(self):
        cases = {"another number": {"record": 6005}, "another mark": {"name": "sbx-fw-build-bbbbbb"},
                 "running": {"status": "running"}, "another owner": {"tags": "sandbox;owner-other"},
                 "no owner": {"tags": "sandbox"},
                 "tagged, so gc knows it": {"tags": "sandbox;owner-wt"}}
        for case, changes in cases.items():
            with self.subTest(case):
                firewall, api, driver = self.firewall(FakeApi([self.unfinished(**changes)]))
                with self.assertRaisesRegex(SandboxError, r"\(6000\) exists"):
                    firewall.build("wt")
                self.assertEqual(sorted(api.vms), [6000])
                self.assertNotIn("host", [c[0] for c in driver.calls])

    def test_a_cleanup_leaves_the_guest_of_another_run(self):
        firewall, api, _ = self.firewall()
        other = {"vmid": 6500, "name": "sbx-fw-build-bbbbbb", "status": "stopped"}

        def arrive():
            api.vms[6500] = other
            api.vms[6000] = {**api.vms[6000], "status": "running", "tags": "sandbox;owner-other"}

        firewall.driver.during = arrive
        firewall.driver.fail = "script"
        with self.assertRaises(SandboxError):
            firewall.build("wt")
        self.assertEqual(sorted(api.vms), [6000, 6500])

    def test_an_unreadable_record_names_no_guest(self):
        path = self.root / fw.RECORDS / "build.json"
        path.parent.mkdir(parents=True)
        path.write_text("{half")
        firewall, api, _ = self.firewall()
        firewall.build("wt")
        self.assertEqual(sorted(api.vms), [9040])

    def test_an_end_before_the_tags_removes_the_guest(self):
        firewall, api, _ = self.firewall()
        real = api.call

        def call(method, node, path, data=None, timeout=None):
            if path.endswith("/6000/config"):
                raise KeyboardInterrupt
            real(method, node, path, data, timeout)

        api.call = call
        with self.assertRaises(KeyboardInterrupt):
            firewall.build("wt")
        self.assertEqual(api.vms, {})

    def test_the_cleanup_waits_for_a_locked_guest_and_says_so(self):
        firewall, api, _ = self.firewall()
        real = api.call
        waits, said, names = [], [], []

        def call(method, node, path, data=None, timeout=None):
            real(method, node, path, data, timeout)
            if method == "POST" and path.endswith("/qemu"):
                names.append(data["name"])
                api.vms[6000] = {"vmid": 6000, "lock": "create", "status": "stopped"}  # no name yet
                raise KeyboardInterrupt

        def finish(seconds):
            waits.append(seconds)
            api.vms[6000] = {"vmid": 6000, "name": names[0], "status": "stopped"}

        api.call, firewall.sleep, firewall.log = call, finish, said.append
        with self.assertRaises(KeyboardInterrupt):
            firewall.build("wt")
        self.assertEqual((waits, api.vms), ([10], {}))
        self.assertIn("locks VM 6000", " ".join(said))

    def test_the_client_goes_even_when_the_network_fails_once(self):
        for failure in (URLError("away"), TimeoutError(), ConnectionResetError(), KeyError("gone")):
            with self.subTest(type(failure).__name__):
                firewall, api, driver = self.firewall(fail="script")
                real = api.get

                def broken():
                    def get(path, params=None):
                        api.get = real
                        raise failure
                    api.get = get

                driver.during = broken
                with self.assertRaisesRegex(SandboxError, "seeding"):
                    firewall.build("wt")
                self.assertNotIn(6001, api.vms)

    def second_run(self, api, command):
        """What another run does on the same host while the first is at work."""
        firewall, _, driver = self.firewall(api)
        before = sorted(api.vms)
        with self.assertRaisesRegex(SandboxError, "a firewall run is going"):
            firewall.build("wt", replace=True) if command == "build" else firewall.test("wt")
        self.assertEqual((sorted(api.vms), driver.calls), (before, []))

    def test_one_firewall_run_at_a_time(self):
        for first, hook, second in (("test", "during", "build"), ("build", "during", "test"),
                                    ("build", "on_host", "build")):
            with self.subTest(f"a {second} during a {first}"):
                self.credentials()
                api = FakeApi([OLD])
                firewall, _, driver = self.firewall(api)
                setattr(driver, hook, lambda: self.second_run(api, second))
                firewall.build("wt", replace=True) if first == "build" else firewall.test("wt")
                self.assertEqual(len(api.vms), 1)

    def test_a_run_that_started_at_the_same_time_is_seen_once_ours_exists(self):
        firewall, api, driver = self.firewall()
        other = {"vmid": 6500, "name": "sbx-fw-client", "status": "running", "tags": "sandbox;owner-wt"}
        driver.on_create = lambda: api.vms.update({6500: other})
        with self.assertRaisesRegex(SandboxError, "a firewall run is going"):
            firewall.build("wt")
        self.assertEqual(sorted(api.vms), [6500])  # only our own client went
        self.assertEqual([c[0] for c in driver.calls], ["create", "removed"])

    def stopped_at_the_seed(self, change):
        """A build in which `change` happens while the firewall is being seeded."""
        firewall, api, driver = self.firewall(FakeApi([OLD]))
        made = []

        def during():
            made.append(len(api.calls))
            change(firewall, api)

        driver.during = during
        return firewall, api, driver, made

    def test_a_run_that_wakes_after_its_end_changes_nothing_more(self):
        def sleep(firewall, api):
            firewall.service.time = NOW + dt.timedelta(hours=fw.RUN_HOURS)

        firewall, api, driver, made = self.stopped_at_the_seed(sleep)
        with self.assertRaisesRegex(SandboxError, "time is over"):
            firewall.build("wt", replace=True)
        after = [(method, path) for method, path, _ in api.calls[made[0]:]]
        self.assertEqual(after, [("DELETE", "/6000"), ("DELETE", "/6001")])  # its own guests only
        self.assertEqual(sorted(api.vms), [9040])

    def test_a_number_that_is_now_another_runs_is_not_touched(self):
        theirs = {"vmid": 6000, "name": "sbx-fw-build-bbbbbb", "status": "running", "tags": "sandbox;owner-wt"}
        client = {"vmid": 6001, "name": "sbx-fw-client", "status": "running",
                  "tags": "sandbox;expires-20260101t0600z;owner-wt"}
        for case, vm in (("the firewall", theirs), ("the client", client)):
            with self.subTest(case):
                firewall, api, _, made = self.stopped_at_the_seed(lambda _, api, vm=vm: api.vms.update({vm["vmid"]: vm}))
                with self.assertRaisesRegex(SandboxError, "no longer"):
                    firewall.build("wt", replace=True)
                self.assertNotIn(f"/{vm['vmid']}", [path.rsplit("/status", 1)[0].rsplit("/config", 1)[0]
                                                    for _, path, _ in api.calls[made[0]:]])
                self.assertIn(vm["vmid"], api.vms)
                self.assertIn(9040, api.vms)  # the old template stays

    def test_the_wan_call_is_refused_if_the_guest_changed_since_it_was_read(self):
        firewall, api, _ = self.firewall()
        real = api.call

        def call(method, node, path, data=None, timeout=None):
            if "digest" in (data or {}):  # the computer slept: the number is another run's guest
                api.vms[6000] = {"vmid": 6000, "name": "sbx-fw-build-bbbbbb", "status": "running"}
            real(method, node, path, data, timeout)

        api.call = call
        with self.assertRaisesRegex(SandboxError, "checksum"):
            firewall.build("wt")
        self.assertEqual(api.vms[6000]["name"], "sbx-fw-build-bbbbbb")
        self.assertNotIn(9040, api.vms)

    def test_the_wan_stays_unplugged_when_the_number_has_another_name(self):
        firewall, api, _ = self.firewall()
        real = api.get

        def get(path, params=None):
            if path.endswith("/config"):
                return {"name": "sbx-fw-build-bbbbbb", "digest": "d"}
            return real(path, params)

        api.get = get
        with self.assertRaisesRegex(SandboxError, "WAN stays unplugged"):
            firewall.build("wt")
        self.assertFalse([data for _, _, data in api.calls if "digest" in data])

    def test_the_wan_stays_unplugged_without_a_digest(self):
        firewall, api, _ = self.firewall()
        real = api.get

        def get(path, params=None):
            answer = real(path, params)
            if path.endswith("/config"):
                del answer["digest"]
            return answer

        api.get = get
        with self.assertRaisesRegex(SandboxError, "WAN stays unplugged"):
            firewall.build("wt")

    def test_a_copy_without_tags_of_its_own_yet_is_removed(self):
        firewall, api, _ = self.firewall(FakeApi(fail="/9040/config"))
        with self.assertRaises(SandboxError):
            firewall.build("wt")
        self.assertEqual(api.vms, {})

    def test_a_copys_number_with_another_name_is_left(self):
        firewall, api, _ = self.firewall(FakeApi(fail="/9040/template"))
        real = api.call

        def call(method, node, path, data=None, timeout=None):
            if path.endswith("/9040/template"):
                api.vms[9040] = {**api.vms[9040], "name": "someone-elses"}  # the same tags
            real(method, node, path, data, timeout)

        api.call = call
        with self.assertRaises(SandboxError):
            firewall.build("wt")
        self.assertEqual(sorted(api.vms), [9040])

    def test_a_half_made_copy_is_removed_only_while_it_is_this_runs(self):
        newer = {"vmid": 9040, "name": fw.TEMPLATE_NAME, "template": 1,
                 "tags": f"{fw.TEMPLATE_TAG};ver-x;built-209912312359"}
        for case, replaced in (("another build's template", True), ("its own copy", False)):
            with self.subTest(case):
                firewall, api, _ = self.firewall(FakeApi(fail="/9040/template"))
                real = api.call

                def call(method, node, path, data=None, timeout=None, real=real, api=api, replaced=replaced):
                    if replaced and path.endswith("/9040/template"):
                        api.vms[9040] = dict(newer)
                    real(method, node, path, data, timeout)

                api.call = call
                with self.assertRaises(SandboxError):
                    firewall.build("wt")
                self.assertEqual(sorted(api.vms), [9040] if replaced else [])

    def test_a_download_that_runs_out_of_time_is_a_plain_error(self):
        config = SimpleNamespace(root=ROOT, sandbox_host_address=lambda: "192.0.2.1")
        driver = cli.FirewallDriver(config, None, "wt", "", lambda: None)
        with mock.patch.object(cli.subprocess, "run", side_effect=subprocess.TimeoutExpired("ssh", 5)):
            with self.assertRaisesRegex(cli.SandboxError, "within 5s"):
                driver.host("true", [], 5)

    def test_no_step_gets_longer_than_the_time_left(self):
        end = dt.timedelta(hours=fw.RUN_HOURS) - fw.CLEANUP_MARGIN
        firewall, _, driver = self.firewall()
        driver.on_host = lambda: setattr(firewall.service, "time", NOW + end - dt.timedelta(seconds=90))
        firewall.build("wt")
        self.assertEqual(driver.timeouts, [90])

    def test_an_expired_client_is_no_lock(self):
        old = {"vmid": 6500, "name": "sbx-fw-client", "status": "running", "tags": "sandbox;owner-other;expired"}
        firewall, api, driver = self.firewall(FakeApi([old]))
        firewall.build("wt")
        self.assertEqual(sorted(api.vms), [9040])
        self.assertEqual(driver.ttl, fw.RUN_HOURS)

    def test_a_full_template_slot_is_named(self):
        copies = [{"vmid": vmid, "name": fw.TEMPLATE_NAME} for vmid in range(9040, 9050)]
        firewall, api, _ = self.firewall(FakeApi(copies))
        with self.assertRaisesRegex(SandboxError, r"9040 \(tmpl-opnsense, not a template\).*9049.*qm destroy"):
            firewall.build("wt")
        self.assertEqual(len(api.vms), 10)

    def test_an_interrupted_create_removes_the_client_it_made(self):
        firewall, api, driver = self.firewall()
        driver.on_create = lambda: signal.raise_signal(signal.SIGINT)
        with self.assertRaises(KeyboardInterrupt):
            firewall.build("wt")
        self.assertEqual(api.vms, {})

    def test_a_build_removes_only_the_template_it_replaces(self):
        copy = {"vmid": 9042, "name": fw.TEMPLATE_NAME}
        firewall, api, _ = self.firewall(FakeApi([OLD, copy]))
        firewall.build("wt", replace=True)
        self.assertEqual(sorted(api.vms), [9041, 9042])

    def test_a_guest_listed_without_a_name_stays_on_record(self):
        firewall, api, _ = self.firewall(FakeApi([self.unfinished(name="VM 6000")]))
        with self.assertRaisesRegex(SandboxError, "may still be"):
            firewall.build("wt")
        self.assertEqual(sorted(api.vms), [6000])
        self.assertTrue((self.root / fw.RECORDS / "build.json").exists())

    def test_nothing_starts_without_the_bridge_or_a_verified_image(self):
        firewall, api, driver = self.firewall(FakeApi(bridges=("vmbr10",)))
        with self.assertRaisesRegex(SandboxError, "bridge vmbr11"):
            firewall.build("wt")
        self.assertEqual(driver.calls, [])
        firewall, api, driver = self.firewall(fail="host")
        with self.assertRaises(SandboxError):
            firewall.build("wt")
        self.assertEqual(api.vms, {})
        self.assertNotIn("script", [c[0] for c in driver.calls])

    def test_the_releases_public_key_goes_to_the_host(self):
        firewall, _, driver = self.firewall()
        self.assertIn(firewall.image["version"], firewall.image["public_key"])
        firewall.fetch_image()
        sent = base64.b64decode(next(c for c in driver.calls if c[0] == "host")[1][5])
        self.assertTrue(sent.startswith(b"-----BEGIN PUBLIC KEY-----"))

    def test_test_clones_checks_and_removes(self):
        firewall, api, driver = self.firewall(FakeApi([OLD]))
        self.credentials()
        firewall.test("wt")
        config = next(data for _, path, data in api.calls if path == "/6000/config")
        self.assertIn("owner-wt", ci.parse_tags(config["tags"]))
        self.assertFalse((self.root / fw.RECORDS / "test.json").exists())
        self.assertEqual(sorted(api.vms), [9040])

    def test_test_removes_the_guest_when_the_api_does_not_answer(self):
        firewall, api, _ = self.firewall(FakeApi([OLD]), fail="script")
        self.credentials()
        with self.assertRaises(SandboxError):
            firewall.test("wt")
        self.assertEqual(sorted(api.vms), [9040])

    def test_a_script_runs_after_the_check_and_the_guests_go_either_way(self):
        for fail in ("", ".sandbox/trial.py"):
            with self.subTest(fail=fail):
                firewall, api, driver = self.firewall(FakeApi([OLD]), fail=fail)
                self.credentials()
                if fail:
                    with self.assertRaisesRegex(SandboxError, "trial.py failed"):
                        firewall.test("wt", script=".sandbox/trial.py")
                else:
                    firewall.test("wt", script=".sandbox/trial.py")
                ran = [(call[2], call[1]) for call in driver.calls if call[0] == "script"]
                self.assertEqual([name for name, _ in ran], [fw.SEED_SCRIPT, ".sandbox/trial.py"])
                self.assertEqual(ran[1][1], f"{firewall.url} {fw.REMOTE_CREDENTIALS}")
                self.assertEqual(sorted(api.vms), [9040])

    def test_a_pair_is_two_firewalls_in_one_run_and_both_go_either_way(self):
        for stop in (None, 2, 4):  # the script's first turn, and its second
            with self.subTest(stop=stop):
                seen = []

                def during():
                    seen.append(sorted(vm["name"] for vm in api.vms.values() if "fw-test" in vm["name"]))
                    if len(seen) == stop:
                        raise SandboxError("stopped here")
                firewall, api, driver = self.firewall(FakeApi([OLD]), during=during)
                self.credentials()
                if stop:
                    with self.assertRaisesRegex(SandboxError, "stopped here"):
                        firewall.test("wt", script=".sandbox/trial.py", pair=True)
                else:
                    firewall.test("wt", script=".sandbox/trial.py", pair=True)
                    self.assertEqual([len(names) for names in seen], [1, 1, 2, 2])
                    ran = [call[1].split()[-1] for call in driver.calls if call[2:] == (".sandbox/trial.py",)]
                    self.assertEqual(ran, ["first", "second"])
                self.assertEqual(firewall.service.quota[0], 2 * firewall.image["memory_mib"])
                self.assertEqual(sorted(api.vms), [9040])
                self.assertEqual([p.name for p in (self.root / fw.RECORDS).iterdir()], ["credentials.json"])

    def test_a_pair_without_a_script_starts_nothing(self):
        firewall, _, driver = self.firewall(FakeApi([OLD]))
        self.credentials()
        with self.assertRaisesRegex(SandboxError, "needs a script"):
            firewall.test("wt", pair=True)
        self.assertEqual(driver.calls, [])

    def test_a_wrong_script_name_stops_before_the_host_is_asked(self):
        for name in (".sandbox/no-such-trial.sh", "/etc/hostname", "tests"):
            said = io.StringIO()
            with self.subTest(name), mock.patch.object(cli, "sandbox_host") as host, contextlib.redirect_stderr(said):
                self.assertNotEqual(cli.main(["firewall", "test", "--script", name]), 0)
                host.assert_not_called()
                self.assertIn(name, said.getvalue())

    def test_expired_certificates_are_named_before_anything_starts(self):
        firewall, _, driver = self.firewall(FakeApi([OLD]))
        self.credentials(expires=NOW.timestamp() - 1)
        with self.assertRaisesRegex(SandboxError, "expired"):
            firewall.test("wt")
        self.assertEqual(driver.calls, [])


if __name__ == "__main__":
    unittest.main()
