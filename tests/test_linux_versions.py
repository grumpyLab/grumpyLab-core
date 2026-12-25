"""linux_versions in proxmox-templates.yaml: which versions are kept as templates, and what LTS stands for."""

import contextlib
import copy
import datetime as dt
import importlib.machinery
import importlib.util
import io
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import cloud_images as ci  # noqa: E402
import linux_versions as lv  # noqa: E402
from proxmox_config import Config, ConfigError  # noqa: E402
from pve_fake import FakePve  # noqa: E402
from pve_replicate import Replicator  # noqa: E402
from pve_templates import TemplateService  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
import configuration  # noqa: E402  (the configuration the tests are given)
# The tests' own invented configuration (tests/config), never this installation's.
CONFIG = ROOT / "tests/config"
_LIVE = contextlib.ExitStack()


def setUpModule():
    configuration.live_copy(_LIVE)


def tearDownModule():
    _LIVE.close()


def load_cli():
    loader = importlib.machinery.SourceFileLoader("pve_template_versions", str(ROOT / "scripts/pve-template"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


class VersionTests(unittest.TestCase):
    def setUp(self):
        self.config = Config(ROOT, CONFIG)

    def keep(self, **versions):
        self.config.placement["linux_versions"] = versions

    def add_release(self, like, release, **changes):
        """A newer release in the catalog, as a later version of the core would bring it."""
        image = copy.deepcopy(self.config.images()[like])
        image.update({"id": f"{image['distribution']}-{release}", "release": release, "vmid_slot": 9, **changes})
        self.config.catalog["images"].append(image)
        return image["id"]

    def images(self, target="node01"):
        return self.config.target(target).images

    def errors(self):
        return "\n".join(self.config.validate()[0])

    # The choice ----------------------------------------------------------------

    def test_a_version_lts_and_both(self):
        for ubuntu, wanted in ((["24.04"], ["ubuntu-24.04"]), (["LTS"], ["ubuntu-26.04"]),
                               (["24.04", "LTS"], ["ubuntu-24.04", "ubuntu-26.04"]), (["26.04", "LTS"], ["ubuntu-26.04"])):
            with self.subTest(ubuntu):
                self.keep(debian=["LTS"], ubuntu=ubuntu, rocky=["LTS"])
                self.assertEqual(self.images(), ["debian-13", *wanted, "rocky-9", "pve-9"])
                self.assertEqual(self.images("node02"), ["debian-13", *wanted, "rocky-9"])
                self.assertEqual(self.errors(), "")
        self.assertIn("ubuntu: LTS is 26.04", self.config.target("node01").version_notes)

    def test_lts_moves_with_the_catalog_and_the_derived_images_base_stays(self):
        self.keep(debian=["LTS"])
        self.assertEqual(self.images("node02"), ["debian-13"])
        self.add_release("debian-13", "14")
        self.assertEqual(self.images("node02"), ["debian-14"])
        target = self.config.target("node01")
        self.assertEqual(target.images, ["debian-14", "debian-13", "pve-9"])
        self.assertEqual(target.version_notes, ["debian: LTS is 14", "debian-13 is kept only as the base of pve-9"])
        self.assertEqual(self.errors(), "")

    def test_lts_takes_no_disabled_and_no_short_lived_release(self):
        self.keep(ubuntu=["LTS"])
        self.add_release("ubuntu-26.04", "28.04", enabled=False)
        self.add_release("ubuntu-26.04", "26.10", lts=False)
        self.assertEqual(self.images("node02"), ["ubuntu-26.04"])
        self.keep(ubuntu=["26.10"])
        self.assertEqual(self.images("node02"), ["ubuntu-26.10"])

    def test_releases_are_compared_as_numbers(self):
        self.keep(rocky=["LTS"])
        self.add_release("rocky-9", "10")
        self.assertEqual(self.images("node02"), ["rocky-10"])

    def test_a_target_may_name_fewer_but_never_more(self):
        self.keep(debian=["LTS"], ubuntu=["24.04", "LTS"])
        raw = self.config.placement["targets"]["node02"]
        raw["linux_versions"] = {"ubuntu": ["LTS"]}
        self.assertEqual(self.images("node02"), ["ubuntu-26.04"])
        self.assertEqual(self.config.target("node02").version_notes, ["ubuntu: LTS is 26.04"])
        self.assertEqual(self.errors(), "")
        raw["linux_versions"] = {"rocky": ["9"]}
        self.assertIn("node02: linux_versions names rocky-9, which the one at the top of the file doesn't keep", self.errors())

    def test_without_the_setting_each_target_lists_its_images(self):
        del self.config.placement["linux_versions"]
        self.config.placement["targets"]["node02"]["images"] = ["debian-13", "ubuntu-24.04"]
        self.config.placement["targets"]["node01"]["images"] = ["debian-13", "ubuntu-24.04", "pve-9"]
        self.assertEqual(self.images("node02"), ["debian-13", "ubuntu-24.04"])
        self.assertEqual(self.config.target("node02").version_notes, [])
        self.config.placement["targets"]["node02"]["linux_versions"] = {"debian": ["LTS"]}
        with self.assertRaisesRegex(ConfigError, "the one at the top of the file, which is missing"):
            self.config.target("node02")

    def test_what_is_refused_says_what_to_write(self):
        for wanted, message in (
                ({"ubuntu": ["22.04"]}, r"unknown version '22.04'; the catalog offers 24.04, 26.04, LTS"),
                ({"ubuntu": ["lts"]}, r"unknown version 'lts'; the catalog offers 24.04, 26.04, LTS"),
                ({"ubuntu": [24.04]}, r"put the version 24.04 in quotes"),
                ({"rocky": ["10"]}, r"10 isn't offered: It needs a CPU of the level x86-64-v3"),
                ({"fedora": ["LTS"]}, r"unknown distribution 'fedora'; the catalog has debian, ubuntu, rocky"),
                ({"debian": "LTS"}, r"expected a list of versions"), ({"debian": []}, r"leave the line out"),
                (["debian"], r"expected distributions with their versions")):
            with self.subTest(wanted):
                self.config.placement["linux_versions"] = wanted
                with self.assertRaisesRegex(ConfigError, message):
                    self.config.target("node01")
                self.assertRegex(self.errors(), message)
        self.keep(debian=["LTS"])
        self.config.placement["targets"]["node01"]["images"] = ["pve-9", "rocky-9"]
        self.assertIn("images lists rocky-9: with linux_versions a plain Linux version stands only there", self.errors())

    # CPU -----------------------------------------------------------------------

    def test_a_version_that_a_node_cannot_run_is_refused_with_the_line_to_write(self):
        self.add_release("rocky-9", "10", cpu_level="x86-64-v3", guest={"default_user": "rocky", "cpu": "x86-64-v3"})
        for wanted, line, stands in ((["LTS"], '["9"]', ", and LTS stands for it"), (["9", "10"], '["9"]', ""),
                                     (["9", "LTS"], '["9"]', ", and LTS stands for it")):
            with self.subTest(wanted):
                self.keep(debian=["LTS"], rocky=wanted)
                errors = self.errors()
                for name in ("node01", "node02"):
                    self.assertIn(f"target {name} ({name}): rocky 10 can't run on this node: its CPU has x86-64-v2, and it needs "
                                  f"x86-64-v3{stands}; write rocky: {line} in linux_versions", errors)
                self.assertNotIn("target node03", errors)  # its CPU can
                self.assertRegex(errors, r"target sandbox \(\S+\): rocky 10 can't run")  # it is a VM on node01
        self.keep(rocky=["9"])
        self.assertEqual(self.errors(), "")

    def test_a_target_that_names_fewer_keeps_a_version_off_its_old_cpu(self):
        # Rocky 10 where it runs; the building node is new enough here, and only node02 is not.
        self.add_release("rocky-9", "10", cpu_level="x86-64-v3", guest={"default_user": "rocky", "cpu": "x86-64-v3"})
        self.config.hypervisor("node01")["cpu_level"] = "x86-64-v3"
        self.keep(rocky=["9", "LTS"])
        raw = self.config.placement["targets"]["node02"]
        raw["linux_versions"] = {"rocky": ["LTS"]}
        self.assertIn('write rocky: ["9"] in this target\'s linux_versions', self.errors())
        raw["linux_versions"] = {"rocky": ["9"]}
        self.assertEqual(self.errors(), "")

    def test_an_unknown_cpu_is_pending_and_a_wrong_one_an_error(self):
        self.config.hypervisor("node02")["cpu_level"] = None
        errors, pending = self.config.validate()
        self.assertEqual(errors, [])
        self.assertTrue(any("node02.cpu_level" in item for item in pending), pending)
        self.config.hypervisor("node02")["cpu_level"] = "v2"
        self.assertIn("node02.cpu_level: must be x86-64-v1 to x86-64-v4", self.errors())

    def test_nothing_is_built_or_copied_for_a_cpu_that_cannot_run_it(self):
        self.add_release("rocky-9", "10", cpu_level="x86-64-v3", guest={"default_user": "rocky", "cpu": "x86-64-v3"})
        self.keep(rocky=["10"])
        services = {}
        for name in ("node01", "node02"):
            target = self.config.target(name)
            services[name] = TemplateService(FakePve(target.node), target, self.config, log=lambda m: None,
                                             resolver=lambda image: self.fail("asked the vendor"))
        [item] = services["node01"].plan(["rocky-10"])
        self.assertEqual(item.action, "blocked")
        self.assertIn("can't run on this node", item.reason)
        [item] = Replicator(services["node01"], services["node02"]).plan(["rocky-10"])
        self.assertEqual(item.action, "blocked")
        self.assertIn("can't run on this node", item.reason)

    # VMs, and the end of support -------------------------------------------------

    def test_a_vm_names_a_real_version(self):
        guest = self.config.sandbox["inner"]["guest"]
        for name in ("LTS", "debian-LTS", "ubuntu-lts"):
            guest["default_image"] = name
            self.assertIn(f"inner.guest.default_image: {name} is no version", self.errors())
        guest["default_image"] = "debian-12"
        self.assertIn("inner.guest.default_image: unknown image debian-12", self.errors())

    def test_warnings_for_a_dropped_and_an_unsupported_version(self):
        self.assertEqual(self.config.warnings(dt.date(2026, 12, 24)), [])
        self.assertEqual(self.config.warnings(dt.date(2029, 5, 31)), [])
        [warning] = self.config.warnings(dt.date(2029, 6, 1))
        self.assertIn("ubuntu-24.04: its vendor's support ended on 2029-05-31", warning)
        self.assertEqual(self.config.validate()[0], [])  # no error, on any day
        self.keep(ubuntu=["LTS"])
        self.config.placement["targets"]["node01"]["images"] = self.config.placement["targets"]["sandbox"]["images"] = []
        found = "\n".join(self.config.warnings(dt.date(2026, 12, 24)))
        self.assertIn("template_image: debian-13 is no longer kept as a template on node0", found)
        self.assertIn("agent-sandbox.yaml inner.guest.default_image: debian-13 is no longer kept", found)

    # The catalog, and newer releases ----------------------------------------------

    def test_the_catalogs_version_fields_are_checked(self):
        image = self.config.images()["ubuntu-26.04"]
        for field, value, message in (("distribution", None, "distribution is required"), ("distribution", "mint", "unknown distribution mint"),
                                      ("release", 26.04, "release must be a text in quotes"), ("release", "24.04", "is also ubuntu-24.04"),
                                      ("lts", None, "lts must be true or false"), ("supported_until", "soon", "supported_until must be a date"),
                                      ("cpu_level", "v2", "cpu_level must be"), ("cpu_level", "x86-64-v3", "guest.cpu x86-64-v2-AES is less")):
            with self.subTest(field=field, value=value), mock.patch.dict(image, {field: value}):
                self.assertIn(message, "\n".join(lv.catalog_errors(self.config.catalog)))
        self.assertEqual(lv.catalog_errors(self.config.catalog), [])

    def test_a_derived_image_has_no_version_fields_of_its_own(self):
        with mock.patch.dict(self.config.images()["pve-9"], {"cpu_level": "x86-64-v3"}):
            self.assertEqual(lv.catalog_errors(self.config.catalog), [
                "cloud-images.yaml image pve-9: cpu_level: a derived image takes this from its base debian-13; leave it out here"])

    def test_the_configuration_check_prints_the_warnings(self):
        loader = importlib.machinery.SourceFileLoader("validate_config_versions", str(ROOT / "scripts/validate-config.py"))
        module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(module)
        out = io.StringIO()
        with mock.patch.object(Config, "warnings", lambda config: ["ubuntu-24.04: an invented warning"]), \
                mock.patch.object(module, "Config", lambda *_: self.config), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            module.main()
        self.assertIn("warning: ubuntu-24.04: an invented warning\n", out.getvalue())

    def releases(self, debian="Version: 13.8\n", ubuntu=("24.04", "25.10", "26.04", "26.10"), rocky=("8", "9", "10")):
        def fetch(url):
            if "debian" in url:
                page = debian
            else:
                page = "".join(f'<a href="{r}/">{r}/</a>' for r in (ubuntu if "ubuntu" in url else rocky))
            if page is None:
                raise ci.ResolveError("no answer")
            return page.encode()
        lines, status = lv.newer_releases(self.config.catalog, fetch)
        return "\n".join(lines), status

    def test_newer_releases_and_the_ones_left_out(self):
        text, status = self.releases()
        self.assertEqual(status, 0)
        self.assertIn("Debian: LTS is 13, the vendor's newest", text)
        self.assertIn("Ubuntu: LTS is 26.04, the vendor's newest", text)  # 26.10 is no LTS release
        self.assertIn("Rocky Linux: LTS is 9, but not the vendor's newest: Rocky Linux 10 exists and isn't offered here. "
                      "It needs a CPU of the level x86-64-v3", text)
        text, status = self.releases(debian="Version: 14.0\n", ubuntu=("26.04", "28.04"), rocky=("9", "10", "11"))
        self.assertEqual(status, 1)
        for release in ("Debian 14", "Ubuntu 28.04", "Rocky Linux 11"):
            self.assertIn(f"{release} exists and the catalog doesn't know it", text)
        self.assertIn("Rocky Linux 10 exists and isn't offered here", text)

    def test_a_vendor_that_gives_no_answer_never_looks_up_to_date(self):
        for debian, message in ((None, "couldn't be asked: no answer"), ("<html>moved</html>", "its page has changed")):
            text, status = self.releases(debian=debian)
            self.assertEqual(status, 2)
            self.assertIn(message, text)


class CommandTests(unittest.TestCase):
    """The preview's first lines, and removing a version that is no longer kept."""

    def setUp(self):
        self.config = Config(ROOT, CONFIG)
        self.config.placement["linux_versions"] = {"debian": ["LTS"], "ubuntu": ["LTS"]}
        self.api = FakePve(self.config.target("node01").node)
        for vmid, image, lifecycle in ((9100, "debian-13", "current"), (9130, "ubuntu-24.04", "retired"),
                                       (9131, "ubuntu-24.04", "current"), (9110, "rocky-9", "current")):
            self.api.add_vm(vmid, f"tmpl-{image}-{vmid}", ["template", f"img-{image}", lifecycle, "built-20261201"], template=True)
        self.api.add_vm(150, "app", ["img-ubuntu-24.04"])
        self.cli = load_cli()
        self.answer = "ubuntu-24.04"
        for patcher in (mock.patch.object(self.cli, "Config", lambda: self.config), mock.patch.object(self.cli, "api_for", lambda target: self.api),
                        mock.patch.object(self.cli, "ask", lambda question: self.answer),
                        mock.patch("cloud_images.https_fetch", side_effect=ci.ResolveError("no network in tests"))):
            self.enterContext(patcher)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.cli.main([*argv, "--target", "node01"])
        return code, out.getvalue(), err.getvalue()

    def test_the_preview_says_what_lts_is_and_what_is_not_kept(self):
        with mock.patch.object(TemplateService, "plan", return_value=[]):
            code, out, err = self.run_cli("plan")
        self.assertEqual(code, 0, err)
        self.assertIn("version  debian: LTS is 13\n", out)
        self.assertIn("version  ubuntu: LTS is 26.04\n", out)
        self.assertIn("not kept ubuntu-24.04: no longer refreshed; tmpl-ubuntu-24.04-9130 (9130), tmpl-ubuntu-24.04-9131 (9131) stay", out)
        self.assertIn("not kept rocky-9: ", out)
        self.assertNotIn("not kept debian-13", out)

    def test_an_ordinary_prune_leaves_a_dropped_version_alone(self):
        self.assertEqual(self.run_cli("prune")[0], 0)
        self.assertLessEqual({9130, 9131, 9110}, set(self.api.vms))

    def test_a_dropped_version_goes_only_by_a_persons_word(self):
        before = set(self.api.vms)
        self.assertEqual(self.run_cli("prune", "--not-kept", "--image", "ubuntu-24.04", "--dry-run")[0], 0)
        for answer in (None, "", "yes", "rocky-9"):  # None: nobody at a terminal
            self.answer = answer
            code, _, err = self.run_cli("prune", "--not-kept", "--image", "ubuntu-24.04")
            self.assertEqual(code, 2)
            self.assertIn("nothing was removed", err)
        self.assertEqual(set(self.api.vms), before)
        self.answer = "ubuntu-24.04"
        self.assertEqual(self.run_cli("prune", "--not-kept", "--image", "ubuntu-24.04")[0], 0)
        self.assertEqual(set(self.api.vms), before - {9130, 9131})  # its templates only, never a VM

    def test_what_is_kept_or_used_is_not_removed(self):
        before = set(self.api.vms)
        for argv, message in ((["--image", "debian-13"], "debian-13 is kept on node01"), ([], "exactly one --image")):
            code, _, err = self.run_cli("prune", "--not-kept", *argv)
            self.assertEqual(code, 2)
            self.assertIn(message, err)
        for named in ("ubuntu-24.04", "Ubuntu-24.04"):
            with self.vm(named, "node01"):
                code, _, err = self.run_cli("prune", "--not-kept", "--image", "ubuntu-24.04")
            self.assertEqual(code, 2)
            self.assertIn("still named by infra-vms.yaml app01.template_image", err)
        self.assertEqual(set(self.api.vms), before)

    def vm(self, image_id, node):
        return mock.patch.object(Config, "_vm_images", lambda config: [("infra-vms.yaml app01.template_image", image_id, node)])

    def test_another_spelling_never_reaches_a_template(self):
        before = set(self.api.vms)
        for spelling in ("Debian-13", "debian 13", "DEBIAN-13", "Ubuntu-24.04", "ubuntu"):
            self.answer = spelling
            code, out, err = self.run_cli("prune", "--not-kept", "--image", spelling)
            self.assertEqual(code, 2, out)
            self.assertIn(f"no templates of an image named exactly '{spelling}'", err)
            self.assertIn("it has: rocky-9, ubuntu-24.04", err)
        code, _, err = self.run_cli("prune", "--not-kept", "--image", "PVE-9")
        self.assertEqual(code, 2)
        self.assertIn("still named by agent-sandbox.yaml outer.image", err)
        # No longer kept, but a VM there names it.
        self.config.placement["linux_versions"] = {"ubuntu": ["LTS"]}
        self.config.placement["targets"]["node01"]["images"] = []
        with self.vm("debian-13", "node01"):
            for spelling in ("Debian-13", "debian-13"):
                self.answer = spelling
                code, _, err = self.run_cli("prune", "--not-kept", "--image", spelling)
                self.assertEqual(code, 2)
                self.assertIn("still named by infra-vms.yaml app01.template_image", err)
        self.assertEqual(set(self.api.vms), before)

    def test_a_vm_on_another_node_is_no_obstacle(self):
        before = set(self.api.vms)
        with self.vm("ubuntu-24.04", "node02"):
            code, _, err = self.run_cli("prune", "--not-kept", "--image", "ubuntu-24.04")
        self.assertEqual(code, 0, err)
        self.assertEqual(set(self.api.vms), before - {9130, 9131})

    def test_an_ordinary_prune_of_a_dropped_version_keeps_its_current_template(self):
        self.api.add_vm(9132, "tmpl-ubuntu-24.04-9132", ["template", "img-ubuntu-24.04", "failed", "built-20261202"], template=True)
        before = set(self.api.vms)
        self.assertEqual(self.run_cli("prune", "--image", "ubuntu-24.04")[0], 0)
        self.assertEqual(set(self.api.vms), before - {9132})


if __name__ == "__main__":
    unittest.main()
