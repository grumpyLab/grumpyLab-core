# check-fast: slow (over 20 s in make check; make check-fast leaves it out)
"""Check mode on a host that does not have the packages yet: the roles' own
conditions, run in real plays against localhost. Only the modules that would
change the host are replaced."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLES = ROOT / "orchestration/ansible/roles"
# Roles that end after the package step, and the package they need to go on.
ENDS_EARLY = {"bind9_server": "bind9", "firewalld_firewall": "firewalld", "openldap_server": "slapd", "ufw_firewall": "ufw"}
# The one role that ends its preview for another reason, and the file: its files are still in their old place.
ENDS_BEFORE_A_MOVE = ("playbook_runner", "moved.yml")
ANSIBLE = shutil.which("ansible-playbook")


def tasks(path):
    return yaml.safe_load((ROLES / path).read_text())


def named(items, name):
    return next(t for t in items if t["name"] == name)


def replaced(task, module, name, args):
    """The task with its module swapped, and its conditions and register kept."""
    return {**{k: v for k, v in task.items() if k != module}, name: args}


@unittest.skipUnless(ANSIBLE, "ansible-playbook is needed")
class FreshHostCheckModeTests(unittest.TestCase):
    def play(self, role_tasks, *, check, facts=None, after=None):
        """Run the tasks as a role and return the output; the play must pass."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "roles/subject/tasks").mkdir(parents=True)
            (root / "roles/subject/tasks/main.yml").write_text(yaml.safe_dump(role_tasks))
            (root / "ansible.cfg").write_text("[defaults]\n")
            (root / "play.yml").write_text(yaml.safe_dump([{
                "hosts": "localhost", "connection": "local", "gather_facts": False,
                "tasks": [{"ansible.builtin.set_fact": {"ansible_facts": facts or {}}},
                          {"ansible.builtin.include_role": {"name": "subject"}},
                          *(after or []),
                          {"ansible.builtin.debug": {"msg": "PLAY WENT ON"}}],
            }]))
            result = subprocess.run(
                [ANSIBLE, "-i", "localhost,", *(["--check"] if check else []), "play.yml"],
                cwd=root, capture_output=True, text=True, check=False,
                env={"PATH": os.environ["PATH"], "HOME": directory, "ANSIBLE_CONFIG": str(root / "ansible.cfg"),
                     "ANSIBLE_NOCOLOR": "1", "LC_ALL": "C.UTF-8"})
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("PLAY WENT ON", result.stdout)
            return result.stdout

    def test_service_is_skipped_only_when_check_mode_would_install_it(self):
        for path, install, enable in (
                ("common_baseline/tasks/scheduler.yml", "Install at", "Enable atd"),
                ("podman_runtime/tasks/main.yml", "Install Podman runtime packages",
                 "Ensure Podman socket is enabled")):
            items = tasks(path)
            install, enable = named(items, install), named(items, enable)
            service = next(k for k in enable if k.startswith("ansible.builtin."))
            for check, missing, expected in ((True, True, False), (True, False, True),
                                             (False, True, True), (False, False, True)):
                with self.subTest(path=path, check=check, missing=missing):
                    out = self.play([
                        {**replaced(install, "ansible.builtin.package", "ansible.builtin.debug", {"msg": "install"}),
                         "changed_when": missing},
                        {**replaced(enable, service, "ansible.builtin.debug", {"msg": "SERVICE CHECKED"}),
                         "vars": {"podman_runtime_enable_socket": True}},
                    ], check=check)
                    self.assertEqual("SERVICE CHECKED" in out, expected, out)

    def test_roles_end_early_only_in_check_mode_without_the_package(self):
        for role, package in ENDS_EARLY.items():
            items = tasks(f"{role}/tasks/main.yml")
            position = next(i for i, t in enumerate(items) if t["name"].startswith("End the preview here"))
            # Right after the package step, and the facts are read in between.
            self.assertTrue({"ansible.builtin.apt", "ansible.builtin.package"} & set(items[position - 2]))
            self.assertEqual(items[position - 1]["when"], "ansible_check_mode")
            self.assertIn("ansible.builtin.package_facts", items[position - 1])
            defaults = yaml.safe_load((ROLES / role / "defaults/main.yml").read_text())
            packages = (defaults["bind9_server_family"]["Debian"]["packages"] if role == "bind9_server"
                        else defaults["ufw_firewall_packages" if role == "ufw_firewall" else f"{role}_packages"])
            self.assertIn(package, packages)
            rest = {"ansible.builtin.debug": {"msg": "REST OF THE ROLE"}}
            after = [{"ansible.builtin.debug": {"msg": "NEEDS THE SERVER"},
                      "when": f"not {role}_preview_ended | default(false)"}]
            for check, packages, ended in ((True, {"bash": []}, True), (True, {package: []}, False),
                                           (False, {"bash": []}, False), (False, {package: []}, False)):
                with self.subTest(role=role, check=check, packages=packages):
                    out = self.play([items[position], rest], check=check, facts={"packages": packages}, after=after)
                    self.assertEqual("NOT PREVIEWED on localhost" in out, ended, out)
                    self.assertEqual("REST OF THE ROLE" in out, not ended, out)
                    if role == "openldap_server":  # its playbook goes on with tasks that need slapd
                        self.assertEqual("NEEDS THE SERVER" in out, not ended, out)

    def test_nothing_else_in_the_roles_ends_them(self):
        for path in ROLES.glob("*/tasks/*.yml"):
            text = path.read_text()
            if "end_role" in text:
                self.assertEqual(text.count("end_role"), 1)
                if (path.parents[1].name, path.name) == ENDS_BEFORE_A_MOVE:
                    ending = next(task for task in yaml.safe_load(text) if "end_role" in str(task))
                    self.assertTrue(ending["when"].startswith("ansible_check_mode and "), ending["when"])
                    self.assertIn("NOT PREVIEWED", str(ending))
                    continue
                self.assertIn(path.parents[1].name, ENDS_EARLY)


if __name__ == "__main__":
    unittest.main()
