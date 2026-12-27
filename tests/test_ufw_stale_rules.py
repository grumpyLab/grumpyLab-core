from pathlib import Path
import sys
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "orchestration/ansible/roles/ufw_firewall/filter_plugins"))
import ufw_rules  # noqa: E402

MARK = "DNS (dns-server.yaml)"
HEX = MARK.encode().hex()
USER_RULES = f"""*filter
### RULES ###

### tuple ### allow any 22 0.0.0.0/0 any 0.0.0.0/0 OpenSSH - in
-A ufw-user-input -p tcp --dport 22 -j ACCEPT -m comment --comment 'dapp_OpenSSH'

### tuple ### allow tcp 53 0.0.0.0/0 any 192.0.2.0/24 in comment={HEX}
### tuple ### allow udp 53 0.0.0.0/0 any 192.0.2.0/24 in comment={HEX}
### tuple ### allow tcp 53 0.0.0.0/0 any 192.0.2.9 in comment={HEX}
### tuple ### allow udp 53 0.0.0.0/0 any 192.0.2.9 in comment={HEX}
### tuple ### allow tcp 9100 0.0.0.0/0 any 192.0.2.9 in comment={"other".encode().hex()}
### tuple ### allow tcp 8080 0.0.0.0/0 any 192.0.2.9 in

### END RULES ###
"""
WANTED = [
    {"rule": "allow", "port": "53", "proto": p, "from_ip": "192.0.2.0/24", "comment": MARK} for p in ("tcp", "udp")
]


class UfwStaleRuleTests(unittest.TestCase):
    def test_returns_only_unwanted_rules_with_the_comment(self):
        stale = ufw_rules.ufw_stale_rules(USER_RULES, WANTED, MARK)
        self.assertEqual(stale, [
            {"rule": "allow", "proto": p, "port": "53", "to_ip": "any", "from_ip": "192.0.2.9"}
            for p in ("tcp", "udp")
        ])

    def test_host_rules_match_with_or_without_prefix(self):
        wanted = WANTED + [dict(r, from_ip="192.0.2.9/32") for r in WANTED]
        self.assertEqual(ufw_rules.ufw_stale_rules(USER_RULES, wanted, MARK), [])

    def test_nothing_without_a_comment_or_when_all_wanted(self):
        self.assertEqual(ufw_rules.ufw_stale_rules(USER_RULES, WANTED, ""), [])
        wanted = WANTED + [dict(r, from_ip="192.0.2.9") for r in WANTED]
        self.assertEqual(ufw_rules.ufw_stale_rules(USER_RULES, wanted, MARK), [])
        self.assertEqual(ufw_rules.ufw_stale_rules("", WANTED, MARK), [])


class OwnRulesTests(unittest.TestCase):
    def test_the_same_rule_of_somebody_else_is_found(self):
        wanted = [{"port": "53", "proto": "tcp", "from_ip": "192.0.2.0/24"}]
        ours = f"### tuple ### allow tcp 53 0.0.0.0/0 any 192.0.2.0/24 in comment={HEX}"
        self.assertEqual(ufw_rules.ufw_foreign_rules(ours, wanted, MARK), [])
        self.assertEqual(ufw_rules.ufw_foreign_rules(USER_RULES, wanted, MARK), [])
        for line, said in ((ours.replace(HEX, "other".encode().hex()), "allow tcp/53 from 192.0.2.0/24 (other)"),
                           (ours.split(" comment=")[0], "allow tcp/53 from 192.0.2.0/24 (without a comment)"),
                           (ours.replace("allow", "deny"), f"deny tcp/53 from 192.0.2.0/24 ({MARK})")):
            self.assertEqual(ufw_rules.ufw_foreign_rules(line, wanted, MARK), [said])
        # Another port, sender, protocol or destination is another rule for ufw, and both can be there.
        for old, new in (("tcp 53", "tcp 54"), ("192.0.2.0/24", "192.0.2.9"), ("tcp", "udp"), ("53 0.0.0.0/0", "53 192.0.2.53")):
            self.assertEqual(ufw_rules.ufw_foreign_rules(ours.replace(HEX, "ff").replace(old, new), wanted, MARK), [], new)

    def test_it_looks_before_it_adds(self):
        names = [task["name"] for task in yaml.safe_load((ROOT / "orchestration/ansible/roles/ufw_firewall/tasks/own-rules.yml").read_text())]
        self.assertLess(names.index("Refuse to replace somebody else's rule"), names.index("Add this service's rules"))

    def test_a_services_playbook_changes_only_its_own_rules(self):
        tasks = yaml.safe_load((ROOT / "orchestration/ansible/roles/ufw_firewall/tasks/own-rules.yml").read_text())
        changing = [task for task in tasks if "community.general.ufw" in task]
        self.assertEqual(len(changing), 2)
        for task in changing:
            # No state (on, off, reset), no policy, no logging.
            self.assertLessEqual(set(task["community.general.ufw"]), {"rule", "port", "proto", "from_ip", "to_ip", "comment", "delete"})
        modules = {key for task in tasks for key in task if "." in key} - {"community.general.ufw"}
        self.assertEqual(modules, {f"ansible.builtin.{name}" for name in ("stat", "command", "debug", "slurp", "assert")})
        self.assertEqual([task["ansible.builtin.command"] for task in tasks if "ansible.builtin.command" in task], ["ufw status"])
        self.assertIn("ufw_stale_rules(ufw_firewall_rules, ufw_firewall_prune_comment)", changing[1]["loop"])


if __name__ == "__main__":
    unittest.main()
