"""Lifetime, power and firewall checks of the sandbox host (scripts/sandbox_host.py)."""

import datetime as dt
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from proxmox_config import Config  # noqa: E402
from pve_api import ApiError  # noqa: E402
from sandbox_host import HostError, SandboxHost, built_at  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
# The tests' own invented configuration (tests/config), never this installation's.
CONFIG = ROOT / "tests/config"
BUILT = dt.datetime(2026, 12, 9, 21, 46, 39, tzinfo=dt.timezone.utc)
# The sandbox host's own value: ctime is its template's, 17 hours earlier.
META = f"creation-qemu=11.1.3,ctime=1796792705,rtime={int(BUILT.timestamp()) * 1000},uid=vijc2mkyllxkmykusb47"


class FakeOuter:
    """The outer node's API for one VM. `script` is what each status read finds."""

    def __init__(self, config, script=("running",)):
        outer = config.sandbox["outer"]
        self.prefix = f"/nodes/hv01/qemu/{outer['vmid']}"
        self.script, self.starts, self.start_error, self.uptime = list(script), 0, None, 1000
        want = outer["firewall"]
        dns = ",".join(outer["network"]["dns_servers"])
        jump = ",".join(config.jump_sources())
        rules = [dict(type="in", action="ACCEPT", proto="tcp", dport=str(p), source=jump) for p in want["inbound_tcp_ports"]]
        rules += [dict(type="out", action="ACCEPT", proto=p, dport="53", dest=dns) for p in ("udp", "tcp")]
        rules += [dict(type="out", action="DROP", dest="+sandbox-blocked")]
        rules += [dict(type="out", action="ACCEPT", **s) for s in want["outbound_internet"]]
        self.data = {
            "/config": {"meta": META, "net0": "virtio=02:00:00:00:00:01,bridge=vmbr0,firewall=1"},
            "/firewall/options": dict(enable=1, policy_in="DROP", policy_out="DROP", ipfilter=1, macfilter=1, dhcp=0),
            "/firewall/rules": [dict(rule, pos=i, enable=1, comment="x") for i, rule in enumerate(rules)],
            "/firewall/ipset/sandbox-blocked": [{"cidr": c} for c in want["blocked_destinations"]],
            "/firewall/ipset/ipfilter-net0": [{"cidr": "192.0.2.70"}],
        }

    def get(self, path, params=None):
        path = path.removeprefix(self.prefix)
        if path == "/status/current":
            state = self.script.pop(0) if len(self.script) > 1 else self.script[0]
            return {"status": state, "uptime": self.uptime}
        if path not in self.data:
            raise ApiError("GET", path, 500, "no such set")
        return self.data[path]

    def call(self, method, node, path, params=None, timeout=0):
        assert (method, path) == ("POST", f"{self.prefix}/status/start"), (method, path)
        self.starts += 1
        if self.start_error:
            raise self.start_error


class HostTests(unittest.TestCase):
    def setUp(self):
        self.config = Config(ROOT, CONFIG)
        self.now, self.time, self.logs, self.datacenter = BUILT, 0.0, [], {"enable": 1}

    def host(self, api=None, probe=lambda: None):
        self.api = api or FakeOuter(self.config)
        return SandboxHost(self.api, "hv01", self.config, probe=probe, datacenter=lambda: self.datacenter,
                           now=lambda: self.now, sleep=self.sleep, clock=lambda: self.time, log=self.logs.append)

    def sleep(self, seconds):
        self.time += seconds

    def test_age_is_the_build_not_the_template(self):
        self.assertEqual(built_at(META), BUILT)
        self.assertEqual(built_at("ctime=1796792705"), dt.datetime(2026, 12, 9, 5, 5, 5, tzinfo=dt.timezone.utc))
        self.assertIsNone(built_at(None))
        host = self.host()
        self.api.data["/config"]["meta"] = "creation-qemu=11.1.3"
        with self.assertRaisesRegex(HostError, "age .* unknown"):
            host.check_new_guest()

    def test_lifetime(self):
        host = self.host()
        self.now = BUILT + dt.timedelta(days=24, hours=23)
        host.check_new_guest()
        self.assertEqual(self.logs, [])
        self.now = BUILT + dt.timedelta(days=25)
        host.check_new_guest()
        self.assertIn("plan its rebuild", self.logs[0])
        self.now = BUILT + dt.timedelta(days=30)
        with self.assertRaisesRegex(HostError, "30 days old: it takes no new guests"):
            host.check_new_guest()
        self.assertEqual(host.latest_expiry(), BUILT + dt.timedelta(days=33))

    def test_no_guest_without_the_firewall(self):
        def rules(api):
            return api.data["/firewall/rules"]

        changes = {
            "datacenter": lambda api: self.datacenter.update(enable=0),
            "net0": lambda api: api.data["/config"].update(net0="virtio=AA,bridge=vmbr0"),
            "option enable": lambda api: api.data["/firewall/options"].pop("enable"),
            "policy_out": lambda api: api.data["/firewall/options"].update(policy_out="ACCEPT"),
            "sandbox-blocked has": lambda api: api.data["/firewall/ipset/sandbox-blocked"].pop(),
            "ipfilter-net0 is missing": lambda api: api.data.pop("/firewall/ipset/ipfilter-net0"),
            "rules": lambda api: rules(api)[4].update(enable=0),
            "rules ": lambda api: rules(api)[0].pop("source"),
            "rules  ": lambda api: (rules(api)[4].update(pos=9), None),
            "rules   ": lambda api: rules(api).clear(),
        }
        self.host().check_new_guest()
        for words, change in changes.items():
            with self.subTest(words):
                self.datacenter = {"enable": 1}
                host = self.host()
                change(self.api)
                with self.assertRaisesRegex(HostError, words.strip()):
                    host.check_new_guest()

    def test_a_running_host_is_not_started(self):
        self.host().ensure_running()
        self.assertEqual((self.api.starts, self.logs), (0, []))

    def test_a_stopped_host_is_started_and_waited_for(self):
        answers = iter([OSError("refused"), ApiError("GET", "/", 595, "no"), None])

        def probe():
            result = next(answers)
            if result:
                raise result

        host = self.host(FakeOuter(self.config, ["stopped", "running"]), probe)
        self.api.uptime = 5
        host.ensure_running()
        self.assertEqual(self.api.starts, 1)

    def test_a_host_that_is_going_down_is_started_once_it_is_off(self):
        """The command arrives after the idle check closed the ports."""
        def probe():
            if not self.api.starts:
                raise ConnectionResetError("reset")

        host = self.host(FakeOuter(self.config, ["running", "running", "stopped", "running"]), probe)
        host.ensure_running()
        self.assertEqual(self.api.starts, 1)

    def test_two_sessions_start_it_at_once(self):
        host = self.host(FakeOuter(self.config, ["stopped", "running"]))
        self.api.start_error = ApiError("POST", "start", 500, "VM is locked")
        host.ensure_running()

    def test_waiting_ends(self):
        def refused():
            raise ApiError("GET", "/", 401, "bad token")

        host = self.host(probe=refused)
        with self.assertRaises(ApiError):  # up for long: an answer, not a boot
            host.ensure_running()
        self.api.uptime = 10
        with self.assertRaisesRegex(HostError, "within 60s.*bad token"):
            host.ensure_running(timeout=60)


if __name__ == "__main__":
    unittest.main()
