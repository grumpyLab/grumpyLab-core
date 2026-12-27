"""The host firewall and containers: the rules, what is refused, and what the role writes."""

from pathlib import Path
import re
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
        self.assertEqual((defaults["ufw_firewall_container_networks"], defaults["ufw_firewall_container_ports"]), (None, None))
        self.assertEqual(defaults["ufw_firewall_default_policies"]["routed"], "deny")
        self.assertEqual(containers.ufw_container_rules([], []), [])
        self.assertEqual(containers.ufw_container_before([], []), "")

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

    def test_a_single_machine_is_the_same_with_or_without_its_prefix(self):
        for source in ("192.0.2.9", "192.0.2.9/32"):
            wanted = containers.ufw_container_rules(NETWORKS, [{**WEB, "from": [source]}])
            stored = IN.replace("192.0.2.0/24", "192.0.2.9")
            self.assertEqual((containers.ufw_container_stale(stored, wanted), containers.ufw_container_missing(f"{OUT}\n{stored}", wanted)), ([], []))

    def test_what_comes_before_the_rules(self):
        both = NETWORKS + [{"name": "second", "interface": "podman1", "subnet": "10.89.0.0/24"}]
        lines = containers.ufw_container_before(both, [WEB]).splitlines()
        self.assertEqual(lines[:2], [":ufw-containers - [0:0]", "-A ufw-before-forward -j ufw-containers"])
        # New connections into each network only through a published port.
        for name in ("podman0", "podman1"):
            drop = f"-A ufw-containers ! -i {name} -o {name} -m conntrack --ctstate NEW -m conntrack ! --ctstate DNAT -j DROP"
            self.assertLess(lines.index(drop), min(lines.index(f"-A ufw-containers {side} {name} -j RETURN") for side in ("-i", "-o")))
        # Without a container on either side nothing is forwarded, pings included.
        self.assertEqual(lines[-1], "-A ufw-containers -j DROP")
        self.assertLess(max(lines.index(line) for line in lines if line.endswith("RETURN")), len(lines) - 1)

    def test_another_container_network_needs_a_name_too(self):
        both = NETWORKS + [{"name": "second", "interface": "podman1", "subnet": "10.89.0.0/24"}]
        closed = "-A ufw-containers -i podman1 -o podman0 -m conntrack --ctstate NEW -j DROP"
        lines = containers.ufw_container_before(both, [WEB]).splitlines()
        self.assertIn(closed, lines)
        self.assertFalse([line for line in lines if "--dport" in line])
        lines = containers.ufw_container_before(both, [{**WEB, "from": ["10.89.0.0/24"]}]).splitlines()
        opened = "-A ufw-containers -i podman1 -o podman0 -s 10.89.0.0/24 -p tcp --dport 80 -m conntrack --ctstate DNAT -j RETURN"
        self.assertLess(lines.index(opened), lines.index(closed))
        self.assertLess(lines.index(closed), lines.index("-A ufw-containers -i podman1 -j RETURN"))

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
        for change, message in (({"from": []}, "from lists"), ({"from": ["everyone"]}, "from lists"), ({"from": ["0.0.0.0/0"]}, "never everyone"), ({"port": 0}, "give name"), ({"port": True}, "give name"),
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
        self.assertEqual(containers.ufw_container_unnamed([], [], []), [])

    def test_a_pod_is_refused(self):
        self.assertEqual(self.unnamed({**running("inpod"), "Pod": "c0ffee"}), ["inpod: is in a pod, which this role doesn't know"])

    def test_names_that_dont_fit_podmans_networks(self):
        # As `podman network ls --format json` shows it.
        listed = [{"name": "podman", "network_interface": "podman0", "subnets": [{"subnet": "10.88.0.0/16", "gateway": "10.88.0.1"}]}]
        self.assertEqual(containers.ufw_container_mismatch(NETWORKS, listed), [])
        self.assertEqual(containers.ufw_container_mismatch([{**NETWORKS[0], "name": "later"}], listed), [])
        for change in ({"interface": "podman1"}, {"subnet": "10.89.0.0/24"}):
            self.assertEqual(len(containers.ufw_container_mismatch([{**NETWORKS[0], **change}], listed)), 1)


class RoleTests(unittest.TestCase):
    def sysctl(self, **values) -> str:
        env = jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True)
        defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
        return env.from_string((ROLE / "templates/ufw-sysctl.conf.j2").read_text()).render({**defaults, "ufw_firewall_named_networks": [], **values})

    def test_forwarding_is_on_only_for_containers(self):
        self.assertEqual([line for line in self.sysctl().splitlines() if "ip_forward" in line], ["net/ipv4/ip_forward=0"])
        self.assertEqual([line for line in self.sysctl(ufw_firewall_named_networks=NETWORKS).splitlines() if "ip_forward" in line], ["net/ipv4/ip_forward=1"])

    def test_the_refusal_comes_before_any_change(self):
        first = yaml.safe_load((ROLE / "tasks/main.yml").read_text())[0]
        self.assertEqual(first["ansible.builtin.include_tasks"], "check-containers.yml")
        self.assertNotIn("when", first)

    def test_the_playbooks_pass_what_the_configuration_names(self):
        play = yaml.safe_load((ROOT / "orchestration/ansible/playbooks/converge-podman-firewall.yml").read_text())[-1]
        role = next(role for role in play["roles"] if isinstance(role, dict) and role["role"] == "ufw_firewall")
        check = yaml.safe_load((ROOT / "orchestration/ansible/playbooks/validate-podman-services.yml").read_text())[0]["tasks"][-1]["vars"]
        for name in ("networks", "ports"):
            self.assertIn(f"podman_container_{name}", role[f"ufw_firewall_container_{name}"])
            self.assertIn(f"podman_container_{name}", check[f"ufw_firewall_container_{name}"])

    def test_the_lines_need_their_place(self):
        tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        place = next(task for task in tasks if task["name"].startswith("Let others reach containers only"))["ansible.builtin.blockinfile"]["insertafter"]
        refusal = yaml.safe_load((ROLE / "tasks/check-containers.yml").read_text())[-1]
        self.assertEqual(re.search(r"search\('\(\?m\)([^']+)'\)", refusal["ansible.builtin.assert"]["that"])[1], place)
        self.assertEqual(refusal["when"], "ufw_firewall_named_networks | length > 0 and ufw_firewall_before_rules.content is defined")

    def test_a_playbook_that_says_nothing_deletes_nothing(self):
        tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        for start in ("Delete rules for containers", "Let others reach containers only"):
            self.assertEqual(next(task for task in tasks if task["name"].startswith(start))["when"], "ufw_firewall_containers_said")
        self.assertEqual(yaml.safe_load((ROLE / "vars/main.yml").read_text())["ufw_firewall_containers_said"], "{{ ufw_firewall_container_networks is not none }}")

    def test_stopped_containers_count_and_silence_is_no_answer(self):
        tasks = yaml.safe_load((ROLE / "tasks/read-containers.yml").read_text())
        self.assertIn(["podman", "ps", "--all", "--format", "json"], next(task for task in tasks if task["name"].startswith("Read the containers"))["loop"])
        env = jinja2.Environment(undefined=jinja2.StrictUndefined)
        env.tests["match"] = lambda text, pattern: re.match(pattern, text) is not None
        check = env.compile_expression(next(task for task in tasks if task["name"].startswith("Require an answer"))["ansible.builtin.assert"]["that"])
        for answers, good in ((["[]", "[{}]"], True), (["", "[]"], False), (["[]", "\n"], False), (["Error: x", "[]"], False)):
            self.assertEqual(check(ufw_firewall_podman_answers={"results": [{"stdout": answer} for answer in answers]}), good, answers)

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

        for name in ("read-containers", "check-containers", "validate-containers"):
            read(yaml.safe_load((ROLE / f"tasks/{name}.yml").read_text()))
        self.assertLessEqual(modules, {f"ansible.builtin.{name}" for name in ("assert", "stat", "command", "slurp", "include_tasks", "set_fact", "debug")})


if __name__ == "__main__":
    unittest.main()
