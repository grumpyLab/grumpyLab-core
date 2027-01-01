"""A physical host as a DNS secondary: hosts/infra/infra-physical.yaml (grumpyLab-core#80)."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import checkout_paths  # noqa: E402
import configuration  # noqa: E402
import dns_server_config  # noqa: E402
import watcher_config  # noqa: E402
from test_bind9_outside_secondaries import acl, render  # noqa: E402

CONFIG = ROOT / "tests/config"
ANSIBLE = ROOT / "orchestration/ansible"
PLAYBOOKS = ANSIBLE / "playbooks"
INVENTORY = "metadata/inventory/private/hosts.yml"
HOST = {"name": "dns03", "fqdn": "dns03.lab.example.net", "roles": ["dns-secondary"], "segment": "primary",
        "address": "192.0.2.55", "host_type": "physical", "location": "home-lab"}


class WithHost(unittest.TestCase):
    def setUp(self):
        self.config = Path(self.enterContext(tempfile.TemporaryDirectory())) / "config"
        shutil.copytree(CONFIG, self.config)
        # A play refuses an example, and these only run on this machine (connection: local).
        (self.config / checkout_paths.MARKER).write_text("# A temporary copy of tests/config for one test.\nexample: false\n")
        self.write([HOST])
        self.manage("dns03")

    def manage(self, *hosts):
        """Add the hosts to managed_linux in the copied inventory."""
        text = (CONFIG / INVENTORY).read_text()
        data = yaml.safe_load(text)
        data["all"]["children"]["managed_linux"]["hosts"].update({host: {"ansible_host": HOST["address"]} for host in hosts})
        (self.config / INVENTORY).write_text(yaml.safe_dump(data))

    def write(self, hosts):
        (self.config / dns_server_config.HOSTS).write_text(yaml.safe_dump({"infra_physical_hosts": hosts}))


class CheckTests(WithHost):
    def errors(self, *hosts):
        self.write(list(hosts))
        return dns_server_config.validate(self.config)[0]

    def test_a_good_host_and_no_file(self):
        self.assertEqual(self.errors(HOST), [])
        self.assertEqual(self.errors({**HOST, "service_addresses": ["192.0.2.13"]}), [])
        self.assertIn("leave the file out until there is a host", self.errors()[0])  # as test_agent_accounts asks of every host file
        (self.config / dns_server_config.HOSTS).unlink()
        self.assertEqual(dns_server_config.validate(self.config)[0], [])
        self.assertEqual(dns_server_config.load_physical(self.config), [])

    def test_each_mistake_is_named(self):
        for change, text in (({"roles": ["dns-primary"]}, "a physical host is a secondary"),
                             ({"roles": ["dns-secondary", "ldap"]}, "a physical host is a secondary"),
                             ({"name": "Dns03"}, "invalid host name"), ({"name": "infra01"}, "the name is used by another machine"),
                             ({"fqdn": "dns03.example.org"}, "must be dns03.lab.example.net"),
                             ({"segment": "nowhere"}, "'nowhere' is not in"), ({"segment": ["primary"]}, "['primary'] is not in"), ({"address": "203.0.113.9"}, "is outside segment primary"),
                             ({"address": "192.0.2.54"}, "192.0.2.54 is used by another machine"), ({"address": None}, "missing address"),
                             ({"address": "x"}, "invalid IPv4 address 'x'"), ({"location": ""}, "missing location"), ({"host_type": "virtual"}, "a VM belongs in hosts/infra/infra-vms.yaml"), ({"host_type": None}, "missing host_type"),
                             ({"service_addresses": ["192.0.2.55"]}, "192.0.2.55 is used by another machine"),
                             ({"service_addresses": "192.0.2.13"}, "must be a list"), ({"vmid": 1055}, "unknown keys vmid")):
            with self.subTest(change=change):
                self.assertTrue(any(text in error for error in self.errors({**HOST, **change})), self.errors({**HOST, **change}))
        self.assertTrue(any("the name is used" in error for error in self.errors(HOST, HOST)))
        for text, said in (("dns_host: []\n", "infra_physical_hosts must be a list"), ("infra_physical_hosts: {a: b}\n", "infra_physical_hosts must be a list"),
                           ("infra_physical_hosts: [dns03]\n", "each host must be a mapping"),
                           ("- dns03\n", "the file must be a mapping with infra_physical_hosts, not a list")):
            (self.config / dns_server_config.HOSTS).write_text(text)
            self.assertTrue(any(said in error for error in dns_server_config.validate(self.config)[0]), text)

    def test_it_belongs_to_managed_linux(self):
        self.manage()
        self.assertTrue(any("it belongs to managed_linux" in error for error in self.errors(HOST)))

    def test_the_layout_knows_the_file(self):
        lines = (ROOT / "metadata/configuration-layout.tsv").read_text().splitlines()
        self.assertIn(f"{dns_server_config.HOSTS}\toptional", lines)

    def test_other_rules_know_its_address(self):
        zone = self.config / "services/dns/zones/lab.example.net.yaml"
        records = yaml.safe_load(zone.read_text())
        zone.write_text(yaml.safe_dump({**records, **{name: {"type": "A", "value": HOST["address"]} for name in ("stale", "ns3")}}))  # ns3 is its own name
        self.assertEqual(self.errors(HOST), ["zone lab.example.net: 'stale' A 192.0.2.55 uses the address of dns03 (hosts/infra)"])

    def test_it_gets_the_next_ns_name(self):
        machines = dns_server_config.load_machines(self.config)
        names = dns_server_config.service_names(machines, "lab.example.net")
        self.assertEqual({name: names[name]["vm"] for name in ("ns1", "ns2", "ns3")}, {"ns1": "infra01", "ns2": "infra02", "ns3": "dns03"})
        self.assertEqual(names["ns3"]["value"], HOST["address"])

    def test_the_watcher_asks_it(self):
        asked = {check["address"] for check in watcher_config.checks(self.config) if check["group"] == "dns"}
        self.assertIn(HOST["address"], asked)


class PlaybookTests(WithHost):
    def run_play(self, tasks, hosts, extra=(), refused=None, **variables):
        """The facts that the tasks leave on each host, or the check that they refuse with this text."""
        root = self.config.parent
        play = {"hosts": "dns_servers", "gather_facts": False, "connection": "local",
                "vars": {"playbook_out": str(root), **variables},
                "vars_files": ["{{ lookup('grumpylab_path', 'metadata/config/private/%s') }}" % name for name in ("agent-sandbox.yaml", "dns-server.yaml")]
                + ["{{ lookup('grumpylab_path', 'hosts/infra/infra-vms.yaml') }}", str(PLAYBOOKS / "vars/dns-machines.yml")],
                "tasks": [*tasks, {"ansible.builtin.copy": {"dest": "{{ playbook_out }}/{{ inventory_hostname }}.json", "mode": "0600", "content":
                    "{{ {'role': dns_server_my_role, 'primaries': dns_server_primaries, 'secondaries': dns_server_secondaries, "
                    "'service': dns_server_service_addresses, 'key_from': dns_server_transfer_key_from} | to_json }}"}}]}
        (root / "play.yml").write_text(yaml.safe_dump([play]))
        (root / "hosts.yml").write_text(yaml.safe_dump({"dns_servers": {"hosts": {host: None for host in hosts}}}))
        run = subprocess.run(["ansible-playbook", "-i", str(root / "hosts.yml"), str(root / "play.yml"), *extra], cwd=ANSIBLE,
                             capture_output=True, text=True, env={**configuration.scrubbed(os.environ), checkout_paths.CONFIG_VARIABLE: str(self.config),
                                                                   "ANSIBLE_FILTER_PLUGINS": str(PLAYBOOKS / "filter_plugins")})
        if refused:
            self.assertNotEqual(run.returncode, 0, run.stdout)
            return self.assertIn(refused, " ".join(run.stdout.split()))
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return {host: json.loads((root / f"{host}.json").read_text()) for host in hosts}

    def settings(self):
        return [{"ansible.builtin.include_tasks": str(PLAYBOOKS / "tasks/dns-server-settings.yml")}]

    def test_the_access_lists_and_notify_follow(self):
        found = self.run_play(self.settings(), ["infra01", "infra02", "dns03"])
        self.assertEqual({host: facts["role"] for host, facts in found.items()}, {"infra01": "primary", "infra02": "secondary", "dns03": "secondary"})
        for facts in found.values():
            self.assertEqual((facts["primaries"], facts["secondaries"], facts["key_from"]), (["192.0.2.53"], ["192.0.2.54", "192.0.2.55"], "infra01"))
        both = {"bind9_server_secondaries": found["infra01"]["secondaries"], "bind9_server_outside_secondaries": []}
        self.assertEqual(acl(render("named.conf.options.j2", **both), "grumpylab-secondaries"), ["192.0.2.54", "192.0.2.55"])
        zones = render("named.conf.local.j2", **both)
        self.assertIn("also-notify { 192.0.2.54; 192.0.2.55; };", zones)
        self.assertRegex(zones, r"allow-transfer \{[^}]*grumpylab-secondaries;")

    def test_without_the_file_nothing_changes(self):
        (self.config / dns_server_config.HOSTS).unlink()
        found = self.run_play(self.settings(), ["infra01", "infra02"])
        self.assertEqual(found["infra01"]["secondaries"], ["192.0.2.54"])

    def test_every_dns_server_gets_the_base(self):
        plays = yaml.safe_load((PLAYBOOKS / "converge-dns-server.yml").read_text())
        base = next(play for play in plays if "converge-base.yml" in str(play.get("ansible.builtin.import_playbook")))
        self.assertEqual(base["vars"]["base_hosts"], next(play for play in plays if "roles" in play)["hosts"])

    def test_service_addresses_need_netplan(self):
        plays = yaml.safe_load((PLAYBOOKS / "converge-dns-server.yml").read_text())
        before = next(play for play in plays if "pre_tasks" in play)["pre_tasks"]
        look, refuse = (next(task for task in before if task["name"].startswith(name)) for name in ("Look for netplan", "Refuse service addresses"))
        self.assertEqual(look["ansible.builtin.stat"]["path"], "/etc/netplan")
        netplan = self.config.parent / "netplan"
        tasks = [*self.settings(), {**look, "ansible.builtin.stat": {"path": str(netplan)}}, refuse]
        self.run_play(tasks, ["dns03"])  # none given: nothing to keep
        self.write([{**HOST, "service_addresses": ["192.0.2.13"]}])
        self.run_play(tasks, ["dns03"], refused="dns03 has service_addresses, and no /etc/netplan")
        netplan.mkdir()
        self.assertEqual(self.run_play(tasks, ["dns03"])["dns03"]["service"], ["192.0.2.13"])

    def test_both_playbooks_take_the_same_list(self):
        for name in ("converge-dns-server.yml", "validate-dns-server.yml"):
            text = (PLAYBOOKS / name).read_text()
            self.assertEqual(text.count("hosts/infra/infra-vms.yaml') }}"), text.count("playbooks/vars/dns-machines.yml') }}"), name)
            self.assertNotRegex(text, r"\binfra_vms \|")


if __name__ == "__main__":
    unittest.main()
