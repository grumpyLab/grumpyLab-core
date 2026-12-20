"""Render the secondary's serial check in validate-dns-server.yml: only dig's
exit 9 (no server reached) is a primary that is down, which is reported and
skips the comparison; exit 0 compares the serials, and any other exit fails."""

from pathlib import Path
import unittest

import yaml

try:
    from ansible.parsing.dataloader import DataLoader
    from ansible.template import Templar, trust_as_template
except ImportError:  # pragma: no cover - the toolbox has ansible-core 2.19+
    Templar = None

PLAYBOOK = Path(__file__).resolve().parents[1] / "orchestration/ansible/playbooks/validate-dns-server.yml"
SOA = "ns1.zone.example. admin.zone.example. {serial} 3600 600 86400 300"


def trusted(value):
    if isinstance(value, str):
        return trust_as_template(value)
    if isinstance(value, dict):
        return {k: trusted(v) for k, v in value.items()}
    if isinstance(value, list):
        return [trusted(v) for v in value]
    return value


@unittest.skipUnless(Templar, "ansible-core is needed")
class PrimaryDownTests(unittest.TestCase):
    def setUp(self):
        tasks = {}
        for play in yaml.safe_load(PLAYBOOK.read_text()):
            for task in play.get("tasks") or []:
                tasks.setdefault(task.get("name"), task)
        self.report = tasks["Report a primary that does not answer"]
        self.check = tasks["Assert the secondary serves its primaries' serial"]

    def render(self, expression, rc, stdout="", local="7"):
        variables = {
            "dns_server_my_role": "secondary",
            "item": {"rc": rc, "stdout": stdout, "stderr": "", "item": [{"name": "zone.example"}, "192.0.2.53"]},
            "dns_server_soa_answer": {"results": [{"item": {"name": "zone.example"}, "stdout": SOA.format(serial=local)}]},
        }
        variables["dns_server_local_serial"] = self.check["vars"]["dns_server_local_serial"]
        return Templar(loader=DataLoader(), variables=trusted(variables)).template(trust_as_template(expression))

    def when(self, task, rc):
        return self.render("{{ " + task["when"] + " }}", rc)

    def passes(self, rc, stdout=""):
        return all(self.render("{{ " + that + " }}", rc, stdout) for that in self.check["ansible.builtin.assert"]["that"])

    def test_only_exit_9_is_a_primary_that_is_down(self):
        self.assertTrue(self.when(self.report, 9))
        self.assertFalse(self.when(self.check, 9))
        for rc in (0, 1, 10):
            with self.subTest(rc=rc):
                self.assertFalse(self.when(self.report, rc))
                self.assertTrue(self.when(self.check, rc))

    def test_exit_0_compares_the_serials(self):
        self.assertTrue(self.passes(0, SOA.format(serial=7)))
        self.assertFalse(self.passes(0, SOA.format(serial=8)))
        self.assertFalse(self.passes(0, ""))  # REFUSED or SERVFAIL: an answer without a SOA

    def test_any_other_exit_fails_with_digs_message(self):
        for rc in (1, 10):
            with self.subTest(rc=rc):
                self.assertFalse(self.passes(rc))
                message = self.render(self.check["ansible.builtin.assert"]["fail_msg"], rc)
                self.assertIn(f"failed (exit {rc})", message)


if __name__ == "__main__":
    unittest.main()
