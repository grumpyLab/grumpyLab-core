"""The sandbox's test firewall (grumpyLab-core#31): the order of a build and of a test, with fakes."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest
from urllib import parse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import cloud_images as ci  # noqa: E402
import sandbox_firewall as fw  # noqa: E402
from sandbox_vms import Guest, SandboxError  # noqa: E402


class FakeApi:
    def __init__(self, vms=(), bridges=("vmbr10", "vmbr11")):
        self.vms = {vm["vmid"]: vm for vm in vms}
        self.bridges = bridges
        self.calls: list[tuple] = []

    def get(self, path, params=None):
        if path.endswith("/qemu"):
            return list(self.vms.values())
        if path.endswith("/network"):
            return [{"iface": name, "type": "bridge"} for name in self.bridges]
        return {"status": "stopped"}

    def call(self, method, node, path, data=None, timeout=None):
        self.calls.append((method, path, data or {}))
        if method == "POST" and path.endswith("/qemu"):
            self.vms[data["vmid"]] = {"vmid": data["vmid"], "name": data["name"]}


class FakeService:
    node = "testbed01"
    inner = {"lan_bridge": "vmbr11", "storage": "local", "nat": {"bridge": "vmbr10"}, "ttl": {"default_hours": 8}}

    def __init__(self, api):
        self.api = api
        self.destroyed: list[int] = []
        self.target = type("T", (), {"vmid_block": type("B", (), {"start": 9000, "end": 9099})(),
                                     "template_pool": "templates"})()

    def now(self):
        import datetime as dt
        return dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)

    def guests(self):
        return []

    def _check_quota(self, *_):
        pass

    def _clone(self, source, name, expires):
        self.api.calls.append(("CLONE", source, name))
        return 6000

    def destroy(self, vmid, force=False):
        self.destroyed.append(vmid)


class FakeDriver:
    def __init__(self, root: Path, fail: str = ""):
        self.root, self.fail = root, fail
        self.calls: list[tuple] = []

    def up(self, name, extra):
        self.calls.append(("up", name, extra))
        return Guest(6001, f"sbx-{name}", "running", set(), 2048, 20)

    def down(self, name):
        self.calls.append(("down", name))

    def script(self, guest, script, arguments, timeout):
        self.calls.append(("script", arguments))
        return 1 if self.fail == "script" else 0

    def push(self, guest, source, remote):
        self.calls.append(("push", source))
        return 0

    def pull(self, guest, remote):
        path = self.root / "pulled.json"
        path.write_text("{}")
        return path

    def host(self, script, arguments):
        self.calls.append(("host", arguments))
        return 1 if self.fail == "host" else 0


class FirewallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def firewall(self, api=None, fail=""):
        api = api or FakeApi()
        service, driver = FakeService(api), FakeDriver(self.root, fail)
        return fw.Firewall(service, driver, self.root, fw.load_image(), log=lambda _: None), api, driver

    def test_the_image_is_pinned_and_fetched_over_https(self):
        image = fw.load_image()
        self.assertRegex(image["sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(parse.urlparse(image["url"]).scheme, "https")
        self.assertIn(image["version"], image["url"])

    def test_the_host_checks_the_digest_before_unpacking(self):
        self.assertLess(fw.FETCH_IMAGE.index("sha256sum --check"), fw.FETCH_IMAGE.index("bunzip2"))

    def test_build_seeds_over_the_lan_then_makes_a_template(self):
        firewall, api, driver = self.firewall()
        self.assertEqual(firewall.build(), 9040)
        created = next(data for method, path, data in api.calls if path.endswith("/qemu"))
        self.assertEqual(created["net0"], "virtio,bridge=vmbr11")  # the image's LAN
        self.assertEqual(created["net1"], "virtio,bridge=vmbr10")
        client = next(c for c in driver.calls if c[0] == "up")[2]
        self.assertEqual(client, {"net1": "virtio,bridge=vmbr11", "ipconfig1": "ip=192.168.1.10/24"})
        self.assertTrue(api.calls[-1][1].endswith("/9040/template"))
        self.assertEqual(driver.calls[-1], ("down", "fw-client"))
        self.assertEqual((self.root / fw.CREDENTIALS).stat().st_mode & 0o777, 0o600)

    def test_a_failed_seed_removes_the_vm_and_the_client(self):
        firewall, api, driver = self.firewall(fail="script")
        with self.assertRaises(SandboxError):
            firewall.build()
        self.assertIn(("DELETE", "/nodes/testbed01/qemu/9040"), [c[:2] for c in api.calls])
        self.assertEqual(driver.calls[-1], ("down", "fw-client"))

    def test_a_half_created_build_vm_is_removed(self):
        api = FakeApi()
        call = api.call

        def resize_fails(method, node, path, data=None, timeout=None):
            if path.endswith("/resize"):
                raise SandboxError("no space")
            call(method, node, path, data, timeout)

        api.call = resize_fails
        firewall, api, _ = self.firewall(api)
        with self.assertRaisesRegex(SandboxError, "no space"):
            firewall.build()
        self.assertIn(("DELETE", "/nodes/testbed01/qemu/9040"), [c[:2] for c in api.calls])

    def test_nothing_starts_without_the_bridge_or_a_verified_image(self):
        firewall, api, driver = self.firewall(FakeApi(bridges=("vmbr10",)))
        with self.assertRaisesRegex(SandboxError, "bridge vmbr11"):
            firewall.build()
        self.assertEqual(driver.calls, [])
        firewall, api, driver = self.firewall(fail="host")
        with self.assertRaises(SandboxError):
            firewall.build()
        self.assertEqual([c[0] for c in driver.calls], ["host"])
        self.assertEqual(api.calls, [])

    def test_build_leaves_another_vm_at_its_vmid_alone(self):
        firewall, api, _ = self.firewall(FakeApi([{"vmid": 9040, "name": "other"}]))
        with self.assertRaisesRegex(SandboxError, "something else"):
            firewall.build(replace=True)
        self.assertEqual(api.calls, [])

    def test_test_clones_checks_and_removes(self):
        api = FakeApi([{"vmid": 9040, "name": fw.BUILD_NAME, "template": 1, "tags": fw.TEMPLATE_TAG}])
        firewall, api, driver = self.firewall(api)
        (self.root / fw.CREDENTIALS).parent.mkdir(parents=True)
        (self.root / fw.CREDENTIALS).write_text("{}")
        firewall.test("wt")
        config = next(data for _, path, data in api.calls if str(path).endswith("/6000/config"))
        self.assertIn("sandbox", ci.parse_tags(config["tags"]))
        self.assertIn("owner-wt", ci.parse_tags(config["tags"]))
        self.assertEqual(firewall.service.destroyed, [6000])
        self.assertEqual(driver.calls[-1], ("down", "fw-client"))

    def test_test_removes_the_guest_when_the_api_does_not_answer(self):
        api = FakeApi([{"vmid": 9040, "name": fw.BUILD_NAME, "template": 1, "tags": fw.TEMPLATE_TAG}])
        firewall, _, _ = self.firewall(api, fail="script")
        (self.root / fw.CREDENTIALS).parent.mkdir(parents=True)
        (self.root / fw.CREDENTIALS).write_text("{}")
        with self.assertRaises(SandboxError):
            firewall.test("wt")
        self.assertEqual(firewall.service.destroyed, [6000])


if __name__ == "__main__":
    unittest.main()
