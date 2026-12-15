from pathlib import Path
import sys
import unittest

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


if __name__ == "__main__":
    unittest.main()
