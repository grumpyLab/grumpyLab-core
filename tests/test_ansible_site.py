# check-fast: slow (over 20 s in make check; make check-fast leaves it out)
"""site.yml: one host at a time, every layer in order, and nothing that a playbook's own target wouldn't do (core#37)."""

import contextlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

import yaml

import configuration

ROOT = Path(__file__).resolve().parents[1]
ANSIBLE = ROOT / "orchestration/ansible"
PLAYBOOKS = ANSIBLE / "playbooks"
CONFIG = yaml.safe_load((ANSIBLE / "layers.yml").read_text())
RUNS, LEAVES_OUT = CONFIG["site"]["runs"], CONFIG["site"]["leaves_out"]
LAYER = {name: layer for layer in CONFIG["layers"] for name in CONFIG["layers"][layer]["playbooks"]}
INVENTORY = ROOT / "tests/config/metadata/inventory/private/hosts.yml"

# ansible-playbook runs for real, on this machine and without tasks that change anything (see test_ansible_layers.py).
_LIVE = contextlib.ExitStack()


def setUpModule():
    configuration.live_copy(_LIVE, fakes={"ansible-playbook": configuration.passthrough("ansible-playbook")})


def tearDownModule():
    _LIVE.close()


def imports():
    return [entry["ansible.builtin.import_playbook"] for entry in yaml.safe_load((PLAYBOOKS / "site.yml").read_text())[1:]]


def play(inventory, name, *args):
    return subprocess.run(["ansible-playbook", "-i", str(inventory), *args, str(PLAYBOOKS / name)], capture_output=True, text=True, check=False,
                          env={**os.environ, "ANSIBLE_CONFIG": str(ANSIBLE / "ansible.cfg"), "ANSIBLE_NOCOLOR": "1"})


class ListTests(unittest.TestCase):
    def test_every_layer_playbook_is_in_one_of_the_two_lists(self):
        self.assertCountEqual([*RUNS, *LEAVES_OUT], LAYER)
        for name, item in LEAVES_OUT.items():
            self.assertTrue(item["reason"].strip(), name)

    def test_the_playbook_imports_what_the_list_says_in_the_layers_order(self):
        self.assertEqual(imports(), list(RUNS))
        order = [list(CONFIG["layers"]).index(LAYER[name]) for name in imports()]
        self.assertEqual(order, sorted(order))

    def test_the_first_play_is_the_stop_and_changes_nothing(self):
        first = yaml.safe_load((PLAYBOOKS / "site.yml").read_text())[0]
        self.assertTrue(first["any_errors_fatal"])
        self.assertNotIn("roles", first)
        self.assertEqual([next(key for key in task if key.startswith("ansible.")) for task in first["tasks"]], ["ansible.builtin.assert", "ansible.builtin.debug"])
        self.assertTrue(all(task["tags"] == ["always"] for task in first["tasks"]))

    def test_each_one_takes_its_hosts_from_the_group_in_the_list(self):
        for name, group in RUNS.items():
            for entry in yaml.safe_load((PLAYBOOKS / name).read_text()):
                hosts = str((entry.get("vars") or {}).get("base_hosts") or entry.get("hosts") or group)
                with self.subTest(playbook=name, hosts=hosts):
                    self.assertTrue(hosts in (group, "localhost") or f"else '{group}' }}}}" in hosts or f"default('{group}')" in hosts)

    def test_a_secret_that_one_of_them_reads_is_there_before_the_run_starts(self):
        """Otherwise it would stop halfway. make fetches what site-converge declares first, and doesn't start without it."""
        declared = re.search(r"^(?:[a-z -]* )?site-converge(?: [a-z -]*)?: private export GRUMPYLAB_SECRETS = .*?\$\((certificates_token)\)\)$",
                             (ROOT / "Makefile").read_text(), re.M)
        self.assertRegex((ROOT / "Makefile").read_text(), rf"(?m)^{declared[1]} = .*,CERT_GET_PUT_DNS_TOKEN\)$")
        def files(name):
            text = (PLAYBOOKS / name).read_text()
            yield name, text
            for task in re.findall(r"(?:include|import)_tasks: (tasks/\S+[.]yml)", text):
                yield task, (PLAYBOOKS / task).read_text()
        for name in RUNS:
            for file, text in files(name):
                with self.subTest(playbook=name, file=file):
                    self.assertEqual([line for line in re.findall(r".*ansible\.builtin\.env.*", text) if "TMPDIR" not in line and "'CERT_GET_PUT_DNS_TOKEN'" not in line], [])


@unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-playbook is needed")
class RunTests(unittest.TestCase):
    def plays(self, name, *args):
        """(name, hosts, tasks) of each play that has a host."""
        found = []
        for option in ("--list-hosts", "--list-tasks"):
            result = play(INVENTORY, name, option, *args)
            self.assertEqual(result.returncode, 0, result.stderr)
            found.append(re.split(r"^\s+play #\d+ ", result.stdout, flags=re.M)[1:])
        self.assertEqual(len(found[0]), len(found[1]))
        shown = []
        for hosts, tasks in zip(*found):
            names = re.findall(r"^      (\S+)$", hosts, re.M)
            if names:
                shown.append((tasks.splitlines()[0], names, re.findall(r"^      (\S.*)$", tasks, re.M)))
        return shown

    def test_a_host_gets_what_the_playbooks_own_runs_give_it(self):
        for host in ("app01", "runner01", "infra01", "kube-wk01", "workbench01"):
            with self.subTest(host=host):
                whole = self.plays("site.yml", "--limit", host)
                self.assertEqual({name for _, names, _ in whole for name in names}, {host})
                alone = [found for name in RUNS for found in self.plays(name, "--limit", host)]
                self.assertEqual(whole[1:], alone)

    def refused(self, *args):
        """A run on this machine. No task of the playbooks has the tag, so only the checks would run if it went on."""
        with tempfile.TemporaryDirectory() as tmp:
            inventory = Path(tmp) / "hosts.yml"
            inventory.write_text(yaml.safe_dump({"all": {"children": {
                "managed_linux": {"hosts": {"here": {}, "there": {}, "node": {}}}, "proxmox": {"hosts": {"node": {}}}, "podman_hosts": {"hosts": {"here": {}}},
                "opnsense": {"hosts": {"fw": {}}}}}}))
            result = play(inventory, "site.yml", "-c", "local", "--tags", "nothing", "-e", "ansible_become=false", *args)
        return result.returncode, " ".join(result.stdout.split()), result.stdout

    def test_it_runs_only_with_one_managed_host_as_the_limit(self):
        for limit, says in ((None, "not without a limit."), ("all", "not all."), ("managed_linux", "not managed_linux."), ("podman_hosts", "not podman_hosts."),
                            ("here,there", "not here,there."), ("here:there", "not here:there."), ("all:!there", "not all:!there."), ("he*", "not he*."),
                            ("here,typo01", "not here,typo01."), ("fw", "not fw."), ("node", "make proxmox-converge PROXMOX_LIMIT=node")):
            with self.subTest(limit=limit):
                status, said, raw = self.refused(*(["--limit", limit] if limit else []))
                self.assertNotEqual(status, 0, raw)
                self.assertIn(says, said)
                self.assertEqual(len(re.findall(r"^PLAY \[", raw, re.M)), 1, "nothing may run after the refusal: " + raw)

    def test_it_says_first_what_the_host_gets_and_what_it_leaves_out(self):
        status, said, raw = self.refused("--limit", "here")
        self.assertEqual(status, 0, raw)
        self.assertIn("here gets, in this order: converge-base.yml, converge-podman-host.yml", said)
        self.assertRegex(said, r"Left out, with their reasons: converge-podman-firewall.yml \(it arms a way back .*; deploy-podman-services.yml \(")
        self.assertLess(raw.index("gets, in this order"), raw.index("PLAY [Converge the base]"))
        status, said, raw = self.refused("--limit", "there")
        self.assertEqual(status, 0, raw)
        self.assertIn("there gets, in this order: converge-base.yml", said)
        self.assertIn("Left out, with their reasons: nothing", said)

    def said_for(self, host, physical=None):
        """The message for a host of an inventory that has no group for DNS or directory servers, as an installation's may not."""
        file = Path(os.environ["GRUMPYLAB_CONFIG_DIR"]) / "hosts/infra/infra-physical.yaml"
        if physical:
            file.write_text(yaml.safe_dump({"infra_physical_hosts": physical}))
            self.addCleanup(file.unlink, missing_ok=True)
        with tempfile.TemporaryDirectory() as tmp:
            inventory = Path(tmp) / "hosts.yml"
            inventory.write_text(yaml.safe_dump({"all": {"children": {
                "managed_linux": {"hosts": {name: {} for name in ("infra01", "infra02", "dns09", "app01")}}, "dhcp_servers": {"hosts": {"infra01": {}, "infra02": {}}}}}}))
            result = play(inventory, "site.yml", "-c", "local", "--tags", "nothing", "-e", "ansible_become=false", "--limit", host)
        return " ".join(result.stdout.split("PLAY [Converge the base]")[0].split())

    def test_dns_and_directory_servers_are_named_without_a_group_for_them(self):
        """Nobody may take a rebuilt server for finished while it has neither."""
        for host in ("infra01", "infra02"):  # dns-primary and ldap, dns-secondary and ldap
            with self.subTest(host=host):
                said = self.said_for(host)
                self.assertIn(f"{host} gets, in this order: converge-base.yml, converge-dhcp-server.yml", said)
                self.assertIn("converge-dns-server.yml (it finds its hosts itself", said)
                self.assertIn("ON A NEW SERVER IT GOES FIRST, before DHCP: make dns-server-converge", said)
                self.assertIn("converge-identity-server.yml (it finds its hosts itself", said)
        self.assertIn("Left out, with their reasons: nothing", self.said_for("app01"))
        # A physical secondary; the directory playbook doesn't read that file, so neither does this message for its role.
        said = self.said_for("dns09", [{"name": "dns09", "roles": ["dns-secondary", "ldap"]}])
        self.assertIn("converge-dns-server.yml (", said)
        self.assertNotIn("converge-identity-server.yml", said)

    def test_the_roles_are_those_that_the_two_playbooks_look_for(self):
        for name in ("converge-dns-server.yml", "converge-identity-server.yml"):
            first = str(yaml.safe_load((PLAYBOOKS / name).read_text())[0])
            self.assertEqual(sorted(set(re.findall(r"'roles', 'contains', '([a-z-]+)'", first))), sorted(LEAVES_OUT[name]["roles"]), name)

    def test_the_make_target_takes_one_name_only(self):
        for given, status in (("", 2), ("a,b", 2), ("all:!b", 2), ("*", 2), ("app01", 0)):
            with self.subTest(given=given):
                made = subprocess.run(["make", "-n", "site-converge", f"SITE_HOST={given}"], cwd=ROOT, capture_output=True, text=True, check=False,
                                      env={**os.environ, "GRUMPYLAB_ENV_FILE": os.devnull})
                self.assertEqual(made.returncode, 0, made.stderr)
                guard = next(line for line in made.stdout.splitlines() if "Usage: make site-converge" in line)
                self.assertEqual(subprocess.run(["bash", "-c", guard], capture_output=True, check=False).returncode != 0, status != 0)
                self.assertIn(f'site.yml --limit "{given}"', made.stdout)


if __name__ == "__main__":
    unittest.main()
