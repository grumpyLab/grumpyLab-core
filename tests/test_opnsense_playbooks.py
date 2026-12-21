"""Render the expressions in validate-opnsense.yml with Ansible's templating and sample
API payloads, so the checks are exercised without a firewall. The payload shapes follow
the OPNsense API and must be confirmed against the live release."""

from pathlib import Path
import unittest

import yaml

try:
    from ansible.parsing.dataloader import DataLoader
    from ansible.template import Templar, trust_as_template
except ImportError:  # pragma: no cover - the toolbox has ansible-core 2.19+
    Templar = None

ROOT = Path(__file__).resolve().parents[1]
PLAYBOOKS = ROOT / "orchestration/ansible/playbooks"
# The tests' own invented configuration (tests/config), never this installation's.
METADATA = ROOT / "tests/config/hosts/firewalls/firewall-pair.yaml"


def trusted(value):
    if isinstance(value, str):
        return trust_as_template(value)
    if isinstance(value, dict):
        return {k: trusted(v) for k, v in value.items()}
    if isinstance(value, list):
        return [trusted(v) for v in value]
    return value


def render(variables, expression):
    return Templar(loader=DataLoader(), variables=trusted(variables)).template(trusted(expression))


def vip_rows(state, extra=()):
    rows = [{"subnet": f"{a['address']}/24", "vhid": str(a["vhid"]), "status": state}
            for a in yaml.safe_load(METADATA.read_text())["vip"]["addresses"]]
    return {"rows": rows + list(extra)}


@unittest.skipUnless(Templar, "ansible-core is needed")
class BootstrapTests(unittest.TestCase):
    def test_the_bootstrap_converges_the_firewall_pair_not_a_placeholder(self):
        plays = yaml.safe_load((PLAYBOOKS / "bootstrap.yml").read_text())
        imports = [play.get("ansible.builtin.import_playbook") for play in plays]
        self.assertIn("configure-opnsense.yml", imports)
        for play in plays:
            if play.get("hosts") == "opnsense":
                self.assertNotIn("ansible.builtin.debug", str(play.get("tasks")), play["name"])


class ValidateOpnsenseTests(unittest.TestCase):
    def setUp(self):
        [self.play] = yaml.safe_load((PLAYBOOKS / "validate-opnsense.yml").read_text())
        self.tasks = {t["name"]: t for t in self.play["tasks"]}
        self.vars = {**yaml.safe_load(METADATA.read_text()), **self.play["vars"]}

    def var(self, name, **extra):
        return render({**self.vars, **extra}, "{{ " + name + " }}")

    def index(self, payload):
        expression = self.tasks["Index the VIP status by address"]["ansible.builtin.set_fact"]["opnsense_validate_vips"]
        return render({"opnsense_validate_vip_response": {"json": payload}}, expression)

    def test_node_lookup_and_expected_state(self):
        self.assertEqual(self.var("opnsense_validate_node", inventory_hostname="fw01b")["ansible_endpoint"],
                         "192.0.2.3")
        self.assertFalse(self.var("opnsense_validate_node", inventory_hostname="fw01c"))
        self.assertEqual(self.var("opnsense_validate_master"), "fw01a")
        self.assertEqual(self.var("opnsense_validate_expected_state", inventory_hostname="fw01a"), "MASTER")
        self.assertEqual(self.var("opnsense_validate_expected_state", inventory_hostname="fw01b"), "BACKUP")

    def test_placeholders_come_from_metadata(self):
        self.assertEqual(self.var("opnsense_validate_placeholders"), ["198.18.2.1"])

    def test_vip_index_and_state_check(self):
        that = self.tasks["Check each metadata VIP holds the expected CARP state"]["ansible.builtin.assert"]["that"]
        vips = self.index(vip_rows("master"))
        self.assertEqual(vips["192.0.2.1"], "MASTER")

        def ok(vips, state, address="192.0.2.1"):
            return render({"opnsense_validate_vips": vips, "opnsense_validate_expected_state": state,
                           "item": {"address": address}}, "{{ " + that + " }}")
        self.assertTrue(ok(vips, "MASTER"))
        self.assertFalse(ok(vips, "BACKUP"))
        self.assertFalse(ok(self.index({"rows": []}), "MASTER"))
        self.assertEqual(self.index({}), {})

    def test_placeholder_check(self):
        that = self.tasks["Check no placeholder address is implemented"]["ansible.builtin.assert"]["that"]
        clean = self.index(vip_rows("BACKUP"))
        leaked = self.index(vip_rows("BACKUP", [{"subnet": "198.18.2.1/24", "status": "BACKUP"}]))
        self.assertTrue(render({"opnsense_validate_vips": clean, "item": "198.18.2.1"}, "{{ " + that + " }}"))
        self.assertFalse(render({"opnsense_validate_vips": leaked, "item": "198.18.2.1"}, "{{ " + that + " }}"))

    def test_gateway_check(self):
        task = self.tasks["Check no gateway is down"]
        expression = task["vars"]["opnsense_validate_down_gateways"]

        def down(items):
            return render({**self.vars, "opnsense_validate_gateway_response": {"json": {"items": items}}}, expression)
        self.assertEqual(down([{"name": "WAN_GW", "status": "none"}]), [])
        self.assertEqual(down([{"name": "WAN_GW", "status": "none"}, {"name": "LAN_GW", "status": "down"}]),
                         ["LAN_GW"])

    def test_every_request_is_a_verified_get(self):
        for task in self.play["tasks"]:
            uri = task.get("ansible.builtin.uri")
            if uri:
                self.assertEqual(uri["method"], "GET", task["name"])
                self.assertTrue(uri["validate_certs"], task["name"])
                self.assertIn("ca_path", uri, task["name"])

    def test_configure_validates_then_compares_the_aliases(self):
        plays = yaml.safe_load((PLAYBOOKS / "configure-opnsense.yml").read_text())
        self.assertEqual([p.get("ansible.builtin.import_playbook") for p in plays],
                         ["validate-opnsense.yml", "opnsense-aliases.yml"])


if __name__ == "__main__":
    unittest.main()
