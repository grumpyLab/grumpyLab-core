"""The lab watcher: the checks made from the configuration, its validator, and what the role renders."""

import contextlib
import copy
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock

import jinja2
import yaml

import ansible_play

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import watcher_config  # noqa: E402

rules = watcher_config.rules
ROLE = ROOT / "orchestration/ansible/roles/lab_watcher"
PLAYBOOKS = ROOT / "orchestration/ansible/playbooks"
# The tests' own invented configuration (tests/config), never this installation's.
CONFIG = ROOT / "tests/config"
EMAIL = {"from": "watcher@example.net", "to": "alerts@example.net"}


class Case(unittest.TestCase):
    def setUp(self):
        watcher, self.inventory, self.vms, self.outside = watcher_config._inputs(CONFIG)
        self.watcher = copy.deepcopy(watcher)

    def errors(self) -> str:
        return "\n".join(rules.watcher_errors(self.watcher, self.inventory, self.vms, self.outside))

    def checks(self) -> list[dict]:
        return rules.watcher_checks(self.watcher, self.inventory, self.vms, self.outside)

    def gatus(self) -> dict:
        return rules.watcher_gatus(self.watcher, self.checks())

    def add(self, **values):
        self.watcher["checks"].append({"group": "web", "name": "more", "address": "203.0.113.9", **values})


class CheckTests(Case):
    def test_the_test_configuration_is_valid(self):
        self.assertEqual(watcher_config.validate(CONFIG), [])

    def test_a_configuration_without_a_watcher_is_valid(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(watcher_config.validate(Path(folder)), [])

    def test_the_keys_never_change(self):
        keys = {f"{check['group']}_{check['name']}" for check in self.checks()}
        self.assertLessEqual({"host_app01", "host_nas01", "dns_infra01-inside", "dns_infra01-outside", "directory_infra01",
                              "firewall_fw01a", "web_whoami"}, keys)

    def test_every_host_is_watched_or_left_out(self):
        hosts = {name for members in self.inventory.values() for name in members}
        watched = {check["name"] for check in self.checks() if check["group"] == "host"}
        self.assertEqual(hosts - watched, set(self.watcher["not_watched"]))

    def test_dns_servers_outside_our_management_too(self):
        self.outside = [{"name": "ns3", "address": "198.51.100.13"}]
        found = [check for check in self.checks() if check["address"] == "198.51.100.13"]
        self.assertEqual([(check["name"], check["record"]) for check in found], [("ns3-inside", "A"), ("ns3-outside", "A")])
        del self.watcher["dns"]["outside"]
        self.assertEqual(self.errors(), "")
        self.assertFalse([check for check in self.checks() if check["name"].endswith("-outside")])

    def test_ansible_and_the_offline_check_see_the_same_hosts(self):
        hostvars = {host: {"ansible_host": address} for members in self.inventory.values() for host, address in members.items()}
        groups = {name: list(members) for name, members in self.inventory.items()} | {"ungrouped": []}
        self.assertEqual(rules.watcher_inventory(groups, hostvars), self.inventory)


class ValidatorTests(Case):
    def refused(self, message: str):
        self.assertIn(message, self.errors())

    def test_a_forgotten_host(self):
        self.inventory["managed_other"] = {"new01": "203.0.113.77"}
        self.refused("new01 is neither in watched.groups nor under not_watched")

    def test_a_forgotten_host_in_no_group(self):
        root = self.copied()
        path = root / watcher_config.INVENTORY
        inventory = yaml.safe_load(path.read_text())
        inventory["all"]["hosts"] = {"new01": {"ansible_host": "203.0.113.77"}}
        path.write_text(yaml.safe_dump(inventory))
        self.assertEqual(watcher_config.validate(root), ["watcher.yaml: new01 is neither in watched.groups nor under not_watched"])

    def test_servers_without_an_address(self):
        for address in ("DISCOVER", None, "infra01.lab.example.net"):
            with self.subTest(address):
                self.setUp()
                self.vms = copy.deepcopy(self.vms)
                next(vm for vm in self.vms if vm["name"] == "infra01")["address"] = address
                errors = self.errors()
                self.assertIn("dns: infra01 has no IPv4 address", errors)
                self.assertIn("directory: infra01 needs an IPv4 address", errors)
        self.setUp()
        self.outside = [{"name": "ns3", "address": "DISCOVER"}]
        self.refused("dns: ns3 has no IPv4 address")

    def test_wrong_dns_settings(self):
        good = {"name": "infra01.lab.example.net", "address": "192.0.2.53"}
        for dns, message in (("lab.example.net", "dns: give inside"), ({"outside": "www.example.com"}, "dns: give inside"),
                             ({"inside": "lab.example.net"}, "dns: give inside"), ({"inside": {**good, "address": "x"}}, "dns.inside"),
                             ({"inside": good, "outside": "192.0.2.1"}, "dns.outside")):
            with self.subTest(dns):
                self.watcher["dns"] = dns
                self.refused(message)

    def test_left_out_without_a_reason_or_unknown(self):
        self.watcher["not_watched"] = {"fw01a": "", "fw01b": "why", "gone01": "why"}
        errors = self.errors()
        self.assertIn("not_watched.fw01a: say why", errors)
        self.assertIn("not_watched.gone01: the inventory has no such host", errors)

    def test_an_unknown_group_and_port(self):
        self.watcher["watched"]["groups"].append("nothing")
        self.watcher["watched"]["ports"]["gone01"] = 22
        errors = self.errors()
        self.assertIn("the inventory has no group nothing", errors)
        self.assertIn("watched.ports: gone01", errors)

    def test_ansibles_own_kinds_of_values_are_fine(self):
        # Ansible marks each value with where it comes from; the marked ones are subclasses.
        def marked(value):
            if isinstance(value, dict):
                return type("Dict", (dict,), {})({marked(key): marked(item) for key, item in value.items()})
            if isinstance(value, list):
                return type("List", (list,), {})(map(marked, value))
            return value if value is None or isinstance(value, bool) else type("Marked", (type(value),), {})(value)

        self.watcher["port"] = 8443
        self.add(type="tls", port=636, server_name="a.example.net", days=5)
        plain = self.gatus()
        self.watcher = marked(self.watcher)
        self.assertEqual(self.errors(), "")
        self.assertEqual(self.gatus(), plain)

    def test_certificates_cant_be_ignored(self):
        self.add(type="https", server_name="a.example.net", insecure=True)
        self.refused("unknown for https: insecure")

    def test_wrong_checks(self):
        for values, message in (
                ({"type": "ping"}, "type is"),
                ({"type": "tcp"}, "port must be"),
                ({"type": "tcp", "port": True}, "port must be"),
                ({"type": "tcp", "port": 22, "address": "a.example.net"}, "must be an IPv4 address"),
                ({"type": "https"}, "server_name must be"),
                ({"type": "https", "server_name": "a.example.net", "path": "/?key=1"}, "never holds a token"),
                ({"type": "https", "server_name": "a.example.net", "days": 0}, "days must be"),
                ({"type": "dns", "query": "a.example.net", "record": "ANY"}, "give query"),
                ({"type": "dns", "query": "a.example.net", "record": "MX", "answer": "192.0.2.1"}, "answer must be"),
                ({"type": "dns", "query": "a.example.net", "answer": "a"}, "answer must be"),
                ({"type": "tcp", "port": 22, "group": "host"}, "is for the checks that are made"),
                ({"type": "tcp", "port": 22, "name": "Has_Capitals"}, "lower-case letters"),
                ({"type": "tcp", "port": 22, "name": "whoami"}, "is there twice")):
            with self.subTest(values):
                self.setUp()
                self.add(**values)
                self.refused(message)

    def test_one_name_at_two_addresses(self):
        self.add(type="https", server_name="whoami.lab.example.net")
        self.refused("whoami.lab.example.net is checked at two addresses")

    def test_the_page_needs_networks(self):
        for networks, message in (([], "at least one"), (None, "at least one"), (["0.0.0.0/0"], "too wide"), (["192.0.2.7/24"], "no IPv4 network")):
            with self.subTest(networks):
                self.watcher["page_from"] = networks
                self.refused(message)

    def test_metrics_only_for_single_addresses(self):
        self.watcher["metrics"] = {"enabled": True, "from": []}
        self.refused("metrics.from: list at least one")
        self.watcher["metrics"] = {"enabled": True, "from": ["192.0.2.0/24"]}
        self.refused("must be one address")
        self.watcher["metrics"] = {"enabled": True, "from": ["192.0.2.9/32"]}
        self.assertEqual(self.errors(), "")

    def test_email_needs_two_addresses_and_nothing_else(self):
        self.watcher["email"] = dict(EMAIL)
        self.assertEqual(self.errors(), "")
        for field, value in (("to", "a@example.net,b@example.net"), ("to", ""), ("from", "watcher")):
            with self.subTest(field=field, value=value):
                self.watcher["email"] = {**EMAIL, field: value}
                self.refused(f"email.{field}: must be one address")
        for more in ({"password": "x"}, {"server": "mail.example.net"}):
            self.watcher["email"] = {**EMAIL, **more}
            self.refused("email: give from and to")

    def test_an_unknown_setting(self):
        self.watcher["ntfy"] = {}
        self.refused("unknown settings: ntfy")

    def copied(self) -> Path:
        root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "config"
        shutil.copytree(CONFIG, root, ignore=shutil.ignore_patterns(".terraform"))
        return root

    def test_the_inventory_needs_the_one_host(self):
        root = self.copied()
        path = root / watcher_config.INVENTORY
        inventory = yaml.safe_load(path.read_text())
        del inventory["all"]["children"]["lab_watcher"]
        path.write_text(yaml.safe_dump(inventory))
        self.assertEqual(watcher_config.validate(root), ["watcher.yaml: the inventory needs a group lab_watcher with exactly one host"])

    def test_the_relay_and_the_hub_take_the_mail(self):
        root = self.copied()

        def found(email):
            self.watcher["email"] = email
            (root / watcher_config.CONFIG).write_text(yaml.safe_dump({"watcher": self.watcher}))
            return watcher_config.validate(root)
        self.assertEqual(found(dict(EMAIL)), [])
        refused = "is not in the hub's recipients (mail.yaml), so the hub would refuse it"
        self.assertEqual(found({**EMAIL, "to": "other@example.net"}), [f"watcher.yaml: email.to: other@example.net {refused}"])
        path = root / watcher_config.INVENTORY
        inventory = yaml.safe_load(path.read_text())
        del inventory["all"]["children"]["mail_relays"]["children"]["podman_hosts"]
        path.write_text(yaml.safe_dump(inventory))
        self.assertEqual(found(dict(EMAIL)), ["watcher.yaml: email: app01 has no mail relay; put it into the inventory group mail_relays"])
        self.assertEqual(found(None), [])
        (root / watcher_config.MAIL).unlink()
        self.assertIn(refused, " ".join(found(dict(EMAIL))))


class GatusTests(Case):
    def test_each_kind_of_check(self):
        found = {f"{endpoint['group']}_{endpoint['name']}": endpoint for endpoint in self.gatus()["endpoints"]}
        self.assertEqual(found["host_app01"]["url"], "tcp://203.0.113.42:22")
        self.assertEqual(found["dns_infra01-inside"]["dns"], {"query-name": "infra01.lab.example.net", "query-type": "A"})
        self.assertIn("[BODY] == 192.0.2.53", found["dns_infra01-inside"]["conditions"])
        self.assertIn("has([BODY]) == true", found["dns_infra01-outside"]["conditions"])
        self.assertEqual(found["directory_infra01"]["url"], "tls://infra01.lab.example.net:636")
        self.assertIn("[CERTIFICATE_EXPIRATION] > 336h", found["directory_infra01"]["conditions"])
        self.assertEqual(found["web_whoami"]["url"], "https://whoami.lab.example.net:443/health")
        self.assertEqual(found["web_whoami"]["conditions"], ["[STATUS] < 400", "[CERTIFICATE_EXPIRATION] > 336h"])

    def test_days_of_its_own(self):
        for kind in ("tls", "https"):
            self.setUp()
            self.add(type=kind, port=443, server_name="a.example.net", days=5)
            self.assertEqual(self.errors(), "")
            self.assertIn("[CERTIFICATE_EXPIRATION] > 120h", self.gatus()["endpoints"][-1]["conditions"])

    def test_a_redirect_leads_nowhere(self):
        for endpoint in self.gatus()["endpoints"]:
            wanted = {"ignore-redirect": True} if endpoint["url"].startswith("https://") else None
            self.assertEqual(endpoint.get("client"), wanted, endpoint["name"])

    def test_the_page_hides_addresses_and_errors(self):
        for endpoint in self.gatus()["endpoints"]:
            hidden = {"hide-hostname", "hide-url", "hide-port", "hide-errors"}
            if any(re.search(r"\d\.\d", condition) for condition in endpoint["conditions"]):  # an address
                hidden.add("hide-conditions")
            self.assertEqual(endpoint["ui"], dict.fromkeys(hidden, True))

    def test_off_by_default(self):
        config = self.gatus()
        self.assertFalse(config["metrics"])
        self.assertNotIn("alerting", config)
        self.assertFalse([endpoint for endpoint in config["endpoints"] if "alerts" in endpoint])

    def test_email_goes_to_the_hosts_own_relay_without_a_login(self):
        self.watcher["email"] = dict(EMAIL)
        config = self.gatus()
        self.assertEqual(list(config["alerting"]), ["email"])
        email = config["alerting"]["email"]
        self.assertEqual((email["host"], email["port"], email["from"], email["to"]), ("127.0.0.1", 25, *EMAIL.values()))
        self.assertFalse({"username", "password"} & set(email))
        self.assertTrue(all(endpoint["alerts"] == [{"type": "email"}] for endpoint in config["endpoints"]))

    def test_nothing_turns_certificate_checks_off(self):
        self.assertNotIn("insecure", yaml.safe_dump(self.gatus()))


class RoleTests(Case):
    def render(self, template: str, **values) -> str:
        env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(ROLE / "templates")), undefined=jinja2.StrictUndefined, trim_blocks=True)
        defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
        return env.get_template(template).render({**defaults, "lab_watcher_uid": 70500, "lab_watcher_folder": "/srv/x/lab-watcher", "lab_watcher_copy": "/srv/y/lab-watcher/export", "lab_watcher_name": self.watcher["name"], "lab_watcher_page_from": ["192.0.2.0/24"],
                                                  "lab_watcher_certificate": self.watcher["certificate"], "lab_watcher_settings": self.gatus(),
                                                  "lab_watcher_hosts": rules.watcher_names(self.checks()), **values})

    def test_the_image_is_pinned(self):
        self.assertRegex(self.render("lab-watcher.container.j2"), r"(?m)^Image=ghcr\.io/twin/gatus@sha256:[0-9a-f]{64}$")

    def test_the_container_has_little(self):
        text = self.render("lab-watcher.container.j2")
        for line in ("Network=host", "User=70500:70500", "Volume=/srv/x/lab-watcher/config:/config:ro,Z", "Volume=/srv/x/lab-watcher/data:/data:Z", "ReadOnly=true", "DropCapability=all", "NoNewPrivileges=true",
                     "AddHost=infra01.lab.example.net:192.0.2.53"):
            self.assertIn(f"{line}\n", text)
        self.assertNotIn("EnvironmentFile", text)  # it has no secret

    def test_the_watchers_account_has_the_number_of_its_entry(self):
        tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        account = next(task for task in tasks if "ansible.builtin.user" in task)["ansible.builtin.user"]
        self.assertEqual((account["name"], account["uid"], account["shell"], account["create_home"]), ("lab-watcher", "{{ lab_watcher_uid }}", "/usr/sbin/nologin", False))
        self.assertEqual(account["group"], account["name"])
        refusal = next(task for task in tasks if task["name"].startswith("Refuse an account"))
        env = jinja2.Environment(undefined=jinja2.StrictUndefined)
        env.filters["int"] = int
        check = env.compile_expression(refusal["ansible.builtin.assert"]["that"])
        ours = ["x", "70500", "70500", "The lab watcher's container", "/srv/x/lab-watcher/data", "/usr/sbin/nologin"]
        given = {"lab_watcher_uid": 70500, "lab_watcher_folder": "/srv/x/lab-watcher"}
        self.assertTrue(check(_account=None, **given) and check(_account=ours, **given))
        # The last one is an account from before the pod layout, whose files haven't moved.
        for place, value in ((1, "1001"), (4, "/home/lab-watcher"), (5, "/bin/bash"), (4, "/var/lib/lab-watcher")):
            self.assertFalse(check(_account=[*ours[:place], value, *ours[place + 1:]], **given))

    def test_the_role_leaves_its_folders_to_the_pod_layout(self):
        """One owner for each mode: it makes no folder, and changes the mode of none."""
        found = [task for path in (ROLE / "tasks").glob("*.yml") for task in yaml.safe_load(path.read_text())]
        self.assertFalse([task["name"] for task in found if (task.get("ansible.builtin.file") or {}).get("state") == "directory"])
        self.assertFalse([task["name"] for task in found if "chown" in str(task) or "chmod" in str(task)])

    def test_gatus_listens_on_its_host_alone(self):
        port = yaml.safe_load((ROLE / "defaults/main.yml").read_text())["lab_watcher_local_port"]
        self.assertEqual(self.gatus()["web"], {"address": "127.0.0.1", "port": port})
        self.assertIn(f"proxy_pass http://127.0.0.1:{port};", self.render("nginx.conf.j2"))
        self.assertNotIn("PublishPort", self.render("lab-watcher.container.j2"))

    def test_the_host_firewall_lets_in_whom_nginx_does(self):
        def sources():
            return [rule["from_ip"] for rule in rules.watcher_firewall(self.watcher)]

        self.assertEqual(sources(), ["192.0.2.0/24"])
        self.watcher["metrics"] = {"enabled": False, "from": ["198.51.100.9/32"]}
        self.assertEqual(sources(), ["192.0.2.0/24"])
        self.watcher["metrics"]["enabled"] = True
        self.assertEqual(sources(), ["192.0.2.0/24", "198.51.100.9/32"])
        plays = yaml.safe_load((PLAYBOOKS / "converge-watcher.yml").read_text())
        self.assertIn("tasks/watcher-firewall.yml", [task.get("ansible.builtin.include_tasks") for task in plays[1]["pre_tasks"]])
        [firewall] = yaml.safe_load((PLAYBOOKS / "tasks/watcher-firewall.yml").read_text())
        self.assertEqual({rule["comment"] for rule in rules.watcher_firewall(self.watcher)}, {firewall["vars"]["ufw_firewall_prune_comment"]})
        # Only its own rules: never the whole role, which turns the firewall on.
        self.assertEqual(firewall["ansible.builtin.include_role"]["tasks_from"], "own-rules")
        self.assertNotIn("ufw_firewall", str(plays[1]["roles"]))

    def test_the_relay_is_told_from_debians_own_mail_program(self):
        """Debian installs exim with the base, and it answers at port 25 too, but keeps all mail on the host."""
        for name in ("converge-watcher.yml", "validate-watcher.yml"):
            play = yaml.safe_load((PLAYBOOKS / name).read_text())[-1]
            [look] = [task for task in play.get("pre_tasks", []) + play.get("tasks", [])
                      if task.get("ansible.builtin.include_tasks") == "tasks/watcher-mail-relay.yml"]
            self.assertEqual(look["when"], "watcher.email | default(none) is not none")
        tasks = yaml.safe_load((PLAYBOOKS / "tasks/watcher-mail-relay.yml").read_text())
        require = next(task for task in tasks if "ansible.builtin.assert" in task)["ansible.builtin.assert"]["that"]
        env = jinja2.Environment(undefined=jinja2.StrictUndefined)
        env.tests["match"] = lambda value, pattern: re.match(pattern, value) is not None
        for exim, postfix, wanted in ((0, {}, True), (1, {}, False), (2, {"stdout": "[mail01.lab.example.net]:8025"}, True), (2, {"stdout": ""}, False)):
            self.assertEqual(env.compile_expression(require)(watcher_relay_exim={"rc": exim}, watcher_relay_postfix=postfix), wanted)
        # What it looks for in exim's settings is what the relay's role writes there.
        pattern = tasks[0]["ansible.builtin.command"]["argv"][1]
        written = (ROOT / "orchestration/ansible/roles/mail_relay/templates/update-exim4.conf.conf.j2").read_text()
        self.assertRegex(written, re.compile(pattern, re.M))

    def test_nginx_refuses_everyone_else(self):
        page, metrics = self.render("nginx.conf.j2").split("location ~* ^/metrics")
        self.assertRegex(page, r"allow 192\.0\.2\.0/24;\n\s*deny all;")
        self.assertNotIn("allow", metrics)
        self.assertIn("deny all;", metrics)
        self.assertEqual(re.findall(r"(?m)^\s*listen (.*);$", page), ["443 ssl"])
        self.assertRegex(page, r"\$request_method !~ \^\(GET\|HEAD\)\$\) \{\n\s*return 405;")
        metrics = self.render("nginx.conf.j2", lab_watcher_metrics_from=["192.0.2.9/32"]).split("location ~* ^/metrics")[1]
        self.assertRegex(metrics, r"allow 192\.0\.2\.9/32;\n\s*deny all;")
        self.assertNotIn("192.0.2.0/24", metrics)

    def test_no_page_without_both_certificate_files(self):
        tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        names = [task["name"] for task in tasks]
        look, stop = (next(task for task in tasks if task["name"] == name) for name in ("Look for the page's certificate", "Stop without a certificate"))
        self.assertEqual(look["loop"], ["{{ lab_watcher_certificate.chain }}", "{{ lab_watcher_certificate.key }}"])
        self.assertEqual((look["register"], stop.get("when")), ("lab_watcher_certificate_files", None))
        self.assertLess(names.index(stop["name"]), names.index("Install nginx"))
        condition = jinja2.Environment(undefined=jinja2.StrictUndefined).compile_expression(stop["ansible.builtin.assert"]["that"])
        for chain, key in ((True, True), (True, False), (False, True), (False, False)):
            found = {"results": [{"stat": {"exists": chain}}, {"stat": {"exists": key}}]}
            self.assertEqual(condition(lab_watcher_certificate_files=found), chain and key)

    def test_nothing_is_changed_before_its_files_have_moved(self):
        tasks = next(play for play in yaml.safe_load((PLAYBOOKS / "converge-watcher.yml").read_text()) if play.get("hosts") == "lab_watcher")["pre_tasks"]
        names = [task["name"] for task in tasks]
        self.assertEqual(names.index("Look at its place in the pod layout"), 1)  # after the settings, which only read on the controller

    def test_a_message_is_never_hidden(self):
        for task in yaml.safe_load((ROLE / "tasks/main.yml").read_text()):
            if "ansible.builtin.assert" in task:
                self.assertNotIn("no_log", task, task["name"])

    def test_a_preview_starts_nothing(self):
        for handler in yaml.safe_load((ROLE / "handlers/main.yml").read_text()):
            self.assertEqual(handler["when"], "not ansible_check_mode", handler["name"])

    @unittest.skipUnless(ansible_play.AVAILABLE, "needs ansible-core")
    def test_the_watcher_needs_both_files(self):
        [task] = [t for t in yaml.safe_load((PLAYBOOKS / "tasks/watcher-settings.yml").read_text()) if t["name"] == "Require both files with settings"]
        asked = ansible_play.Condition(" and ".join(task["ansible.builtin.assert"]["that"]))
        said = ansible_play.play_render([(given, asked) for given in ({"watcher": {}}, {"zones": []}, {"watcher": {}, "zones": []})])
        self.assertEqual((task["when"], said), ("not (sandbox_guest | default(false) | bool)", [(True, False), (True, False), (True, True)]))

    def test_the_sandboxs_settings_are_valid(self):
        tasks = yaml.safe_load((PLAYBOOKS / "tasks/watcher-settings.yml").read_text())
        real, sandbox = (next(task for task in tasks if task.get("when") == when) for when in (
            "not (sandbox_guest | default(false) | bool)", "sandbox_guest | default(false) | bool"))
        # A real host has `watcher` from the configuration; on a guest the fact wins over it.
        self.assertEqual(set(real["ansible.builtin.set_fact"]) | {"watcher"}, set(sandbox["ansible.builtin.set_fact"]))
        self.assertNotIn("lookup", str(sandbox))
        watcher = sandbox["ansible.builtin.set_fact"]["watcher"]
        watcher["metrics"], watcher["email"] = {"enabled": False}, None
        for check in watcher["checks"]:
            check["address"] = "192.0.2.80"
        self.assertEqual([check["name"] for check in watcher["checks"]], ["ssh", "stopped", "silent-dns"])
        self.assertEqual(rules.watcher_errors(watcher, {}, [], []), [])


class CopyTests(unittest.TestCase):
    """files/lab-watcher-copy, with an invented database that is in use."""

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.folder / "export").mkdir()
        self.database, self.copy = self.folder / "gatus.db", self.folder / "export/gatus.db"
        self.writer = sqlite3.connect(self.database)
        self.addCleanup(self.writer.close)
        self.writer.execute("PRAGMA journal_mode=WAL")
        self.writer.execute("CREATE TABLE results (number INTEGER)")
        self.add(100)

    def add(self, count):
        self.writer.executemany("INSERT INTO results VALUES (?)", [(number,) for number in range(count)])
        self.writer.commit()

    def run_it(self, database=None):
        return subprocess.run([sys.executable, str(ROLE / "files/lab-watcher-copy"), str(database or self.database), str(self.copy)], capture_output=True, text=True, check=False)

    def rows(self):
        with contextlib.closing(sqlite3.connect(self.copy)) as found:
            return found.execute("SELECT count(*) FROM results").fetchone()[0]

    def test_a_whole_copy_of_a_database_in_use(self):
        self.writer.execute("INSERT INTO results VALUES (1)")  # not committed: it isn't in the copy, and doesn't stop it
        for more, wanted in ((0, 100), (50, 151)):
            if more:
                self.add(more)
            done = self.run_it()
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(self.rows(), wanted)
        self.assertEqual([path.name for path in self.copy.parent.iterdir()], ["gatus.db"])  # no log beside it, and no half
        self.assertEqual(self.copy.stat().st_mode & 0o777, 0o600)
        self.assertEqual([path.name for path in self.folder.iterdir() if path.name.startswith(".copy-")], [])

    @unittest.skipUnless(shutil.which("ansible-playbook"), "needs ansible-playbook")
    def test_without_a_share_the_copy_ends(self):
        """The role's own tasks, with systemd's folder and its program in a temporary folder."""
        units, asked = self.folder / "units", self.folder / "asked"
        left = [units / "lab-watcher-copy.timer", units / "lab-watcher-copy.service", units / "lab-watcher-copy.service.d/messages.conf", units / "lab-watcher-copy", units / "other.timer"]
        for path in left:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x")
        tasks = (ROLE / "tasks/copy.yml").read_text().replace("/etc/systemd/system", str(units)).replace("/usr/local/sbin", str(units))
        # Ansible's module for systemd needs a running one; a command in its place notes what it was asked.
        for task in (tasks := yaml.safe_load(tasks)):
            for inner in task.get("block", [task]):
                if "ansible.builtin.systemd_service" in inner:
                    inner["ansible.builtin.shell"] = f"echo '{json.dumps(inner.pop('ansible.builtin.systemd_service'))}' >> {asked}"
        play = self.folder / "play.yml"
        for options, there, said in ((["--check"], True, []), ([], False, ['{"name": "lab-watcher-copy.timer", "state": "stopped", "enabled": false}', '{"daemon_reload": true}']), ([], False, [])):
            play.write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "vars": {"lab_watcher_copy": ""}, "tasks": tasks}], sort_keys=False))
            done = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", *options, str(play)], cwd=ROOT, capture_output=True, text=True, check=False,
                                  env={**os.environ, "ANSIBLE_CONFIG": str(ROOT / "orchestration/ansible/ansible.cfg"), "ANSIBLE_NOCOLOR": "1"})
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertEqual({path.exists() for path in left[:-1]}, {there}, options)
            self.assertEqual(asked.read_text().splitlines() if asked.exists() else [], said)
            asked.unlink(missing_ok=True)
        self.assertRegex(done.stdout, r"changed=0\b")
        self.assertTrue(left[-1].exists())

    def test_the_copy_from_before_stays_when_there_is_no_good_one(self):
        self.assertEqual(self.run_it().returncode, 0)
        before = self.copy.read_bytes()
        broken = self.folder / "broken.db"
        broken.write_bytes(b"no database at all" * 500)
        for database, why in ((broken, "not a database"), (self.folder / "none.db", "there is no")):
            done = self.run_it(database)
            self.assertNotEqual(done.returncode, 0)
            self.assertIn(why, done.stderr)
            self.assertEqual(self.copy.read_bytes(), before)
        self.assertFalse((self.folder / "none.db").exists())

    def test_a_host_without_a_database_takes_the_copy_and_only_a_whole_one(self):
        def back():
            return subprocess.run([sys.executable, str(ROLE / "files/lab-watcher-copy"), "--back", str(new), str(self.copy)], capture_output=True, text=True, check=False)
        new = self.folder / "data/gatus.db"
        new.parent.mkdir()
        self.assertEqual(self.run_it().returncode, 0)
        good = self.copy.read_bytes()
        for broken in (b"no database at all" * 500, b""):
            self.copy.write_bytes(broken)
            self.assertNotEqual(back().returncode, 0)
            self.assertEqual(list(new.parent.iterdir()), [])
        self.copy.write_bytes(good)
        self.assertEqual(back().returncode, 0)
        with contextlib.closing(sqlite3.connect(new)) as found:
            self.assertEqual(found.execute("SELECT count(*) FROM results").fetchone()[0], 100)
        self.assertIn("already", back().stderr)  # never over a database that is there
        self.assertEqual(self.copy.read_bytes(), good)

    @unittest.skipUnless(shutil.which("ansible-playbook") and os.geteuid() == 0, "ansible-core and root are needed, as in the toolbox")
    def test_after_a_stop_at_the_copy_nothing_starts_the_watcher(self):
        """Its unit asks for the database, and only a converge that knows about the copy makes one."""
        data, layout = self.folder / "data", self.folder / "pod-layout"
        data.mkdir()
        (data / "gatus.db-wal").write_text("the log of a database that is gone")
        unit = (ROLE / "templates/lab-watcher.container.j2").read_text().replace("{{ lab_watcher_folder }}", str(self.folder))
        [condition] = [line.partition("=")[2].split() for line in unit.splitlines() if line.startswith("ExecCondition=")]
        tasks = (ROLE / "tasks/database.yml").read_text().replace("/usr/local/sbin", str(self.folder)).replace("src: lab-watcher-copy", f"src: {ROLE}/files/lab-watcher-copy")
        (self.folder / "tasks.yml").write_text(tasks)
        (self.folder / "play.yml").write_text(yaml.safe_dump([{"hosts": "all", "gather_facts": False, "connection": "local", "tasks": [{"ansible.builtin.include_tasks": "tasks.yml"}],
                                                               "vars": {"lab_watcher_folder": str(self.folder), "lab_watcher_copy": str(self.copy.parent), "lab_watcher_uid": 0}}]))
        for answer, files in ((1, ["gatus.db-wal"]), (0, ["gatus.db"])):  # the share is silent; it answers, and has no copy
            layout.write_text(f"#!/bin/sh\nexit {answer}\n")
            layout.chmod(0o755)
            done = subprocess.run(["ansible-playbook", "-i", "app01,", str(self.folder / "play.yml")], capture_output=True, text=True, check=False)
            self.assertEqual((done.returncode == 0, sorted(path.name for path in data.iterdir())), (answer == 0, files), done.stdout)
            self.assertEqual(subprocess.run(condition, check=False).returncode, answer)

    def test_the_unit_asks_before_it_copies_and_a_missing_share_is_a_failure(self):
        text = (ROLE / "templates/lab-watcher-copy.service.j2").read_text()
        self.assertLess(text.index("ExecStartPre=/usr/local/sbin/pod-layout export-ready lab-watcher"), text.index("ExecStart=/usr/local/sbin/lab-watcher-copy"))
        self.assertNotIn("ExecCondition", text)  # that would be no failure, and nobody would be told
        plays = yaml.safe_load((PLAYBOOKS / "converge-watcher.yml").read_text())
        self.assertIn({"role": "service_messages", "when": "pod_service_export | length > 0", "service_messages_units": ["lab-watcher-copy"]}, plays[-1]["roles"])

    @unittest.skipIf(ansible_play.Templar is None, "needs Ansible")
    def test_an_hour_is_an_hour_in_every_time_zone(self):
        task = next(task for task in yaml.safe_load((ROLE / "tasks/copy.yml").read_text()) if task["name"].startswith("Copy it now"))
        self.addCleanup(time.tzset)
        for zone in ("UTC", "WEST+6", "EAST-9"):
            with unittest.mock.patch.dict(os.environ, TZ=zone):
                time.tzset()
                for age, wanted in ((60, False), (3500, False), (3700, True)):
                    with self.subTest(zone=zone, age=age):
                        copied = {"lab_watcher_copied": {"stdout": str(int(time.time()) - age)}}
                        self.assertIs(ansible_play.templar_condition(copied, task["when"][1]), wanted)


if __name__ == "__main__":
    unittest.main()
