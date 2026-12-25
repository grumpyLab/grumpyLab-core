"""The mail hub: exim's settings, the container, the login, and the settings' validator."""

import copy
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import mail_config  # noqa: E402

ROLE = ROOT / "orchestration/ansible/roles/mail_hub"
PLAYBOOKS = ROOT / "orchestration/ansible/playbooks"
# The tests' own invented configuration (tests/config), never this installation's.
CONFIG = ROOT / "tests/config"
VALUES = {"mail_hub_name": "mail01.lab.example.net", "mail_hub_listen": ["203.0.113.42"], "mail_hub_senders": ["192.0.2.53", "203.0.113.42"],
          "mail_hub_recipients": ["alerts@example.net"], "mail_hub_return_address": "return@example.net", "mail_hub_provider": "smtp.provider.example",
          "mail_hub_uid": 987, "mail_hub_gid": 986, "mail_hub_provider_user": "the-user", "mail_hub_provider_password": "the-password"}


def tasks() -> list[dict]:
    return yaml.safe_load((ROLE / "tasks/main.yml").read_text())


def render(template: str, **values) -> str:
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(ROLE / "templates")), undefined=jinja2.StrictUndefined, trim_blocks=True)
    return env.get_template(template).render({**yaml.safe_load((ROLE / "defaults/main.yml").read_text()), **VALUES, **values})


class EximTests(unittest.TestCase):
    def setUp(self):
        self.text = render("exim.conf.j2")

    def section(self, start: str, end: str) -> str:
        return self.text.split(f"\nbegin {start}\n")[1].split(f"\nbegin {end}\n")[0]

    def test_a_mail_about_a_failed_mail_makes_no_further_one(self):
        # Without the condition, a provider that refuses the returned mail too made the hub send mails about mails,
        # several a second and without end (seen in the sandbox, core#62).
        self.assertIn("\n  errors_to = ${if def:sender_address {return@example.net} fail}\n", self.section("routers", "transports"))
        self.assertEqual(self.text.count("errors_to"), 1)

    def test_a_returned_mail_has_a_sender(self):
        self.assertIn("\n  return_path = return@example.net\n", self.section("transports", "retry"))

    def test_nothing_is_sent_without_verified_tls_and_a_login(self):
        transport = self.section("transports", "retry")
        for line in ("hosts_require_tls = *", "tls_verify_hosts = *", "tls_verify_cert_hostnames = *", "tls_verify_certificates = /ca/ca-certificates.crt",
                     "tls_sni = smtp.provider.example", "hosts_require_auth = *", "port = 587"):
            self.assertIn(f"\n  {line}\n", transport)
        self.assertNotIn("tls_try_verify", self.text)
        self.assertEqual(transport.count("driver = "), 1)  # no other way out
        for login in self.text.split("begin authenticators")[1].split("driver = ")[1:]:
            self.assertIn("client_condition = ${if def:tls_out_cipher}", login)

    def test_only_named_hosts_and_recipients(self):
        self.assertIn("\nhostlist senders = <; 192.0.2.53 ; 203.0.113.42\n", self.text)
        self.assertIn("\naddresslist recipients = <; alerts@example.net\n", self.text)
        self.assertIn("\nlocal_interfaces = <; 203.0.113.42\n", self.text)
        host, recipient = self.section("acl", "routers").split("check_recipient:")
        self.assertRegex(host, r"accept hosts = \+senders\n  deny ")
        self.assertRegex(recipient, r"accept hosts = \+senders\n\s+recipients = \+recipients\n  deny ")

    def test_without_a_list_nobody_is_on_it(self):
        self.assertEqual(yaml.safe_load((ROLE / "defaults/main.yml").read_text())["mail_hub_recipients"], [])
        self.assertRegex(render("exim.conf.j2", mail_hub_recipients=[]), r"(?m)^addresslist recipients = <; *$")

    def test_the_login_is_in_no_settings(self):
        for template in ("exim.conf.j2", "mail-hub.container.j2"):
            for secret in ("the-user", "the-password"):
                self.assertNotIn(secret, render(template))


class RoleTests(unittest.TestCase):
    def test_the_container_has_little(self):
        text = render("mail-hub.container.j2")
        self.assertRegex(text, r"(?m)^Image=ghcr\.io/devture/exim-relay@sha256:[0-9a-f]{64}$")
        for line in ("Network=host", "User=987:986", "ReadOnly=true", "DropCapability=all", "NoNewPrivileges=true", "Volume=/etc/mail-hub/login:/run/mail-hub:ro"):
            self.assertIn(f"{line}\n", text)

    def test_the_hub_has_a_system_account_of_its_own(self):
        account = next(task for task in tasks() if "ansible.builtin.user" in task)["ansible.builtin.user"]
        self.assertEqual((account["name"], account["system"], account["shell"], account["create_home"]), ("mail-hub", True, "/usr/sbin/nologin", False))
        self.assertNotIn("uid", account)  # the distribution chooses it, so nobody else gets it
        self.assertEqual(account["group"], account["name"])
        self.assertFalse([key for key in yaml.safe_load((ROLE / "defaults/main.yml").read_text()) if key.endswith(("_uid", "_gid"))])
        self.assertIn("\nexim_user = 987\nexim_group = 986\n", render("exim.conf.j2"))

    def test_an_account_of_that_name_that_isnt_ours_is_refused(self):
        names = [task["name"] for task in tasks()]
        refusal = next(task for task in tasks() if task["name"].startswith("Refuse an account"))
        self.assertLess(names.index(refusal["name"]), names.index("Create the hub's account, without a login"))
        check = jinja2.Environment(undefined=jinja2.StrictUndefined).compile_expression(refusal["ansible.builtin.assert"]["that"])
        ours = ["x", "987", "986", "The mail hub's container", "/var/lib/mail-hub", "/usr/sbin/nologin"]
        self.assertTrue(check(_account=None))
        self.assertTrue(check(_account=ours))
        for place, value in ((1, "1001"), (4, "/home/mail-hub"), (5, "/bin/bash")):
            self.assertFalse(check(_account=[*ours[:place], value, *ours[place + 1:]]))

    def test_a_folder_that_outlived_its_account_is_handed_over(self):
        found = tasks()
        names = [task["name"] for task in found]
        handing = next(task for task in found if "block" in task and task["name"].startswith("Hand the folder"))
        _, stop, change = handing["block"]
        self.assertEqual((stop["ansible.builtin.systemd_service"]["name"], stop["ansible.builtin.systemd_service"]["state"]), ("mail-hub", "stopped"))
        self.assertTrue(change["ansible.builtin.command"].startswith("chown --recursive --no-dereference -P "))
        self.assertEqual(change["notify"], "Restart the mail hub")
        # After the account, and before anything else gives the folder its owner and hides what is inside.
        self.assertLess(names.index("Create the hub's account, without a login"), names.index(handing["name"]))
        self.assertLess(names.index(handing["name"]), names.index("Create the hub's folders"))

    def test_only_the_hub_reads_the_login(self):
        writing = next(task for task in tasks() if task["name"].startswith("Write the login"))
        self.assertEqual((writing["ansible.builtin.copy"]["mode"], writing["no_log"], writing["diff"]), ("0400", True, False))
        for task in tasks():
            if re.search(r"mail_hub_provider_(user|password)", str(task)):
                self.assertIs(task.get("no_log"), True, task["name"])
            if "ansible.builtin.assert" in task:
                self.assertNotIn("no_log", task, task["name"])

    def test_the_validation_notices_a_failure_that_nobody_heard_of(self):
        checks = yaml.safe_load((PLAYBOOKS / "validate-mail-hub.yml").read_text())[0]["tasks"]
        check = next(task for task in checks if task["name"] == "Assert that every failed mail was reported")
        # As exim -bp showed it in the sandbox.
        queue = [" 0m  1.9K 1xgxVq-00000000007-3hHs <> *** frozen ***", "          return@example.net", "", " 4m   540 1xgxpE-0000000000K-0YXN <root@app01.lab.example.net>"]
        pattern = re.search(r"select\('search', '([^']+)'\)", check["vars"]["_aside"])[1]
        self.assertEqual([line for line in queue if re.search(pattern, line)], queue[:1])
        self.assertIn("ignore_bounce_errors_after = 14d", render("exim.conf.j2"))  # long enough to be found

    def test_a_guest_never_gets_real_settings(self):
        settings = yaml.safe_load((PLAYBOOKS / "tasks/mail-hub-settings.yml").read_text())
        for task in settings:
            if "lookup" in str(task):
                self.assertEqual(task["when"], "not mail_sandbox", task["name"])
        logins = [value for key, value in yaml.safe_load((PLAYBOOKS / "converge-mail-hub.yml").read_text())[-1]["roles"][-1].items() if key.startswith("mail_hub_provider_") and "lookup" in value]
        self.assertEqual(len(logins), 2)
        self.assertTrue(all("if not mail_sandbox else" in value for value in logins))

    def test_make_asks_only_for_the_secrets_that_are_named(self):
        line = next(line for line in (ROOT / "Makefile").read_text().splitlines() if line.startswith("mail_provider_secrets = "))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / mail_config.CONFIG
            path.parent.mkdir(parents=True)
            makefile = Path(folder) / "Makefile"
            makefile.write_text(f"CONFIG_DIR = {folder}\nshow:\n\t@echo '[{line.split(' = ', 1)[1]}]'\n")
            for mail, wanted in (({}, "[]"), ({"provider": {"server": "s", "user_env": "MAIL_USER", "password_env": "MAIL_PASSWORD"}}, "[MAIL_PASSWORD MAIL_USER]")):
                path.write_text(yaml.safe_dump({"mail": mail}))
                shown = subprocess.run(["make", "-s", "-f", str(makefile), "show"], capture_output=True, text=True, check=True)
                self.assertEqual(shown.stdout.strip(), wanted)


class ValidatorTests(unittest.TestCase):
    def setUp(self):
        self.mail = copy.deepcopy(yaml.safe_load((CONFIG / mail_config.CONFIG).read_text())["mail"])

    def refused(self, message: str):
        self.assertIn(message, "\n".join(mail_config._hub_errors(self.mail)))

    def test_the_hub_may_come_later(self):
        for key in mail_config.HUB:
            del self.mail[key]
        self.assertEqual(mail_config._hub_errors(self.mail), [])

    def test_wrong_values(self):
        provider = self.mail["provider"]
        for key, value, message in (
                ("provider", None, "provider: give"), ("provider", {**provider, "password": "x"}, "provider: give"),
                ("provider", {**provider, "server": "192.0.2.1"}, "provider.server"), ("provider", {**provider, "port": 25}, "provider.port"),
                ("provider", {**provider, "port": 465}, "provider.port"), ("provider", {**provider, "password_env": "my secret"}, "never hold it"),
                ("return_address", None, "return_address"), ("recipients", ["example.net"], "never a whole domain"), ("recipients", ["*@example.net"], "never a whole domain"),
                ("recipients", ["other@example.net"], "root_to: isn't in recipients")):
            with self.subTest(key=key, value=value):
                self.setUp()
                self.mail[key] = value
                self.refused(message)

    def test_the_login_is_in_the_catalog_and_the_hub_in_the_inventory(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "config"
            shutil.copytree(CONFIG, root, ignore=shutil.ignore_patterns(".terraform"))
            path = root / mail_config.CONFIG
            path.write_text(path.read_text().replace("password_env: LDAP_BIND_PASSWORD", "password_env: NOT_THERE"))
            hosts = root / mail_config.INVENTORY
            inventory = yaml.safe_load(hosts.read_text())
            del inventory["all"]["children"]["mail_hub"]
            hosts.write_text(yaml.safe_dump(inventory))
            self.assertEqual(mail_config.validate(root), ["mail.yaml: provider.password_env: NOT_THERE is not in the secrets catalog",
                                                          "mail.yaml: the inventory needs a group mail_hub with exactly one host"])


if __name__ == "__main__":
    unittest.main()
