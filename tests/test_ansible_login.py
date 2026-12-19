"""Ansible's login: the configuration's own on every VM that Terraform builds. The
old name is only for reaching infrastructure VMs until they are rebuilt, which
gives them that login.

The login guards Ansible's access, so the checks of the configuration run on this
installation's own configuration as well as on the test data until the
configuration has checks of its own."""

import re
import sys
import unittest
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ansible_play  # noqa: E402
from ansible_play import Templar  # noqa: E402

RECORDER = ansible_play.Recorder()


def render(variables, expression):
    return RECORDER.render(variables, expression)

ROOT = Path(__file__).resolve().parents[1]
import configuration  # noqa: E402  (the configuration the tests are given)
# The tests' own invented configuration (tests/config), never this installation's.
CONFIG = ROOT / "tests/config"
LOGIN = "deploy"
INVENTORY = "metadata/inventory/private/hosts.yml"


def inventory(config):
    return yaml.safe_load((config / INVENTORY).read_text())["all"]


class AnsibleLoginTests(unittest.TestCase):
    def test_terraform_creates_the_login_that_ansible_uses(self):
        # The module has no default; the private root passes the configuration's login to every VM.
        variables = (ROOT / "iac/terraform/modules/proxmox-vm/variables.tf").read_text()
        block = re.search(r'variable "cloud_init_user" \{.*?\n\}', variables, re.S).group(0)
        self.assertNotIn("default", block)
        vms = (configuration.path("iac/terraform/environments/private/vms.tf")).read_text()
        self.assertIn('defaults/hosts.yaml")).host_defaults.ansible_user', vms)
        flat = re.sub(r" +=", " =", vms)  # terraform fmt aligns the equals signs
        modules = len(re.findall(r'^module "', flat, re.M))
        self.assertEqual(flat.count("cloud_init_user = local.cloud_init_user"), modules)

    def test_a_login_from_the_template_needs_a_template_with_that_login(self):
        # Without the login- tag, the keys would go to the image's own user.
        main = re.sub(r"\s+", " ", (ROOT / "iac/terraform/modules/proxmox-vm/main.tf").read_text())
        lookup = re.search(r'data "proxmox_virtual_environment_vms" "template" \{.*?filter', main).group(0)
        self.assertIn('var.cloud_init_login_from_template ? ["login-${lower(var.cloud_init_user)}"] : []', lookup)
        self.assertIn("condition = !var.cloud_init_login_from_template || "
                      "(var.template_vm_id == null && local.template_vm_id != null)", main)
        # The module's tag is the one the template pipeline writes, for every valid login.
        import datetime
        sys.path.insert(0, str(ROOT / "scripts"))
        import cloud_images
        image = {"id": "debian-13", "release": "13"}
        for login in ("deploy", "ops_admin", "ci-user2"):
            tags = cloud_images.template_tags(image, "20261219", "abcdef123456", datetime.date(2026, 12, 19),
                                              "current", login=login)
            self.assertIn(f"login-{login.lower()}", tags, login)

    def test_the_templates_bake_in_the_login_that_ansible_uses(self):
        self.check_template_login(CONFIG)

    @configuration.real_configuration
    def test_the_real_templates_bake_in_the_login_that_ansible_uses(self):
        self.check_template_login(configuration.CONFIG)

    def check_template_login(self, config):
        # A VM from a template with a login- tag gets no ciuser
        # (cloud_init_login_from_template): its login is the one baked in, which
        # must be Ansible's. The sandbox target bakes in the guests' login instead.
        defaults = yaml.safe_load((config / "metadata/config/shared/defaults/hosts.yaml").read_text())
        targets = yaml.safe_load((config / "metadata/config/private/proxmox-templates.yaml").read_text())["targets"]
        building = {name: t for name, t in targets.items() if t.get("kind") == "hypervisor" and "source" not in t}
        self.assertTrue(building)
        for name, target in building.items():
            self.assertEqual(target.get("login_user"), defaults["host_defaults"]["ansible_user"], name)

    def test_the_inventory_logs_in_as_the_configured_login(self):
        self.check_login(CONFIG)
        defaults = yaml.safe_load((CONFIG / "metadata/config/shared/defaults/hosts.yaml").read_text())
        self.assertEqual(defaults["host_defaults"]["ansible_user"], LOGIN)

    @configuration.real_configuration
    def test_the_real_inventory_logs_in_as_the_configured_login(self):
        self.check_login(configuration.CONFIG)

    def check_login(self, config):
        defaults = yaml.safe_load((config / "metadata/config/shared/defaults/hosts.yaml").read_text())
        self.assertEqual(inventory(config)["vars"]["ansible_user"], defaults["host_defaults"]["ansible_user"])

    def test_the_old_login_is_only_for_infrastructure_vms_not_rebuilt_yet(self):
        self.check_old_login(CONFIG)

    @configuration.real_configuration
    def test_the_real_old_login_is_only_for_infrastructure_vms_not_rebuilt_yet(self):
        self.check_old_login(configuration.CONFIG)

    def check_old_login(self, config):
        old = inventory(config)["children"]["old_login_vms"]
        # The old login: a login of its own, never the configured one.
        defaults = yaml.safe_load((config / "metadata/config/shared/defaults/hosts.yaml").read_text())
        self.assertEqual(set(old["vars"]), {"ansible_user"})
        self.assertNotEqual(old["vars"]["ansible_user"], defaults["host_defaults"]["ansible_user"])
        infra = {vm["name"]: vm["address"]
                 for vm in yaml.safe_load((config / "hosts/infra/infra-vms.yaml").read_text())["infra_vms"]}
        self.assertTrue(old["hosts"])
        for name, data in old["hosts"].items():
            self.assertEqual(data, {"ansible_host": infra.get(name)}, name)

    def test_the_login_is_never_removed_as_the_image_user(self):
        tasks = yaml.safe_load((ROOT / "orchestration/ansible/roles/cloud_init_base/tasks/cloud-init.yml").read_text())
        task = next(t for t in tasks if t["name"].startswith("Remove default cloud image user"))
        [condition] = [c for c in task["when"] if "not in" in c]
        for name in ("cloud_init_base_protected_login", "ansible_user", "SUDO_USER"):
            self.assertIn(name, condition)
        # The protected login is the configuration's, whichever account a run connects as.
        defaults = yaml.safe_load((ROOT / "orchestration/ansible/roles/cloud_init_base/defaults/main.yml").read_text())
        self.assertIn("defaults/hosts.yaml", defaults["cloud_init_base_protected_login"])
        self.assertIn(".host_defaults.ansible_user", defaults["cloud_init_base_protected_login"])

    @unittest.skipUnless(Templar, "ansible-core is needed")
    def test_a_run_as_another_account_keeps_the_configured_login(self):
        tasks = yaml.safe_load((ROOT / "orchestration/ansible/roles/cloud_init_base/tasks/cloud-init.yml").read_text())
        task = next(t for t in tasks if t["name"].startswith("Remove default cloud image user"))
        [condition] = [c for c in task["when"] if "not in" in c]
        base = {"cloud_init_base_protected_login": LOGIN, "ansible_user": "someone-else",
                "ansible_facts": {"env": {"SUDO_USER": "someone-else"}}}
        removes = lambda user: render({**base, "cloud_init_base_default_user": user}, "{{ " + condition + " }}")
        self.assertFalse(removes(LOGIN))
        self.assertFalse(removes("someone-else"))
        self.assertTrue(removes("debian"))


def tearDownModule():
    RECORDER.check()


if __name__ == "__main__":
    unittest.main()
