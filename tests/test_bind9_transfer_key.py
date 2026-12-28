# check-fast: slow (over 20 s in make check; make check-fast leaves it out)
"""Zone transfers and NOTIFY between a primary and its own secondaries are signed with a key
that the primary makes and the converge hands on (bind9_server, dns-server.yaml transfer_key)."""

import datetime
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import unittest

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "orchestration/ansible/roles/bind9_server"
PLAYBOOKS = ROOT / "orchestration/ansible/playbooks"
KEY = {"name": "grumpylab-transfer", "algorithm": "hmac-sha256"}
OUTSIDE = "198.51.100.13"
# Stands in for BIND's tool, which the toolbox doesn't have: another secret on every call.
KEYGEN = """#!/bin/sh
printf 'key "%s" {\\n\\talgorithm %s;\\n\\tsecret "%s";\\n};\\n' "$3" "$2" "$(od -An -N16 -tx1 /dev/urandom | tr -d ' \\n' | base64)"
"""

# Answers from files: a signed transfer, this server's own SOA, or the primary's.
DIG = """case "$*" in
  *AXFR*) cat axfr;;
  *@127.0.0.1*) cat mine;;
  *) cat theirs; ! grep -q "^;;" theirs || exit 9;;
esac
"""


def render(**overrides) -> str:
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(ROLE / "templates")), undefined=jinja2.StrictUndefined)
    values = {
        "ansible_managed": "managed",
        "bind9_server_update_key": {},
        "bind9_server_transfer_key": KEY,
        "bind9_server_key_dir": "/etc/bind/keys",
        "bind9_server_zones": [{"name": "lab.example.net"}],
        "bind9_server_role": "primary",
        "bind9_server_primaries": [],
        "bind9_server_secondaries": ["192.0.2.32"],
        "bind9_server_outside_secondaries": [],
        "bind9_server_outside_notify_source": "",
        "bind9_server_zone_dir": "/var/lib/bind",
        "bind9_server_cache_dir": "/var/cache/bind",
        "bind9_server_dnssec_policy": "none",
        "bind9_server_dnssec_key_dir": "/var/lib/bind/keys",
    }
    values.update(overrides)
    return env.get_template("named.conf.local.j2").render(**values)


class ConfigurationTests(unittest.TestCase):
    def allowed(self, text):
        return re.search(r"allow-transfer \{ (.*?) \};", text).group(1).split("; ")

    def test_a_primary_wants_the_key_not_the_address(self):
        text = render()
        self.assertIn('include "/etc/bind/keys/transfer.key";', text)
        self.assertEqual(self.allowed(text), ["localhost", 'key "grumpylab-transfer"', "grumpylab-outside-secondaries;"])
        # NOTIFY to the secondary is signed, and still sent to its address.
        self.assertIn('server 192.0.2.32 { keys { "grumpylab-transfer"; }; };', text)
        self.assertIn("also-notify { 192.0.2.32; };", text)

    def test_a_secondary_signs_what_it_asks(self):
        text = render(bind9_server_role="secondary", bind9_server_primaries=["192.0.2.31"], bind9_server_secondaries=[])
        self.assertIn('primaries { 192.0.2.31 key "grumpylab-transfer"; };', text)
        self.assertNotIn("server 192.0.2.31", text)

    def test_the_transfer_key_changes_no_zone(self):
        text = render(bind9_server_update_key={"name": "grumpylab-update", "algorithm": "hmac-sha256"})
        self.assertIn('allow-update { key "grumpylab-update"; };', text)
        self.assertEqual(self.allowed(text)[1:3], ['key "grumpylab-transfer"', "grumpylab-outside-secondaries"])
        self.assertIn("allow-update { none; };", render())

    def test_outside_secondaries_stay_with_their_address(self):
        text = render(bind9_server_outside_secondaries=[OUTSIDE], bind9_server_outside_notify_source="192.0.2.53")
        self.assertIn("grumpylab-outside-secondaries;", text)
        self.assertEqual(re.findall(rf"(?m)^server {re.escape(OUTSIDE)} .*$", text),
                         [f"server {OUTSIDE} {{ notify-source 192.0.2.53; }};"])

    def test_without_the_key_everything_is_as_before(self):
        primary = render(bind9_server_transfer_key={})
        self.assertEqual(self.allowed(primary), ["localhost", "grumpylab-secondaries", "grumpylab-outside-secondaries;"])
        secondary = render(bind9_server_transfer_key={}, bind9_server_role="secondary", bind9_server_primaries=["192.0.2.31"])
        self.assertIn("primaries { 192.0.2.31; };", secondary)
        for text in (primary, secondary):
            self.assertNotIn("transfer.key", text)
            self.assertNotIn("keys {", text)
        self.assertEqual(yaml.safe_load((ROLE / "defaults/main.yml").read_text())["bind9_server_transfer_key"], {})


@unittest.skipUnless(shutil.which("ansible-playbook"), "needs Ansible (run in the toolbox)")
class HandingOnTests(unittest.TestCase):
    """The role's own tasks in real plays: two invented hosts, both on a local connection."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        keygen = self.tmp / "bin/tsig-keygen"
        keygen.parent.mkdir()
        keygen.write_text(KEYGEN)
        keygen.chmod(0o755)
        (self.tmp / "ansible.cfg").write_text(f"[defaults]\nlibrary = {ROLE.parents[1] / 'plugins/modules'}\n")  # not the repository's
        (self.tmp / "templates").symlink_to(ROLE / "templates")  # outside a role, they are looked for by the playbook
        for host in ("one", "two"):
            (self.tmp / host).mkdir()
        self.settings = {"bind9_server_transfer_key": KEY, "bind9_server_update_key": {}, "bind9_server_user": self.group()}

    def group(self) -> str:
        import grp
        return grp.getgrgid(os.getgid()).gr_name

    def run_play(self, limit="all", check=False, one=None, **settings):
        hosts = {name: {"bind9_server_role": role, "bind9_server_key_dir": str(self.tmp / name)}
                 for name, role in (("one", "primary"), ("two", "secondary"))}
        # The connection is the host's, not the play's: a variable of "one" can take it away.
        for name, settings_of in (("one", one or {}), ("two", {})):
            hosts[name] = {"ansible_connection": "local", **hosts[name], **settings_of}
        (self.tmp / "hosts.yml").write_text(yaml.safe_dump({"all": {"hosts": hosts}}))
        (self.tmp / "play.yml").write_text(yaml.safe_dump([{
            "hosts": "all", "gather_facts": False,
            "vars": {"ansible_managed": "managed", "bind9_server_transfer_key_from": "one", **self.settings, **settings},
            "tasks": [{"ansible.builtin.include_tasks": str(ROLE / "tasks/transfer-key.yml")}],
            "handlers": [{"name": "Reload named", "ansible.builtin.debug": {"msg": "RELOADED"}}],
        }]))
        return subprocess.run(["ansible-playbook", "-i", "hosts.yml", "--limit", limit, *(["--check"] if check else []), "play.yml"],
                              cwd=self.tmp, capture_output=True, text=True, check=False,
                              env={**os.environ, "PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}", "ANSIBLE_NOCOLOR": "1",
                                   "ANSIBLE_CONFIG": str(self.tmp / "ansible.cfg")})

    def key(self, host):
        path = self.tmp / host / "transfer.key"
        return path.read_text() if path.exists() else None

    def secret(self, host):
        return re.search(r'secret "([^"]+)"', self.key(host)).group(1)

    def test_one_run_makes_the_key_and_hands_it_on(self):
        first = self.run_play()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertEqual(self.key("one"), self.key("two"))
        self.assertEqual(stat.S_IMODE((self.tmp / "two/transfer.key").stat().st_mode), 0o640)
        self.assertNotIn(self.secret("one"), first.stdout + first.stderr)
        kept = self.key("one")
        again = self.run_play()
        self.assertEqual((again.returncode, self.key("one"), self.key("two")), (0, kept, kept), again.stdout)
        self.assertNotIn("RELOADED", again.stdout)
        self.assertEqual(len(re.findall(r"changed=0 ", again.stdout)), 2, again.stdout)

    def test_a_rebuilt_primary_has_a_new_key_and_the_next_run_hands_it_on(self):
        self.run_play()
        old = self.key("two")
        (self.tmp / "one/transfer.key").unlink()
        self.assertEqual(self.run_play().returncode, 0)
        self.assertNotEqual(self.key("two"), old)
        self.assertEqual(self.key("one"), self.key("two"))

    def test_a_secondary_alone_stops_while_the_primary_has_none(self):
        done = self.run_play(limit="two")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("Converge the primary first", done.stdout.replace("\n", " ").replace("  ", " "))
        self.assertIsNone(self.key("two"))
        # Once the primary has it, a run over the secondary alone is enough.
        self.assertEqual(self.run_play(limit="one").returncode, 0)
        self.assertEqual(self.run_play(limit="two").returncode, 0)
        self.assertEqual(self.key("one"), self.key("two"))

    def test_a_primary_that_is_down_leaves_the_key_as_it_is(self):
        self.run_play()
        kept = self.key("two")
        # A port where nothing listens: the host is down as far as Ansible can tell.
        down = {"ansible_connection": "ssh", "ansible_host": "127.0.0.1", "ansible_port": 1, "ansible_ssh_retries": 0}
        done = self.run_play(limit="two", one=down)
        said = " ".join(done.stdout.split())
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("KEY KEPT: one can't be reached", said)
        self.assertEqual(self.key("two"), kept)
        self.assertNotIn(self.secret("two"), done.stdout + done.stderr)
        # Without a key of its own there is nothing to go on with.
        (self.tmp / "two/transfer.key").unlink()
        done = self.run_play(limit="two", one=down)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("has no transfer key of its own yet", " ".join(done.stdout.split()))

    def test_check_mode_changes_nothing_and_says_what_it_can_not_show(self):
        done = self.run_play(check=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("NOT PREVIEWED on two: the transfer key", done.stdout.replace("\n", " ").replace("  ", " "))
        self.assertEqual((self.key("one"), self.key("two")), (None, None))

    def test_a_throwaway_key_from_the_controller_reaches_both(self):
        done = self.run_play(bind9_server_transfer_key={**KEY, "secret": "dGhyb3dhd2F5"}, bind9_server_transfer_key_from="")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((self.secret("one"), self.secret("two")), ("dGhyb3dhd2F5",) * 2)
        self.assertNotIn("dGhyb3dhd2F5", done.stdout + done.stderr)

    def test_a_kept_key_under_another_name_is_refused(self):
        self.run_play()
        done = self.run_play(bind9_server_transfer_key={**KEY, "name": "another"})
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("isn't the key another", done.stdout.replace("\n", " ").replace("  ", " "))


@unittest.skipUnless(shutil.which("ansible-playbook"), "needs Ansible (run in the toolbox)")
class CatchUpTests(unittest.TestCase):
    """A running secondary answers with its old copy, so only its serial shows whether it can still transfer."""

    def setUp(self):
        # The role from its reload to its end, in a real play. dig, rndc and the service are stand-ins.
        tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        start = [task["name"] for task in tasks].index("Apply configuration changes before checking transfers")
        # Not the hand-over of the signing keys: a file of its own, with a test of its own (test_bind9_dnssec_keys.py).
        self.tasks = [task for task in tasks[start:] if "ansible.builtin.import_tasks" not in task]
        [block] = [task["block"] for task in self.tasks if task["name"] == "Make sure that named has read its files"]
        reload = block[-1].pop("ansible.builtin.systemd_service")
        self.assertEqual(reload["state"], "reloaded")
        block[-1]["ansible.builtin.debug"] = {"msg": "RELOADED"}
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for folder in ("bin", "conf/keys"):
            (self.tmp / folder).mkdir(parents=True)
        for name, script in (("dig", DIG), ("rndc", 'case "$1" in status) cat status;; esac\n')):
            (self.tmp / "bin" / name).write_text(f"#!/bin/sh\ncd {self.tmp}\n{script}")
            (self.tmp / "bin" / name).chmod(0o755)
        self.changed = 1_790_000_000  # when the files were written
        for name in ("named.conf.options", "named.conf.local", "keys/transfer.key"):
            (self.tmp / "conf" / name).write_text("x")
            os.utime(self.tmp / "conf" / name, (self.changed, self.changed))
        self.say(status=self.read_at(60), mine=self.soa(5), theirs=self.soa(5), axfr=self.zone(5))

    def say(self, **answers):
        for name, text in answers.items():
            (self.tmp / name).write_text(text)

    def read_at(self, after):
        when = datetime.datetime.fromtimestamp(self.changed + after, datetime.timezone.utc)
        return f"version: BIND 9.20\nboot time: Mon, 01 Jan 2024 00:00:00 GMT\nlast configured: {when:%a, %d %b %Y %H:%M:%S} GMT\n"

    def soa(self, serial):
        return f"ns1.lab.example.net. hostmaster.example.net. {serial} 3600 900 1209600 300\n"

    def zone(self, serial):
        soa = f"lab.example.net.\t300\tIN\tSOA\t{self.soa(serial)}"
        return f"{soa}www.lab.example.net.\t300\tIN\tA\t192.0.2.80\n{soa}"

    def play(self, **settings):
        values = {**yaml.safe_load((ROLE / "defaults/main.yml").read_text()), "bind9_server_role": "secondary",
                  "bind9_server_primaries": ["192.0.2.31"], "bind9_server_zones": [{"name": "lab.example.net"}],
                  "bind9_server_conf_dir": str(self.tmp / "conf"), "bind9_server_key_dir": str(self.tmp / "conf/keys"),
                  "bind9_server_transfer_key": KEY, "bind9_server_transfer_retries": 1, **settings}
        (self.tmp / "play.yml").write_text(yaml.safe_dump([{
            "hosts": "two", "connection": "local", "gather_facts": False, "vars": values, "tasks": self.tasks}]))
        (self.tmp / "ansible.cfg").write_text("[defaults]\n")
        done = subprocess.run(["ansible-playbook", "-i", "two,", "play.yml"], cwd=self.tmp, capture_output=True, text=True,
                              check=False, env={**os.environ, "PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}",
                                                "ANSIBLE_NOCOLOR": "1", "ANSIBLE_CONFIG": str(self.tmp / "ansible.cfg")})
        return done.returncode, " ".join(done.stdout.split())

    def test_all_well(self):
        code, said = self.play()
        self.assertEqual(code, 0, said)
        for text in ("RELOADED", "NOT COMPARED", "SERIAL TOO HIGH", "changed: ["):
            self.assertNotIn(text, said)

    def test_files_that_named_has_not_read_are_loaded(self):
        for after, reloads in ((-3600, True), (0, True), (1, False)):  # in the same second it can't be told
            for role in ("primary", "secondary"):
                with self.subTest(after=after, role=role):
                    self.say(status=self.read_at(after))
                    code, said = self.play(bind9_server_role=role)
                    self.assertEqual((code, "RELOADED" in said), (0, reloads), said)

    def test_a_zone_that_does_not_arrive_names_the_primary_and_the_cause(self):
        self.say(theirs=self.soa(6))
        code, said = self.play()
        self.assertNotEqual(code, 0)
        self.assertIn("lab.example.net from 192.0.2.31 (serial 6 there, 5 here)", said)
        self.assertIn("the primary probably refuses the transfer", said)
        self.assertIn("If that doesn't help, reload named on the primary (rndc reload).", said)

    def test_a_primary_that_is_behind_is_said_and_no_reason_to_stop(self):
        self.say(theirs=self.soa(6), mine=self.soa(7))
        code, said = self.play()
        self.assertEqual(code, 0, said)
        self.assertIn("SERIAL TOO HIGH: two has lab.example.net with the serial 7, and its primary 192.0.2.31 has 6.", said)
        self.assertIn("rndc retransfer lab.example.net", said)

    def test_equal_serials_are_no_proof(self):
        for refused in ("", "; Transfer failed.\n", ";; Couldn't verify signature: expected a TSIG or SIG(0)\n"):
            with self.subTest(refused):
                self.say(axfr=refused)
                code, said = self.play()
                self.assertNotEqual(code, 0)
                self.assertIn("The primary 192.0.2.31 refuses a transfer of lab.example.net", said)
                self.assertIn("If that doesn't help, reload named on the primary (rndc reload).", said)
        self.assertEqual(self.play(bind9_server_transfer_key={})[0], 0)  # without a key nothing is asked

    def test_a_primary_that_gives_no_answer_is_said(self):
        for silence in ("", ";; communications error to 192.0.2.31#53: connection refused\n"):
            with self.subTest(silence):
                self.say(theirs=silence, axfr="")
                code, said = self.play()
                self.assertEqual(code, 0, said)
                self.assertIn("NOT COMPARED: the primary 192.0.2.31 gave no answer for lab.example.net", said)


class PlaybookTests(unittest.TestCase):
    def test_the_playbook_passes_the_key_and_where_it_is(self):
        converge = yaml.safe_load((PLAYBOOKS / "converge-dns-server.yml").read_text())
        role = next(r for r in converge[-1]["roles"] if r["role"] == "bind9_server")
        self.assertEqual(role["bind9_server_transfer_key"], "{{ dns_server_transfer_key }}")
        self.assertEqual(role["bind9_server_transfer_key_from"], "{{ dns_server_transfer_key_from }}")
        # Side by side, host by host: only then is the primary's key there when the secondary asks.
        self.assertNotIn("strategy", converge[-1])
        self.assertNotIn("serial", converge[-1])

    def test_every_task_that_can_show_the_key_is_silent(self):
        def flat(items):
            for item in items:
                yield item
                yield from flat(item.get("block", []))
        for task in flat(yaml.safe_load((ROLE / "tasks/transfer-key.yml").read_text())):
            text = yaml.safe_dump({key: value for key, value in task.items() if key != "block"})
            if re.search(r"slurp|b64decode|transfer\.key\.j2", text) and "assert" not in text:
                with self.subTest(task=task["name"]):
                    self.assertIs(task.get("no_log"), True)

    def test_the_validation_asks_with_and_without_the_key(self):
        text = (PLAYBOOKS / "validate-dns-server.yml").read_text()
        self.assertIn("-k /etc/bind/keys/transfer.key", text)
        self.assertIn("transferred the zone without the transfer key", text)


if __name__ == "__main__":
    unittest.main()
