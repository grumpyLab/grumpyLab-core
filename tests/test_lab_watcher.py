"""The lab watcher: the checks made from the configuration, its validator, and what the role renders."""

import copy
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import watcher_config  # noqa: E402

rules = watcher_config.rules
ROLE = ROOT / "orchestration/ansible/roles/lab_watcher"
PLAYBOOKS = ROOT / "orchestration/ansible/playbooks"
# The tests' own invented configuration (tests/config), never this installation's.
CONFIG = ROOT / "tests/config"
EMAIL = {"server": "mail.example.net", "port": 465, "user": "watcher", "from": "watcher@example.net",
         "to": "admin@example.net", "password_env": "WATCHER_MAIL"}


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
        self.assertEqual([(check["name"], check["record"]) for check in found], [("ns3-inside", "SOA"), ("ns3-outside", "A")])

    def test_ansible_and_the_offline_check_see_the_same_hosts(self):
        hostvars = {host: {"ansible_host": address} for members in self.inventory.values() for host, address in members.items()}
        groups = {name: list(members) for name, members in self.inventory.items()} | {"all": list(hostvars), "ungrouped": []}
        self.assertEqual(rules.watcher_inventory(groups, hostvars), self.inventory)


class ValidatorTests(Case):
    def refused(self, message: str):
        self.assertIn(message, self.errors())

    def test_a_forgotten_host(self):
        self.inventory["managed_other"] = {"new01": "203.0.113.77"}
        self.refused("new01 is neither in hosts.groups nor under not_watched")

    def test_left_out_without_a_reason_or_unknown(self):
        self.watcher["not_watched"] = {"fw01a": "", "fw01b": "why", "gone01": "why"}
        errors = self.errors()
        self.assertIn("not_watched.fw01a: say why", errors)
        self.assertIn("not_watched.gone01: the inventory has no such host", errors)

    def test_an_unknown_group_and_port(self):
        self.watcher["hosts"]["groups"].append("nothing")
        self.watcher["hosts"]["ports"]["gone01"] = 22
        errors = self.errors()
        self.assertIn("the inventory has no group nothing", errors)
        self.assertIn("hosts.ports: gone01", errors)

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

    def test_email_is_encrypted_or_refused(self):
        self.watcher["email"] = dict(EMAIL)
        self.assertEqual(self.errors(), "")
        for field, value, message in (("port", 587, "must be 465"), ("port", 25, "must be 465"), ("server", "192.0.2.5", "full name"),
                                      ("user", "", "plain login"), ("to", "a@example.net,b@example.net", "one address"),
                                      ("password_env", "not a name", "never hold it")):
            with self.subTest(field=field, value=value):
                self.watcher["email"] = {**EMAIL, field: value}
                self.refused(message)
        self.watcher["email"] = {**EMAIL, "password": "x"}
        self.refused("email: give server")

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

    def test_the_mail_password_is_in_the_catalog(self):
        root = self.copied()
        for name, wanted in (("WATCHER_MAIL", ["watcher.yaml: email.password_env: WATCHER_MAIL is not in the secrets catalog"]),
                             ("LDAP_BIND_PASSWORD", [])):
            self.watcher["email"] = {**EMAIL, "password_env": name}
            (root / watcher_config.CONFIG).write_text(yaml.safe_dump({"watcher": self.watcher}))
            self.assertEqual(watcher_config.validate(root), wanted)


class GatusTests(Case):
    def test_each_kind_of_check(self):
        found = {f"{endpoint['group']}_{endpoint['name']}": endpoint for endpoint in self.gatus()["endpoints"]}
        self.assertEqual(found["host_app01"]["url"], "tcp://203.0.113.42:22")
        self.assertEqual(found["dns_infra01-inside"]["dns"], {"query-name": "lab.example.net", "query-type": "SOA"})
        self.assertEqual(found["directory_infra01"]["url"], "tls://infra01.lab.example.net:636")
        self.assertIn("[CERTIFICATE_EXPIRATION] > 504h", found["directory_infra01"]["conditions"])
        self.assertEqual(found["web_whoami"]["url"], "https://whoami.lab.example.net:443/health")

    def test_the_page_hides_addresses_and_errors(self):
        for endpoint in self.gatus()["endpoints"]:
            self.assertEqual(endpoint["ui"], {"hide-hostname": True, "hide-url": True, "hide-port": True, "hide-errors": True})

    def test_off_by_default(self):
        config = self.gatus()
        self.assertFalse(config["metrics"])
        self.assertNotIn("alerting", config)
        self.assertFalse([endpoint for endpoint in config["endpoints"] if "alerts" in endpoint])

    def test_email_leaves_no_password_in_the_settings(self):
        self.watcher["email"] = dict(EMAIL)
        config = self.gatus()
        self.assertEqual(list(config["alerting"]), ["email"])
        self.assertEqual(config["alerting"]["email"]["password"], "${WATCHER_MAIL_PASSWORD}")
        self.assertTrue(all(endpoint["alerts"] == [{"type": "email"}] for endpoint in config["endpoints"]))

    def test_nothing_turns_certificate_checks_off(self):
        self.assertNotIn("insecure", yaml.safe_dump(self.gatus()))


class RoleTests(Case):
    def render(self, template: str, **values) -> str:
        env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(ROLE / "templates")), undefined=jinja2.StrictUndefined, trim_blocks=True)
        defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
        return env.get_template(template).render({**defaults, "lab_watcher_name": self.watcher["name"], "lab_watcher_page_from": ["192.0.2.0/24"],
                                                  "lab_watcher_certificate": self.watcher["certificate"], "lab_watcher_settings": self.gatus(),
                                                  "lab_watcher_hosts": rules.watcher_names(self.checks()), **values})

    def test_the_image_is_pinned(self):
        self.assertRegex(self.render("lab-watcher.container.j2"), r"(?m)^Image=ghcr\.io/twin/gatus@sha256:[0-9a-f]{64}$")

    def test_the_container_has_little(self):
        text = self.render("lab-watcher.container.j2")
        for line in ("Network=host", "User=62080:62080", "ReadOnly=true", "DropCapability=all", "NoNewPrivileges=true",
                     "AddHost=infra01.lab.example.net:192.0.2.53"):
            self.assertIn(f"{line}\n", text)
        self.assertNotIn("mail.env", text)
        self.watcher["email"] = dict(EMAIL)
        self.assertIn("EnvironmentFile=/etc/lab-watcher/mail.env\n", self.render("lab-watcher.container.j2"))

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
        firewall = next(role for role in plays[1]["roles"] if isinstance(role, dict) and role["role"] == "ufw_firewall")
        self.assertEqual({rule["comment"] for rule in rules.watcher_firewall(self.watcher)}, {firewall["ufw_prune_comment"]})

    def test_nginx_refuses_everyone_else(self):
        page, metrics = self.render("nginx.conf.j2").split("location ~* ^/metrics")
        self.assertRegex(page, r"allow 192\.0\.2\.0/24;\n\s*deny all;")
        self.assertNotIn("allow", metrics)
        self.assertIn("deny all;", metrics)
        self.assertNotIn("listen 80", page)
        metrics = self.render("nginx.conf.j2", lab_watcher_metrics_from=["192.0.2.9/32"]).split("location ~* ^/metrics")[1]
        self.assertRegex(metrics, r"allow 192\.0\.2\.9/32;\n\s*deny all;")
        self.assertNotIn("192.0.2.0/24", metrics)

    def test_the_password_is_never_shown(self):
        tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        using = [task for task in tasks if "lab_watcher_mail_password" in str(task)]
        self.assertEqual(len(using), 3)
        self.assertTrue(all(task.get("no_log") is True for task in using))

    def test_the_sandboxs_settings_are_valid(self):
        tasks = yaml.safe_load((PLAYBOOKS / "tasks/watcher-settings.yml").read_text())
        watcher = next(task["ansible.builtin.set_fact"]["watcher"] for task in tasks if "sandbox" in str(task.get("when")))
        watcher["metrics"] = {"enabled": False}
        for check in watcher["checks"]:
            check["address"] = "192.0.2.80"
        self.assertEqual(rules.watcher_errors(watcher, {}, [], []), [])

    def test_make_asks_only_for_the_secret_that_is_named(self):
        line = next(line for line in (ROOT / "Makefile").read_text().splitlines() if line.startswith("watcher_mail_secret = "))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / watcher_config.CONFIG
            path.parent.mkdir(parents=True)
            makefile = Path(folder) / "Makefile"
            makefile.write_text(f"CONFIG_DIR = {folder}\nshow:\n\t@echo '[{line.split(' = ', 1)[1]}]'\n")
            for watcher, wanted in ((self.watcher, "[]"), ({**self.watcher, "email": EMAIL}, "[WATCHER_MAIL]")):
                path.write_text(yaml.safe_dump({"watcher": watcher}))
                shown = subprocess.run(["make", "-s", "-f", str(makefile), "show"], capture_output=True, text=True, check=True)
                self.assertEqual(shown.stdout.strip(), wanted)


if __name__ == "__main__":
    unittest.main()
