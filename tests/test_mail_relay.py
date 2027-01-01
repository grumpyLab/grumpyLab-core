"""The hosts' mail relay: the settings' validator, and what the role renders for exim4 and postfix."""

import copy
from pathlib import Path
import re
import sys
import tempfile
import unittest

import jinja2
import yaml

import ansible_play

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import mail_config  # noqa: E402

ROLE = ROOT / "orchestration/ansible/roles/mail_relay"
PLAYBOOK = ROOT / "orchestration/ansible/playbooks/converge-mail-relay.yml"
# The tests' own invented configuration (tests/config), never this installation's.
CONFIG = ROOT / "tests/config"


class ValidatorTests(unittest.TestCase):
    def setUp(self):
        inventory = yaml.safe_load((CONFIG / mail_config.INVENTORY).read_text())
        self.relays, self.managed = (mail_config.members(inventory, group) for group in ("mail_relays", "managed_linux"))
        self.mail = copy.deepcopy(yaml.safe_load((CONFIG / mail_config.CONFIG).read_text())["mail"])

    def refused(self, message: str):
        self.assertIn(message, "\n".join(mail_config.errors(self.mail, self.relays, self.managed)))

    def test_the_test_configuration_is_valid(self):
        self.assertEqual(mail_config.validate(CONFIG), [])
        self.assertIn("app01", self.relays)
        self.assertIn("node01", self.managed)  # through the child group proxmox

    def test_a_configuration_without_mail_is_valid(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(mail_config.validate(Path(folder)), [])

    def test_every_host_sends_or_is_left_out(self):
        self.managed.add("new01")
        self.refused("new01 is neither in the group mail_relays nor in left_out")
        self.relays.add("workbench01")
        self.refused("workbench01 is in the group mail_relays and in left_out")
        self.relays.add("stray01")
        self.refused("stray01 is in mail_relays but not in managed_linux")
        self.mail["left_out"] = {"workbench02": "", "gone01": "why"}
        self.refused("left_out.workbench02: say why")
        self.refused("left_out.gone01: managed_linux has no such host")

    def test_wrong_values(self):
        for key, value, message in (("hub", {}, "hub: give name"), ("hub", {"name": "mail01"}, "hub: give name"),
                                    ("hub", {"name": "a.example.net", "port": "25"}, "hub.port"), ("hub", {"name": "a.example.net", "password": "x"}, "hub: give name"),
                                    ("root_to", "root", "root_to"), ("root_to", "a@example.net, b@example.net", "root_to"),
                                    ("password", "x", "use only")):
            with self.subTest(key=key, value=value):
                self.setUp()
                self.mail[key] = value
                self.refused(message)

    def test_only_container_networks_may_send_through_a_host(self):
        for settings, message in (({"address": "10.88.0.1"}, "give address"), ({"address": "10.88.0.1", "network": "10.0.0.0/8"}, "too wide"),
                                  ({"address": "10.88.0.1", "network": "0.0.0.0/0"}, "too wide"), ({"address": "10.89.0.1", "network": "10.88.0.0/16"}, "isn't in"),
                                  ({"address": "a", "network": "b"}, "must be IPv4")):
            with self.subTest(settings):
                self.mail["containers"] = {"app01": settings}
                self.refused(message)
        self.mail["containers"] = {"workbench01": {"address": "10.88.0.1", "network": "10.88.0.0/16"}}
        self.refused("containers.workbench01: isn't in the group mail_relays")


class RoleTests(unittest.TestCase):
    VALUES = {"mail_relay_hub": "mail01.lab.example.net", "mail_relay_hub_port": 25, "mail_relay_hostname": "app01.lab.example.net",
              "mail_relay_container_addresses": [], "mail_relay_container_networks": []}
    CONTAINERS = {"mail_relay_container_addresses": ["10.88.0.1"], "mail_relay_container_networks": ["10.88.0.0/16"]}

    def exim(self, **values) -> dict[str, str]:
        env = jinja2.Environment(undefined=jinja2.StrictUndefined)
        text = env.from_string((ROLE / "templates/update-exim4.conf.conf.j2").read_text()).render({**self.VALUES, **values})
        return dict(re.findall(r"(?m)^(\w+)='(.*)'$", text))

    def postfix(self, **values) -> dict[str, str]:
        env = jinja2.Environment(undefined=jinja2.StrictUndefined)
        settings = yaml.safe_load((ROLE / "vars/main.yml").read_text())["mail_relay_postfix_settings"]
        return {key: env.from_string(value).render({**self.VALUES, **values}) for key, value in settings.items()}

    def test_everything_goes_to_the_hub(self):
        exim = self.exim()
        self.assertEqual((exim["dc_eximconfig_configtype"], exim["dc_smarthost"]), ("smarthost", "mail01.lab.example.net::25"))
        self.assertEqual(self.postfix()["relayhost"], "[mail01.lab.example.net]:25")
        # "Local only", as a Proxmox node has it, refuses everything that leaves the host.
        self.assertEqual((self.postfix()["default_transport"], self.postfix()["relay_transport"]), ("smtp", "relay"))

    def test_nobody_else_can_use_the_relay(self):
        exim, postfix = self.exim(), self.postfix()
        self.assertEqual((exim["dc_local_interfaces"], exim["dc_relay_nets"], exim["dc_relay_domains"]), ("127.0.0.1", "", ""))
        self.assertEqual((postfix["inet_interfaces"], postfix["mynetworks"], postfix["inet_protocols"]), ("127.0.0.1", "127.0.0.0/8", "ipv4"))

    def test_the_hosts_containers_can(self):
        exim, postfix = self.exim(**self.CONTAINERS), self.postfix(**self.CONTAINERS)
        self.assertEqual((exim["dc_local_interfaces"], exim["dc_relay_nets"]), ("127.0.0.1 ; 10.88.0.1", "10.88.0.0/16"))
        # postfix doesn't start with an address there that doesn't exist yet; it gets a service of its own.
        self.assertEqual((postfix["inet_interfaces"], postfix["mynetworks"]), ("127.0.0.1", "127.0.0.0/8, 10.88.0.0/16"))
        self.assertIn("{{ item }}:smtp inet n - n - - smtpd", (ROLE / "tasks/postfix.yml").read_text())

    def test_no_encryption_is_offered_on_the_machine_itself(self):
        """A program that checks certificates refuses the relay's own, and then sends nothing (core#411)."""
        tasks = yaml.safe_load((ROLE / "tasks/exim4.yml").read_text())
        [macros] = [task for task in tasks if task.get("ansible.builtin.copy", {}).get("dest") == "/etc/exim4/exim4.conf.localmacros"]
        self.assertRegex(macros["ansible.builtin.copy"]["content"], r"(?m)^tls_advertise_hosts =$")
        self.assertEqual(macros["notify"], "Restart the relay")
        self.assertEqual(self.postfix()["smtpd_tls_security_level"], "none")

    def test_every_run_looks_that_the_relay_runs(self):
        last = yaml.safe_load((ROLE / "tasks/main.yml").read_text())[-1]
        self.assertEqual((last["ansible.builtin.systemd_service"]["state"], last["when"]), ("started", "not ansible_check_mode"))

    def test_the_visible_sender_is_the_host(self):
        self.assertEqual(self.exim()["dc_hide_mailname"], "false")
        self.assertEqual((self.postfix()["myhostname"], self.postfix()["myorigin"]), ("app01.lab.example.net", "$myhostname"))

    def test_the_program_of_each_kind_of_host(self):
        chosen = yaml.safe_load((ROLE / "defaults/main.yml").read_text())["mail_relay_program"]
        for family, groups, wanted in (("Debian", ["cloud_vms"], "exim4"), ("Debian", ["proxmox"], "postfix"), ("RedHat", [], "postfix")):
            self.assertEqual(jinja2.Template(chosen).render(ansible_facts={"os_family": family}, group_names=groups), wanted)
        for program in ("exim4", "postfix"):
            self.assertTrue((ROLE / f"tasks/{program}.yml").exists())

    def test_the_playbooks_never_turn_a_firewall_on(self):
        for name in ("converge-mail-relay.yml", "converge-mail-hub.yml"):
            play = yaml.safe_load((PLAYBOOK.parent / name).read_text())[-1]
            self.assertNotIn("ufw_firewall", str(play["roles"]))
            included = [task["ansible.builtin.include_role"] for task in play["pre_tasks"] if "ansible.builtin.include_role" in task]
            self.assertEqual(included, [{"name": "ufw_firewall", "tasks_from": "own-rules"}])

    @unittest.skipUnless(ansible_play.AVAILABLE, "needs ansible-core")
    def test_the_relay_needs_its_settings_before_it_changes_anything(self):
        first = yaml.safe_load(PLAYBOOK.read_text())[-1]["pre_tasks"][0]
        asked = ansible_play.Condition(first["ansible.builtin.assert"]["that"])
        said = ansible_play.play_render([({}, asked), ({"mail": None}, asked), ({"mail": {"hub": {}}}, asked)])
        self.assertEqual((first["when"], said), ("not mail_sandbox", [(True, False), (True, False), (True, True)]))

    def test_taking_the_kernel_setting_back_overrules_nobody(self):
        block = next(task for task in yaml.safe_load((ROLE / "tasks/main.yml").read_text()) if "block" in task)["block"]
        self.assertEqual(block[0]["ansible.builtin.file"], {"path": "/etc/sysctl.d/60-mail-relay.conf", "state": "absent"})
        pattern = block[1]["ansible.builtin.command"]["argv"][3].replace("[[:space:]]", r"\s")
        for line, wanted in (("net.ipv4.ip_nonlocal_bind=1", True), (" net/ipv4/ip_nonlocal_bind = 1", True), ("net.ipv4.ip_nonlocal_bind = 0", False), ("# net.ipv4.ip_nonlocal_bind = 1", False)):
            self.assertEqual(bool(re.search(pattern, line)), wanted, line)
        self.assertEqual(block[2]["when"], "mail_relay_others.stdout | length == 0")

    def test_a_guest_never_gets_the_real_hub(self):
        play = yaml.safe_load(PLAYBOOK.read_text())[-1]
        role = play["roles"][0]
        real = {"hub": {"name": "real.example.net"}, "root_to": "real@example.net"}
        for key in ("mail_relay_hub", "mail_relay_root_to"):
            self.assertNotIn("real", jinja2.Template(role[key]).render(mail_sandbox=True, mail=real))
            self.assertIn("real", jinja2.Template(role[key]).render(mail_sandbox=False, mail=real))


if __name__ == "__main__":
    unittest.main()
