# check-fast: slow (75 s)
"""Render the OS-family name maps in common_baseline and local_users with
Ansible's own templating, so the expressions are checked without a host."""

from pathlib import Path
import re
import sys
import unittest

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ansible_play  # noqa: E402
from ansible_play import Templar  # noqa: E402

# Templar's renders, checked again through one real play at the end (tearDownModule).
RECORDER = ansible_play.Recorder()

ROOT = Path(__file__).resolve().parents[1]
import configuration  # noqa: E402  (the configuration the tests are given)
ROLES = ROOT / "orchestration/ansible/roles"
DATA = configuration.path("metadata/config/shared/defaults/legacy-baseline.yaml")
# An account such as the repository once had; today's list is empty.
USER = {"name": "someone", "uid": 70100, "group": "someone",
        "groups": ["sudo", "adm", "plugdev", "cdrom", "lpadmin", "docker"]}


def load(path):
    return yaml.safe_load(path.read_text())


def task(role, name):
    return next(t for t in load(ROLES / role / "tasks/main.yml") if t["name"] == name)




def render(variables, expression):
    return RECORDER.render(variables, expression)


@unittest.skipUnless(Templar, "ansible-core is needed")
class FamilyMapTests(unittest.TestCase):
    def setUp(self):
        self.data = load(DATA)

    def packages(self, family, distribution="", major=""):
        defaults = load(ROLES / "common_baseline/defaults/main.yml")
        step = task("common_baseline", "Build the package lists for this OS family")
        facts = {"distribution": distribution, "distribution_major_version": major}
        variables = {**defaults, **self.data, "common_baseline_os": defaults["common_baseline_family"][family],
                     "ansible_facts": facts}
        variables.update({k: v for k, v in step["vars"].items()})
        facts = step["ansible.builtin.set_fact"]
        return (render(variables, facts["common_baseline_install"]),
                render(variables, facts["common_baseline_remove"]))

    def groups(self, family, host_groups=None, skip=None):
        defaults = load(ROLES / "local_users/defaults/main.yml")
        step = task("local_users", "Ensure managed local users exist")
        if host_groups is None:  # every listed group (and its rename) exists
            host_groups = set(USER["groups"]) | {"wheel"}
        facts = {"os_family": family, "getent_group": {g: ["x", "1", ""] for g in host_groups}}
        variables = {**defaults, **self.data, "item": USER, "ansible_facts": facts}
        if skip is not None:
            variables["local_users_skip_missing_groups"] = skip
        variables.update(step["vars"])
        return render(variables, "{{ _groups }}")

    def test_debian_keeps_package_and_group_names(self):
        install, remove = self.packages("Debian")
        self.assertEqual(sorted(install), sorted(self.data["common_baseline_packages"]))
        self.assertEqual(remove, self.data["common_baseline_remove_packages"])
        self.assertEqual(sorted(self.groups("Debian")),
                         sorted(USER["groups"]))

    def test_redhat_drops_and_renames(self):
        install, _ = self.packages("RedHat")
        self.assertNotIn("software-properties-common", install)
        self.assertIn("sudo", install)
        groups = self.groups("RedHat")
        self.assertIn("wheel", groups)
        for dropped in ("sudo", "plugdev", "lpadmin"):
            self.assertNotIn(dropped, groups)
        self.assertIn("adm", groups)

    def test_release_overrides(self):
        trixie, _ = self.packages("Debian", "Debian", "13")
        self.assertNotIn("software-properties-common", trixie)
        self.assertIn("curl", trixie)
        noble, _ = self.packages("Debian", "Ubuntu", "24")
        self.assertIn("software-properties-common", noble)

    def test_missing_groups_are_skipped_by_default(self):
        self.assertTrue(load(ROLES / "local_users/defaults/main.yml")["local_users_skip_missing_groups"])
        groups = self.groups("Debian", host_groups={"sudo", "adm", "cdrom"})
        self.assertEqual(sorted(groups), ["adm", "cdrom", "sudo"])
        self.assertIn("docker", self.groups("Debian", host_groups={"sudo"}, skip=False))
        # RedHat: renamed before the existence check (sudo -> wheel).
        self.assertEqual(sorted(self.groups("RedHat", host_groups={"wheel", "adm"})), ["adm", "wheel"])

    def test_skipped_groups_are_reported(self):
        step = task("local_users", "Report supplementary groups skipped because the host lacks them")
        defaults = load(ROLES / "local_users/defaults/main.yml")
        facts = {"os_family": "Debian", "getent_group": {"sudo": [], "adm": []}}
        variables = {**defaults, **self.data, "item": USER, "ansible_facts": facts, **step["vars"]}
        self.assertEqual(sorted(render(variables, "{{ _missing }}")), ["cdrom", "docker", "lpadmin", "plugdev"])

    def test_an_empty_list_renders_in_every_loop(self):
        variables = {**load(ROLES / "local_users/defaults/main.yml"), "local_users_managed_users": [], "local_users_accounts": [],
                     "local_users_uid_owner": {"results": []}, "local_users_gid_owner": {"results": []},
                     "local_users_operators_present": [], "local_users_operators_known": {"results": []},
                     "local_users_moves": [], "local_users_in_the_way": {"results": []}, "local_users_broken_off": {"stdout_lines": []},
                     "local_users_group_ids": {"results": []}, "ansible_facts": {"os_family": "Debian"}}
        # The record is looked for in its two places, whoever is in the list.
        loops = [t for name in ("checks", "main") for t in load(ROLES / f"local_users/tasks/{name}.yml")
                 if "loop" in t and t["name"] != "Read which operators an earlier run made"]
        self.assertGreater(len(loops), 8)
        for step in loops:
            self.assertEqual(render({**variables, **step.get("vars", {})}, step["loop"]), [], step["name"])

    def test_a_home_needs_no_create_home_setting(self):
        step = task("local_users", "Ensure parents of managed home directories exist")
        accounts = [{"name": "a", "home": "/home/a"}, {"name": "b", "home": "/srv/b/b", "create_home": True},
                    {"name": "c", "home": "/no/c", "create_home": False}, {"name": "d"}]
        self.assertEqual(sorted(render({"local_users_accounts": accounts, **step["vars"]}, step["loop"])), ["/home", "/srv/b"])


class NoEmergencyAccountTests(unittest.TestCase):
    """VMs have no emergency account: a console login goes through the hypervisor."""

    def test_no_host_gets_an_extra_local_account(self):
        self.assertEqual(load(DATA)["local_users_managed_users"], [])

    def test_no_password_hash_is_in_the_configuration(self):
        crypt = re.compile(r"\$(y|gy|7|6|5|2[aby]|1)\$[^ ]{20}")
        found = [str(path.relative_to(ROOT)) for folder in ("metadata", "hosts", "orchestration")
                 for path in (ROOT / folder).rglob("*")
                 if path.is_file() and crypt.search(path.read_text(errors="ignore"))]
        self.assertEqual(found, [])  # names only, never the value


def tearDownModule():
    RECORDER.check()


if __name__ == "__main__":
    unittest.main()
