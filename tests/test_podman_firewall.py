"""A container host's firewall comes on only with every service's rule, and goes off again unless a new login has checked it
(orchestration/ansible/playbooks/converge-podman-firewall.yml, core#450)."""

import datetime
import importlib.util
import json
from pathlib import Path
import subprocess
import unittest

import yaml

import ansible_play
import configuration  # the configuration the tests are given

ROOT = Path(__file__).resolve().parents[1]
PLAYBOOKS = ROOT / "orchestration/ansible/playbooks"
TASKS = ROOT / "orchestration/ansible/roles/ufw_firewall/tasks"


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


RULES = load(TASKS.parent / "filter_plugins/ufw_rules.py")
WATCHER = load(PLAYBOOKS / "filter_plugins/lab_watcher.py")
SS = """LISTEN 0 128 0.0.0.0:22 0.0.0.0:* users:(("sshd",pid=1,fd=3))
LISTEN 0 128 [::]:22 [::]:* users:(("sshd",pid=1,fd=4))
LISTEN 0 511 0.0.0.0:443 0.0.0.0:* users:(("nginx",pid=2,fd=5))
LISTEN 0 4096 0.0.0.0%lo:53 0.0.0.0:*
LISTEN 0 4096 127.0.0.53%lo:53 0.0.0.0:* users:(("systemd-resolve",pid=3,fd=1))
LISTEN 0 4096 *:5355 *:* users:(("systemd-resolve",pid=3,fd=2))
LISTEN 0 20 127.0.0.1:25 0.0.0.0:* users:(("exim4",pid=4,fd=1))
LISTEN 0 20 [::1]:25 [::]:* users:(("exim4",pid=4,fd=2))
LISTEN 0 4096 0.0.0.0:8088 0.0.0.0:* users:(("conmon",pid=5,fd=5))
"""
ADDED = "Added user rules (see 'ufw status' for running firewall):\nufw allow OpenSSH\n"


class Listeners(unittest.TestCase):
    def unnamed(self, added="", ports=(), listening=SS.replace("0.0.0.0%lo:53", "127.0.0.1:54")):
        return RULES.ufw_unnamed_listeners(listening, ADDED + added, [{"port": port} for port in ports], [5355])

    def test_what_no_rule_names_is_said_with_its_program(self):
        self.assertEqual(self.unnamed(), ["443 (nginx)", "8088 (conmon)"])

    def test_a_rule_in_each_of_ufws_forms_names_it(self):
        for rule in ("ufw allow from 192.0.2.0/24 to any port 443 proto tcp comment 'lab watcher (watcher.yaml)'", "ufw allow 443/tcp", "ufw allow 443",
                     "ufw limit from any to 192.0.2.5 port 443 proto tcp", "ufw allow 440:450/tcp", "ufw allow in 80,443/tcp"):
            self.assertEqual(self.unnamed(rule + "\n", [8088]), [], rule)

    def test_a_rule_that_doesnt_let_it_in_names_nothing(self):
        for rule in ("ufw allow from 192.0.2.0/24 to any port 443 proto udp", "ufw deny 443/tcp", "ufw allow out 443/tcp", "ufw allow 443/udp",
                     "ufw route allow in on podman0 to any port 443 proto tcp", "ufw allow 44/tcp comment 'to any port 443 proto tcp'"):
            self.assertEqual(self.unnamed(rule + "\n", [8088]), ["443 (nginx)"], rule)

    def test_without_ssh_even_that_is_unnamed(self):
        self.assertIn("22 (sshd)", RULES.ufw_unnamed_listeners(SS, "", [], [5355]))


class Watcher(unittest.TestCase):
    def answer(self, **checks):
        return json.dumps([{"key": key.replace("_", "-"), "results": [{"success": good, "timestamp":
                            datetime.datetime.fromtimestamp(at, datetime.UTC).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")}]} for key, (good, at) in checks.items()])

    def test_only_what_worked_before_and_has_no_good_answer_since_counts(self):
        before = self.answer(a=(True, 100), b=(True, 100), c=(False, 100), d=(True, 100), e=(True, 100))
        now = self.answer(a=(True, 300), b=(False, 300), c=(False, 300), d=(True, 150))
        self.assertEqual(WATCHER.watcher_worse(now, before, 200), ["b", "d", "e"])
        self.assertEqual(WATCHER.watcher_worse("no answer", before, 200), ["a", "b", "d", "e"])


class Playbooks(unittest.TestCase):
    def play(self, name, title):
        return next(play for play in yaml.safe_load((PLAYBOOKS / name).read_text()) if play["name"] == title)

    def test_the_way_back_is_armed_first_and_the_firewall_comes_on_last(self):
        play = self.play("converge-podman-firewall.yml", "Converge the container host's firewall")
        self.assertEqual([task["ansible.builtin.include_role"]["tasks_from"] for task in play["pre_tasks"][1:] if "ansible.builtin.include_role" in task], ["state", "way-back"])
        names = [task["name"] for task in play["tasks"][-1]["block"]]
        on = next(name for name in names if name.startswith("Turn it on"))
        self.assertLess(names.index("Refuse to cut off a service that no rule names"), names.index(on))
        self.assertLess(names.index("Add the watcher's rule"), names.index("Refuse to cut off a service that no rule names"))
        self.assertNotIn("when", play["tasks"][-1]["block"][names.index(on)])  # turn-on.yml looks again itself

    @unittest.skipUnless(ansible_play.AVAILABLE, "needs Ansible (run in the toolbox)")
    def test_ssh_on_an_agent_host_is_open_only_for_its_list(self):
        play = self.play("converge-podman-firewall.yml", "Converge the container host's firewall")
        role, listed = play["roles"][0], ansible_play.Condition(play["pre_tasks"][0]["block"][1]["ansible.builtin.assert"]["that"])
        for group, given, everyone in (("agent_hosts", ["192.0.2.1", "192.0.2.2"], 0), ("agent_hosts", None, 0), ("podman_hosts", ["192.0.2.1"], 1)):
            known = {**play["vars"], "inventory_hostname": "one", "group_names": [group], "agent_host_firewall_ssh_from": given}
            wanted = given or [] if group == "agent_hosts" else []
            rules, program, runs = ansible_play.play_render([(known, role["ufw_firewall_rules"]), (known, role["ufw_firewall_application_rules"]), (known, listed)])
            self.assertEqual([(rule["port"], rule["from_ip"]) for rule in rules[1]], [(22, source) for source in wanted], rules)
            self.assertEqual((len(program[1]), runs), (everyone, (True, bool(wanted))))

    @unittest.skipUnless(ansible_play.AVAILABLE, "needs Ansible (run in the toolbox)")
    def test_an_address_that_leaves_the_list_goes_last_and_a_way_back_waits_only_then(self):
        play = self.play("converge-podman-firewall.yml", "Converge the container host's firewall")
        *_, note, arm = play["pre_tasks"]
        self.assertEqual(arm["when"], "not ansible_check_mode and (not ufw_firewall_is_on or ufw_firewall_way_back_waiting)")
        self.assertEqual(play["tasks"][-1]["block"][-1]["when"], "ssh_closes_last")
        self.assertIn("ufw_stale_rules(ssh_rules, 'ssh (agent-hosts.yaml)')", play["vars"]["ssh_closing"])
        now = "".join(f"### tuple ### allow tcp 22 0.0.0.0/0 any {source} in comment={b'ssh (agent-hosts.yaml)'.hex()}\n" for source in ("192.0.2.1", "192.0.2.2"))
        cases = []
        for sources, on, waiting, last in ((["192.0.2.1"], True, False, True), (["192.0.2.2", "192.0.2.1", "192.0.2.3"], True, False, False),
                                            (["192.0.2.1"], True, True, False), (["192.0.2.1"], False, False, False)):
            closing = RULES.ufw_stale_rules(now, [{"port": 22, "proto": "tcp", "from_ip": source} for source in sources], "ssh (agent-hosts.yaml)")
            cases.append(({"ufw_firewall_is_on": on, "ufw_firewall_way_back_waiting": waiting, "ssh_closing": closing}, note["ansible.builtin.set_fact"]["ssh_closes_last"], last))
        self.assertEqual(ansible_play.play_render([case[:2] for case in cases]), [(True, case[2]) for case in cases])

    def test_the_role_itself_never_turns_it_on_here(self):
        """What was read at the start may be long past: a way back may have turned the firewall off meanwhile."""
        play = self.play("converge-podman-firewall.yml", "Converge the container host's firewall")
        self.assertIs(play["roles"][0]["ufw_firewall_leave_state"], True)
        last = yaml.safe_load((TASKS / "main.yml").read_text())[-1]
        self.assertIn("state", last["community.general.ufw"])
        self.assertEqual(last["when"], "not ufw_firewall_leave_state | bool")

    def test_it_comes_on_only_with_a_way_back_that_has_its_whole_time(self):
        look, arm, on = yaml.safe_load((TASKS / "turn-on.yml").read_text())
        self.assertEqual(look["ansible.builtin.include_tasks"], "state.yml")  # anew, not what the run's start saw
        self.assertEqual(arm["when"], "not ansible_check_mode and (not ufw_firewall_is_on or ufw_firewall_way_back_waiting)")
        # Armed, then noted, and only then on: a run that breaks off anywhere leaves a way back and its time behind.
        self.assertEqual(arm["block"][0]["ansible.builtin.include_tasks"], "way-back.yml")
        self.assertEqual(arm["block"][1]["ansible.builtin.file"]["path"], "/var/lib/ufw-way-back/on")
        self.assertEqual(on["community.general.ufw"], {"state": "enabled"})

    def test_a_timer_that_does_not_run_stops_it(self):
        tasks = yaml.safe_load((TASKS / "way-back.yml").read_text())
        start = next(n for n, task in enumerate(tasks) if "ansible.builtin.systemd_service" in task)
        self.assertEqual(tasks[start]["ansible.builtin.systemd_service"]["state"], "restarted")
        self.assertEqual(tasks[start + 1]["ansible.builtin.systemd_service"], {"name": "ufw-way-back.timer"})  # only asks
        self.assertEqual(tasks[-1]["ansible.builtin.assert"]["that"], "(ufw_firewall_way_back_runs.status | default({})).ActiveState | default('') == 'active'")

    def test_the_timers_file_says_whether_a_way_back_waits(self):
        """Not the note of the time: a run may have broken off before or after it."""
        self.assertIn("path: /etc/systemd/system/ufw-way-back.timer", (TASKS / "state.yml").read_text())
        service = (TASKS / "way-back.yml").read_text()
        self.assertIn("ExecStartPost=/bin/rm -f /etc/systemd/system/ufw-way-back.timer", service)
        self.assertIn("Restart=on-failure", service)
        tasks = yaml.safe_load((TASKS / "way-back-check.yml").read_text())
        refusal = next(task for task in tasks if task["name"] == "Stop when nobody knows when that was")
        self.assertEqual(refusal["ansible.builtin.assert"]["that"], "not ufw_firewall_way_back_waiting or ufw_firewall_way_back_on.stat.exists")
        self.assertEqual([task["when"] for task in tasks if "when" in task], ["ufw_firewall_way_back_waiting"] * 2)
        end = yaml.safe_load((TASKS / "way-back-end.yml").read_text())
        self.assertEqual([task["name"] for task in end[1:4]], ["Stop its timer", "Read whether the firewall is still on", "Stop if it has gone off meanwhile"])

    def test_a_preview_counts_the_rules_it_would_add(self):
        self.assertIn("ufw_firewall_closed_ports + (ufw_firewall_planned_ports if ansible_check_mode else [])", (TASKS / "listeners.yml").read_text())

    def test_only_the_last_play_of_the_validation_takes_the_way_back_away(self):
        plays = yaml.safe_load((PLAYBOOKS / "validate-podman-firewall.yml").read_text())
        ends = [n for n, play in enumerate(plays) if "way-back-end" in json.dumps(play)]
        self.assertEqual(ends, [len(plays) - 1])
        checks = json.dumps(plays[0])
        for needed in ("way-back-check", "listeners", "validate-containers"):
            self.assertIn(needed, checks)

    def test_the_timer_starts_at_boot_and_needs_nobody(self):
        text = (TASKS / "way-back.yml").read_text()
        for needed in ("WantedBy=timers.target", "OnActiveSec=", "enabled: true", "/etc/systemd/system/"):
            self.assertIn(needed, text)


class Make(unittest.TestCase):
    def shown(self, *arguments):
        configuration.live_copy(self)
        return subprocess.run(["make", "-n", "--no-print-directory", *arguments], cwd=ROOT, capture_output=True, text=True)

    def test_a_converge_ends_with_the_check_in_a_run_of_its_own(self):
        out = self.shown("podman-firewall-converge", "LIMIT=app01").stdout
        self.assertLess(out.index("converge-podman-firewall.yml"), out.index("validate-podman-firewall.yml"))
        self.assertEqual(out.count("ansible-playbook -i"), 2)

    def test_a_preview_doesnt_check(self):
        out = self.shown("podman-firewall-converge", "LIMIT=app01", "ANSIBLE_CHECK=1").stdout
        self.assertIn("--check --diff", out)
        self.assertNotIn("validate-podman-firewall.yml", out)

    def test_it_needs_one_host(self):
        configuration.live_copy(self)
        for value in ("", "app01,app02", "podman_hosts:!app02"):
            for target in (["podman-firewall-converge"], ["validate", "SERVICE=podman-firewall"], ["proxmox-converge"], ["proxmox-backup-jobs"]):
                done = subprocess.run(["make", *target, f"LIMIT={value}", "-o", "ansible-keys-prepare"], cwd=ROOT, capture_output=True, text=True)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("Usage: make", done.stderr)
