"""The sandbox host VM as its outer node sees it: age, power and firewall.

The host is disposable, has a maximum lifetime, and shuts itself down when
nobody uses it (docs/specifications/technical-specification.md#agent-sandbox). These checks
therefore read the outer node's API, which answers while the host is off, as
`sandbox-operator`. That identity can start the host, but not change it.

The limits come from outer.lifetime in metadata/config/private/agent-sandbox.yaml.
They keep agents to the rules; they are not a security boundary.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import time
from typing import Callable

from proxmox_config import Config, api_for, node_api
from pve_api import ApiError, TaskError

OPERATOR = "sandbox-operator"
# A host that has been up this long answers, or something is wrong with it.
BOOT_SECONDS = 300
START_TIMEOUT = 600


class HostError(RuntimeError):
    pass


def built_at(meta: str | None) -> dt.datetime | None:
    """When the VM was created, from its `meta` setting.

    Proxmox VE gives a clone a new `rtime` (milliseconds) and keeps it through
    a rollback. `ctime` (seconds) is copied from the template, so it is only the
    fallback: it can make a host look older than it is, never younger.
    """
    values = dict(part.split("=", 1) for part in (meta or "").split(",") if "=" in part)
    for key, scale in (("rtime", 1000), ("ctime", 1)):
        if values.get(key, "").isdigit():
            return dt.datetime.fromtimestamp(int(values[key]) / scale, dt.timezone.utc)
    return None


class SandboxHost:
    def __init__(self, api, node: str, config: Config, *, probe: Callable[[], object] | None = None,
                 datacenter: Callable[[], dict] | None = None, now: Callable[[], dt.datetime] | None = None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                 log: Callable[[str], None] = print):
        self.api = api
        self.config = config
        self.outer = config.sandbox["outer"]
        self.name = self.outer["name"]
        self.path = f"/nodes/{node}/qemu/{self.outer['vmid']}"
        self.node = node
        self.probe = probe  # one request to the host's own API; raises while it does not answer
        self.datacenter = datacenter  # the outer node's datacenter firewall options
        self.now = now or (lambda: dt.datetime.now(dt.timezone.utc))
        self.sleep, self.clock, self.log = sleep, clock, log
        self._built: dt.datetime | None = None

    # Age ---------------------------------------------------------------------

    @property
    def built(self) -> dt.datetime:
        if self._built is None:
            self._built = built_at((self.api.get(f"{self.path}/config") or {}).get("meta"))
        if self._built is None:
            raise HostError(f"the age of {self.name} is unknown: its VM has no creation time")
        return self._built

    @property
    def age_days(self) -> int:
        return (self.now() - self.built).days

    def _day(self, key: str) -> dt.datetime:
        return self.built + dt.timedelta(days=self.outer["lifetime"][key])

    @property
    def rebuild_due(self) -> dt.datetime:
        return self._day("max_days")

    def age_warning(self) -> str | None:
        if self.now() >= self.rebuild_due:
            return (f"{self.name} is {self.age_days} days old: it takes no new guests until it is rebuilt "
                    "(docs/runbooks/agent-sandbox.md#rebuild-the-sandbox-host)")
        if self.now() >= self._day("warn_days"):
            return (f"{self.name} is {self.age_days} days old: from {self.rebuild_due:%Y-%m-%d %H:%M}Z it takes no new "
                    "guests; plan its rebuild (docs/runbooks/agent-sandbox.md#rebuild-the-sandbox-host)")
        return None

    def check_new_guest(self) -> None:
        """Refuse a new guest on a host that is too old or not behind its firewall."""
        if self.now() >= self.rebuild_due:
            raise HostError(self.age_warning())
        wrong = self.firewall_differences()
        if wrong:
            raise HostError(f"no guest may run: the outer firewall of {self.name} differs from agent-sandbox.yaml: "
                            + "; ".join(wrong) + ". Only the operator may change it")
        warning = self.age_warning()
        if warning:
            self.log(f"warning: {warning}")

    def latest_expiry(self) -> dt.datetime:
        """The last moment a guest may live to: one that exists when the host gets too old may still finish."""
        return self.rebuild_due + dt.timedelta(hours=self.config.sandbox["inner"]["ttl"]["max_hours"])

    # Power -------------------------------------------------------------------

    def status(self) -> dict:
        return self.api.get(f"{self.path}/status/current") or {}

    def describe(self) -> str:
        limit = self.outer["lifetime"]["max_days"]
        return (f"{self.name} ({self.outer['vmid']}): {self.status().get('status', 'unknown')}, built "
                f"{self.built:%Y-%m-%d %H:%M}Z, day {self.age_days} of {limit}")

    def ensure_running(self, timeout: float = START_TIMEOUT) -> None:
        """Return once the host's own API answers, starting the host if it is off.

        The host may be on its way down when this is called. It closes its ports
        before it makes its last check (roles/sandbox_host/files/grumpylab-sandbox-idle),
        so an answer here means that it has seen this request and stays up. No
        answer means booting or going down: wait, and start it once it is off.
        """
        deadline = self.clock() + timeout
        problem, waiting = "", False
        while True:
            status = self.status()
            if status.get("status") == "running":
                try:
                    self.probe()
                    if waiting:
                        self.log(f"{self.name} answers")
                    return
                except (ApiError, OSError) as exc:
                    if isinstance(exc, ApiError) and exc.status < 500 and status.get("uptime", 0) > BOOT_SECONDS:
                        raise  # it is up and refuses the request; waiting does not help
                    problem = str(exc)
                if not waiting:
                    self.log(f"{self.name} does not answer yet; waiting")
            else:
                self.log(f"starting {self.name}, which is powered down")
                try:
                    self.api.call("POST", self.node, f"{self.path}/status/start")
                except (ApiError, TaskError) as exc:
                    problem = str(exc)  # often another session that started it at the same moment
            waiting = True
            if self.clock() >= deadline:
                raise HostError(f"{self.name} did not answer within {timeout:.0f}s: {problem}")
            self.sleep(5)

    # Outer firewall ----------------------------------------------------------

    def firewall_differences(self) -> list[str]:
        """What differs between the live outer firewall and agent-sandbox.yaml (the Terraform root's input)."""
        want, wrong = self.outer["firewall"], []
        if int((self.datacenter() or {}).get("enable") or 0) != 1:
            wrong.append("the datacenter firewall is off, so no VM rule applies")
        net0 = str((self.api.get(f"{self.path}/config") or {}).get("net0", ""))
        if "firewall=1" not in net0.split(","):
            wrong.append("net0 is not behind the firewall")
        options = self.api.get(f"{self.path}/firewall/options") or {}
        for key, value in {"enable": 1, "policy_in": want["input_policy"], "policy_out": want["output_policy"],
                           "ipfilter": 1, "macfilter": 1, "dhcp": 0}.items():
            if str(options.get(key)) != str(value):
                wrong.append(f"option {key} is {options.get(key, 'not set')}, not {value}")
        address = str(ipaddress.ip_interface(self.outer["network"]["address"]).ip)
        for name, members in {"sandbox-blocked": want["blocked_destinations"], "ipfilter-net0": [address]}.items():
            try:
                entries = self.api.get(f"{self.path}/firewall/ipset/{name}") or []
            except ApiError:
                wrong.append(f"the set {name} is missing")
                continue
            if {(e.get("cidr"), bool(e.get("nomatch"))) for e in entries} != {(m, False) for m in members}:
                wrong.append(f"the set {name} has other members")
        rules = sorted(self.api.get(f"{self.path}/firewall/rules") or [], key=lambda rule: rule.get("pos", 0))
        if [_rule(rule) for rule in rules if rule.get("enable")] != self._expected_rules():
            wrong.append("the rules are different")
        return wrong

    def _expected_rules(self) -> list[tuple]:
        """The rules of iac/terraform/environments/agent-sandbox/main.tf, in order."""
        want = self.outer["firewall"]
        jumps = ",".join(self.config.jump_sources())
        resolvers = ",".join(self.outer["network"]["dns_servers"])
        rules = [{"type": "in", "action": "ACCEPT", "proto": "tcp", "dport": port, "source": jumps}
                 for port in want["inbound_tcp_ports"]]
        rules += [{"type": "out", "action": "ACCEPT", "proto": proto, "dport": 53, "dest": resolvers}
                  for proto in ("udp", "tcp")]
        rules.append({"type": "out", "action": "DROP", "dest": "+sandbox-blocked"})
        rules += [{"type": "out", "action": "ACCEPT", **service} for service in want["outbound_internet"]]
        return [_rule(rule) for rule in rules]


# Everything in a rule that decides what it matches. A key that the expected rules do not use makes them differ.
RULE_KEYS = ("type", "action", "macro", "iface", "proto", "sport", "dport", "icmp-type")


def _rule(rule: dict) -> tuple:
    return (*(str(rule.get(key) or "") for key in RULE_KEYS),
            *(tuple(sorted(str(rule.get(key) or "").split(","))) for key in ("source", "dest")))


def sandbox_host(config: Config, **options) -> SandboxHost:
    """The configured sandbox host, with its live APIs."""
    outer = config.sandbox["outer"]
    node = config.hypervisor(outer["target"])["name"]
    inner = config.target("sandbox")

    def probe() -> None:
        api_for(inner, timeout=10).get(f"/nodes/{inner.node}/qemu")

    return SandboxHost(node_api(config, outer["target"], OPERATOR), node, config, probe=probe,
                       datacenter=lambda: node_api(config, outer["target"], "agent-ro").get("/cluster/firewall/options"),
                       **options)
