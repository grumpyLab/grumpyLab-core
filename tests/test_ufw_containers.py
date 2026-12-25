"""The host firewall and containers: the rules, what is refused, and what the role writes."""

from pathlib import Path
import sys
import unittest

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "orchestration/ansible/roles/ufw_firewall"
sys.path.insert(0, str(ROLE / "filter_plugins"))
import ufw_containers as containers  # noqa: E402

NETWORKS = [{"name": "podman", "interface": "podman0", "subnet": "10.88.0.0/16"}]
WEB = {"name": "web", "network": "podman", "port": 8080, "container_port": 80, "from": ["192.0.2.0/24"]}
HEX = containers.COMMENT.encode().hex()
# As ufw wrote them on a Debian 13 guest, with this role's comment.
OUT = f"### tuple ### route:allow any any 0.0.0.0/0 any 10.88.0.0/16 in_podman0 comment={HEX}"
IN = f"### tuple ### route:allow tcp 80 10.88.0.0/16 any 192.0.2.0/24 out_podman0 comment={HEX}"


def running(name="web", networks=("podman",), ports=()):
    """As `podman ps --format json` shows a container."""
    return {"Names": [name], "Networks": list(networks), "Ports": [
        {"host_ip": ip, "host_port": outside, "container_port": inside, "range": count, "protocol": proto}
        for ip, outside, inside, count, proto in ports] or None}


class RuleTests(unittest.TestCase):
    def test_nothing_is_forwarded_by_default(self):
        defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
        self.assertEqual((defaults["ufw_container_networks"], defaults["ufw_container_ports"]), ([], []))
        self.assertEqual(defaults["ufw_default_policies"]["routed"], "deny")
        self.assertEqual(containers.ufw_container_rules([], []), [])

    def test_the_rule_names_the_port_inside_and_the_containers_interface(self):
        self.assertEqual(containers.ufw_container_rules(NETWORKS, [WEB]), [
            {"interface_in": "podman0", "from_ip": "10.88.0.0/16", "to_ip": "any", "proto": "any", "port": "any"},
            {"interface_out": "podman0", "from_ip": "192.0.2.0/24", "to_ip": "10.88.0.0/16", "proto": "tcp", "port": "80"}])

    def test_every_rule_is_bound_to_a_container_interface(self):
        # Otherwise the host would pass packets between its own networks.
        for rule in containers.ufw_container_rules(NETWORKS, [WEB, {**WEB, "name": "dns", "proto": "udp", "container_port": 53}]):
            self.assertEqual([rule.get("interface_in"), rule.get("interface_out")].count("podman0"), 1)

    def test_what_is_there_is_neither_missing_nor_stale(self):
        wanted = containers.ufw_container_rules(NETWORKS, [WEB])
        self.assertEqual(containers.ufw_container_missing(f"{OUT}\n{IN}\n", wanted), [])
        self.assertEqual(containers.ufw_container_stale(f"{OUT}\n{IN}\n", wanted), [])
        self.assertEqual(containers.ufw_container_missing(OUT, wanted), wanted[1:])
        self.assertEqual(containers.ufw_container_stale(f"{OUT}\n{IN}\n", wanted[:1]), wanted[1:])

    def test_other_rules_are_never_touched(self):
        other = IN.replace(HEX, b"by hand".hex())
        plain = "### tuple ### allow tcp 22 0.0.0.0/0 any 0.0.0.0/0 in"
        self.assertEqual(containers.ufw_container_stale(f"{other}\n{plain}\n", []), [])

    def test_the_comment_is_the_roles(self):
        tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        adding = next(task for task in tasks if task["name"].startswith("Let containers out"))
        self.assertEqual(adding["community.general.ufw"]["comment"], containers.COMMENT)


class SettingsTests(unittest.TestCase):
    def errors(self, ports, networks=NETWORKS) -> str:
        return "\n".join(containers.ufw_container_errors(networks, ports))

    def test_good_ones(self):
        self.assertEqual(self.errors([WEB, {**WEB, "name": "dns", "proto": "udp", "container_port": 53, "from": ["198.51.100.4/32"]}]), "")

    def test_wrong_ones(self):
        for change, message in (({"from": []}, "from lists"), ({"from": ["everyone"]}, "from lists"), ({"port": 0}, "give name"), ({"port": True}, "give name"),
                                ({"proto": "icmp"}, "give name"), ({"network": "other"}, "is no named container network"), ({"extra": 1}, "give name")):
            with self.subTest(change):
                self.assertIn(message, self.errors([{**WEB, **change}]))
        for network in ({"name": "podman"}, {**NETWORKS[0], "subnet": "10.88.0.1/16"}, {**NETWORKS[0], "interface": "podman0; reboot"}):
            self.assertIn("give name, interface and subnet", self.errors([], [network]))
        self.assertIn("named twice", self.errors([], NETWORKS * 2))

    def test_the_same_port_inside_needs_the_same_networks(self):
        admin = {**WEB, "name": "admin", "port": 9090, "from": ["198.51.100.4/32"]}
        self.assertIn("web has the same port 80 inside", self.errors([WEB, admin]))
        self.assertEqual(self.errors([WEB, {**admin, "from": WEB["from"]}]), "")
        self.assertEqual(self.errors([WEB, {**admin, "network": "second"}], NETWORKS + [{"name": "second", "interface": "podman1", "subnet": "10.89.0.0/24"}]), "")

    def test_ansibles_own_numbers(self):
        self.assertEqual(self.errors([{**WEB, "port": type("Marked", (int,), {})(8080)}]), "")


class UnnamedTests(unittest.TestCase):
    def unnamed(self, *found, networks=NETWORKS, ports=(WEB,)):
        return containers.ufw_container_unnamed(list(found), networks, list(ports))

    def test_named_containers_are_fine(self):
        self.assertEqual(self.unnamed(running(ports=[("", 8080, 80, 1, "tcp")]), running("asker")), [])

    def test_a_network_that_isnt_named(self):
        self.assertEqual(self.unnamed(running("asker"), networks=[], ports=[]), ["asker: its network podman isn't named"])

    def test_a_published_port_that_isnt_named(self):
        for port in (("", 8081, 80, 1, "tcp"), ("", 8080, 81, 1, "tcp"), ("", 8080, 80, 1, "udp"), ("192.0.2.9", 8081, 80, 1, "tcp")):
            self.assertEqual(len(self.unnamed(running(ports=[port]))), 1, port)
        self.assertEqual(self.unnamed(running(ports=[("", 8080, 80, 2, "tcp")])), ["web: its published port 8081/tcp (inside 81) isn't named"])

    def test_what_the_firewall_doesnt_cut_off(self):
        self.assertEqual(self.unnamed(running(ports=[("127.0.0.1", 8099, 80, 1, "tcp")])), [])  # for the host itself
        self.assertEqual(self.unnamed(running("onhost", networks=()), networks=[], ports=[]), [])  # on the host's network
        self.assertEqual(containers.ufw_container_unnamed(None, [], []), [])


class RoleTests(unittest.TestCase):
    def sysctl(self, **values) -> str:
        env = jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True)
        defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
        return env.from_string((ROLE / "templates/ufw-sysctl.conf.j2").read_text()).render({**defaults, **values})

    def test_forwarding_is_on_only_for_containers(self):
        self.assertEqual([line for line in self.sysctl().splitlines() if "ip_forward" in line], ["net/ipv4/ip_forward=0"])
        self.assertEqual([line for line in self.sysctl(ufw_container_networks=NETWORKS).splitlines() if "ip_forward" in line], ["net/ipv4/ip_forward=1"])

    def test_the_refusal_comes_before_any_change(self):
        first = yaml.safe_load((ROLE / "tasks/main.yml").read_text())[0]
        self.assertEqual(first["ansible.builtin.include_tasks"], "check-containers.yml")
        self.assertNotIn("when", first)

    def test_the_playbooks_pass_what_the_configuration_names(self):
        play = yaml.safe_load((ROOT / "orchestration/ansible/playbooks/converge-firewall-and-mounts.yml").read_text())[-1]
        role = next(role for role in play["roles"] if isinstance(role, dict) and role["role"] == "ufw_firewall")
        check = yaml.safe_load((ROOT / "orchestration/ansible/playbooks/validate-podman-services.yml").read_text())[0]["tasks"][-1]["vars"]
        for name in ("networks", "ports"):
            self.assertIn(f"podman_services.podman_container_{name}", role[f"ufw_container_{name}"])
            self.assertIn(f"podman_container_{name}", check[f"ufw_container_{name}"])

    def test_checking_and_validating_change_nothing(self):
        modules = set()

        def read(tasks):
            for task in tasks:
                if "block" in task:
                    read(task["block"])
                    continue
                module = next(key for key in task if key.startswith("ansible.builtin."))
                modules.add(module)
                if module in ("ansible.builtin.command", "ansible.builtin.shell"):
                    self.assertIs(task["changed_when"], False, task["name"])

        for name in ("check-containers", "validate-containers"):
            read(yaml.safe_load((ROLE / f"tasks/{name}.yml").read_text()))
        self.assertLessEqual(modules, {f"ansible.builtin.{name}" for name in ("assert", "stat", "command", "shell", "slurp", "include_tasks")})


if __name__ == "__main__":
    unittest.main()
