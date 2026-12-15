"""When the sandbox host may shut itself down (roles/sandbox_host/files/grumpylab-sandbox-idle)."""

import contextlib
import datetime as dt
import io
import importlib.util
import json
from importlib.machinery import SourceFileLoader
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from proxmox_config import Config  # noqa: E402
from sandbox_vms import expiry_tag  # noqa: E402

FILE = ROOT / "orchestration/ansible/roles/sandbox_host/files/grumpylab-sandbox-idle"
sys.dont_write_bytecode = True
_loader = SourceFileLoader("grumpylab_sandbox_idle", str(FILE))
IDLE = importlib.util.module_from_spec(importlib.util.spec_from_loader("grumpylab_sandbox_idle", _loader))
_loader.exec_module(IDLE)
NOW = dt.datetime(2026, 12, 12, 12, 0, tzinfo=dt.timezone.utc)
SETTINGS = {"shutdown_minutes": 60, "vmid_start": 6000, "vmid_end": 6999, "leftover_hours": 6}


def guest(minutes, vmid=6000, **more):
    tag = expiry_tag(NOW + dt.timedelta(minutes=minutes))
    return {"vmid": vmid, "name": f"sbx-{vmid}", "status": "running", "uptime": 90000, "tags": f"sandbox;{tag}", **more}


def state(**changes):
    old = NOW.timestamp() - 7200
    return {"vms": [], "tasks": [], "sessions": [], "connections": [], "last_login": old, "last_request": old,
            "boot": old, **changes}


class DecisionTests(unittest.TestCase):
    def reasons(self, **changes):
        return IDLE.in_use(state(**changes), SETTINGS, NOW.timestamp())

    def test_idle(self):
        self.assertEqual(self.reasons(), [])
        template = {"vmid": 9000, "template": 1, "status": "stopped", "tags": "template"}
        self.assertEqual(self.reasons(vms=[template, guest(-61)]), [])

    def test_guests(self):
        self.assertIn("has time left", self.reasons(vms=[guest(1)])[0])
        self.assertTrue(self.reasons(vms=[guest(600, status="stopped")]))
        self.assertIn("expiry of sbx-6000 30 minutes ago", self.reasons(vms=[guest(-30)]))

    def test_template_jobs_and_leftovers(self):
        build = {"vmid": 9001, "name": "build", "status": "running", "uptime": 600, "tags": "template;img-debian-13"}
        self.assertIn("template job", self.reasons(vms=[build])[0])
        self.assertEqual(self.reasons(vms=[{**build, "uptime": 7 * 3600}]), [])

    def test_activity(self):
        recent = NOW.timestamp() - 59 * 60
        for change in ({"tasks": [{"type": "qmclone"}]}, {"sessions": [{"user": "agent-ro"}]}, {"connections": ["ESTAB"]},
                       {"last_login": recent}, {"last_request": recent}, {"boot": recent},
                       {"last_request": NOW.timestamp() + 500}):  # the clock was set back
            with self.subTest(change):
                self.assertTrue(self.reasons(**change))


class ShutdownTests(unittest.TestCase):
    def run_main(self, states, failing=(), argv=()):
        """Run the check on a sequence of states; return the commands it ran."""
        calls, states = [], iter(states)

        def command(*args):
            calls.append(args)
            if args[0] in failing:
                raise IDLE.subprocess.CalledProcessError(1, args)
            return ""

        with tempfile.NamedTemporaryFile("w", suffix=".json") as settings, \
                mock.patch.multiple(IDLE, SETTINGS=settings.name, read_state=lambda node: next(states), run=command,
                                    block=lambda action: calls.append(("iptables", action)) or True,
                                    going_down=lambda: calls.append(("going down?",)) or True,
                                    reopen=lambda: calls.append(("reopen",))), \
                mock.patch.object(IDLE.time, "sleep"), mock.patch.object(IDLE.time, "time", NOW.timestamp), \
                contextlib.redirect_stdout(io.StringIO()):
            json.dump(SETTINGS, settings)
            settings.flush()
            try:
                IDLE.main(list(argv))
            except IDLE.subprocess.CalledProcessError:
                calls.append(("failed",))
        return calls

    def test_an_idle_host_removes_expired_guests_and_shuts_down(self):
        calls = self.run_main([state(), state(vms=[guest(-61), {"vmid": 6001, "tags": "sandbox", "status": "running"}])])
        self.assertEqual([c[:3] for c in calls], [
            ("iptables", "-I"), ("qm", "stop", "6000"), ("qm", "destroy", "6000"),
            ("systemctl", "poweroff", "--check-inhibitors=yes"), ("going down?",), ("reopen",)])

    def test_the_ports_stay_closed_until_the_shutdown_begins(self):
        answers = iter([False, False, True])
        with mock.patch.object(IDLE, "going_down", lambda: next(answers)), mock.patch.object(IDLE.time, "sleep") as sleep:
            IDLE.wait_until_going_down()
        self.assertEqual(sleep.call_count, 2)
        with mock.patch.object(IDLE, "going_down", return_value=False), mock.patch.object(IDLE.time, "sleep"), \
                self.assertRaises(RuntimeError):
            IDLE.wait_until_going_down()

    def test_a_host_in_use_is_left_alone(self):
        self.assertEqual(self.run_main([state(tasks=[{"type": "qmclone"}])]), [])
        self.assertEqual(self.run_main([state()], argv=["--dry-run"]), [])

    def test_a_command_at_the_last_moment_keeps_the_host_up(self):
        calls = self.run_main([state(), state(last_request=NOW.timestamp(), vms=[guest(-61)])])
        self.assertEqual(calls, [("iptables", "-I"), ("reopen",)])

    def test_a_failure_keeps_the_host_up_with_open_ports(self):
        calls = self.run_main([state(), state()], failing=["systemctl"])
        self.assertEqual(calls[-2:], [("reopen",), ("failed",)])

    def test_the_ports_stay_closed_only_while_the_host_goes_down(self):
        for system, expected in (("stopping", []), ("running", ["-C", "-D", "-C"])):
            calls = []

            def block(action):
                calls.append(action)
                return action == "-D" or calls.count("-C") == 1

            with mock.patch.object(IDLE.subprocess, "run", return_value=mock.Mock(stdout=system)), \
                    mock.patch.object(IDLE, "block", block):
                IDLE.reopen()
            self.assertEqual(calls, expected)

    def test_the_ports_are_the_ones_the_outer_firewall_admits(self):
        ports = Config(ROOT).sandbox["outer"]["firewall"]["inbound_tcp_ports"]
        self.assertEqual(IDLE.PORTS, ",".join(map(str, ports)))


if __name__ == "__main__":
    unittest.main()
