# check-fast: slow (over 20 s in make check; make check-fast leaves it out)
"""The primary's DNSSEC signing keys have a copy on the secondary, and a rebuilt primary gets them back before it signs."""

import base64
import grp
import os
from pathlib import Path
import pwd
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "orchestration/ansible/roles/bind9_server"
sys.path.insert(0, str(ROLE / "filter_plugins"))
import dnssec_keys  # noqa: E402

ZONES = ["lab.example.net", "2.0.192.in-addr.arpa"]
SECRET = "INVENTED-PRIVATE-HALF"


def names(zone, number):
    return [f"K{zone}.+013+{number:05}.{end}" for end in ("key", "private", "state")]


class CompareTests(unittest.TestCase):
    def compare(self, own=(), kept=()):
        return dnssec_keys.compare(ZONES, [f"/a/{name}" for name in own], [f"/b/{name}" for name in kept])

    def test_nothing_anywhere_is_a_first_time(self):
        self.assertEqual(self.compare(), {"new": ZONES, "strange": [], "back": []})

    def test_kept_keys_come_back_only_for_zones_without_their_own(self):
        kept = names(ZONES[0], 1) + names(ZONES[1], 2)
        found = self.compare(own=names(ZONES[0], 1), kept=kept)
        self.assertEqual((found["new"], found["strange"]), ([ZONES[1]], []))
        self.assertEqual(found["back"], [f"/b/{name}" for name in (names(ZONES[1], 2)[0], names(ZONES[1], 2)[2], names(ZONES[1], 2)[1])])

    def test_other_keys_than_the_kept_ones_are_strange(self):
        self.assertEqual(self.compare(own=names(ZONES[0], 7), kept=names(ZONES[0], 1))["strange"], [ZONES[0]])
        # One in common is the same line of keys: named replaces keys by itself with some policies.
        self.assertEqual(self.compare(own=names(ZONES[0], 7) + names(ZONES[0], 1), kept=names(ZONES[0], 1))["strange"], [])

    def test_a_key_without_its_private_half_does_not_count(self):
        half = [name for name in names(ZONES[0], 1) if not name.endswith(".private")]
        self.assertEqual(self.compare(own=half, kept=names(ZONES[0], 1))["new"], ZONES)
        self.assertEqual(self.compare(kept=half)["back"], [])

    def test_a_zone_inside_another_is_another_zone(self):
        found = dnssec_keys.compare(["example.net"], [], [f"/b/{name}" for name in names("lab.example.net", 1)])
        self.assertEqual(found, {"new": ["example.net"], "strange": [], "back": []})


@unittest.skipUnless(shutil.which("ansible-playbook"), "needs Ansible (run in the toolbox)")
@unittest.skipUnless(os.geteuid() == 0, "the copy belongs to root (the toolbox runs as root)")
class HandingOnTests(unittest.TestCase):
    """The role's own tasks in real plays: two invented hosts, both on a local connection, and a stand-in for named."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.own, self.copy = self.tmp / "one", self.tmp / "two/copy"
        self.own.mkdir()
        self.copy.parent.mkdir()
        (self.tmp / "ansible.cfg").write_text(f"[defaults]\nfilter_plugins = {ROLE / 'filter_plugins'}\n")

    def run_play(self, check=False, named=(), two=None, **settings):
        """`named` are the numbers of the keys that named makes, one per zone, when a zone has none.

        Always with a diff and as wordy as Ansible gets: no run may show a key.
        """
        hosts = {"one": {"ansible_connection": "local"}, "two": {"ansible_connection": "local", **(two or {})}}
        (self.tmp / "hosts.yml").write_text(yaml.safe_dump({"all": {"hosts": hosts}}))
        stand_in = "\n".join(f"ls '{self.own}'/K{zone}.*.private >/dev/null 2>&1 || for end in key state private; do "
                             f"echo '{SECRET}-{number}' > '{self.own}/K{zone}.+013+{number:05}'.$end; done" for zone, number in zip(ZONES, named))
        (self.tmp / "play.yml").write_text(yaml.safe_dump([{
            "hosts": "one", "gather_facts": False,
            "vars": {"bind9_server_zones": [{"name": zone} for zone in ZONES], "bind9_server_dnssec_policy": "default",
                     "bind9_server_dnssec_key_dir": str(self.own), "bind9_server_dnssec_copy_dir": str(self.copy),
                     "bind9_server_dnssec_copy_on": "two", "bind9_server_dnssec_new_keys": False, "bind9_server_transfer_retries": 1,
                     "bind9_server_user": pwd.getpwuid(os.getuid()).pw_name, **settings},
            "tasks": [{"ansible.builtin.import_tasks": str(ROLE / "tasks/dnssec-restore.yml")},
                      {"name": "named", "ansible.builtin.shell": stand_in or "true", "changed_when": False, "no_log": True},
                      {"ansible.builtin.import_tasks": str(ROLE / "tasks/dnssec-copy.yml"), "when": "not ansible_check_mode"}],
            "handlers": [{"name": "Reload named", "ansible.builtin.debug": {"msg": "RELOADED"}}],
        }]))
        done = subprocess.run(["ansible-playbook", "-i", "hosts.yml", "--diff", "-vvvv", *(["--check"] if check else []), "play.yml"],
                              cwd=self.tmp, capture_output=True, text=True, check=False,
                              env={**os.environ, "ANSIBLE_NOCOLOR": "1", "ANSIBLE_CONFIG": str(self.tmp / "ansible.cfg")})
        for shown in (SECRET, base64.b64encode(f"{SECRET}-1\n".encode()).decode()[:24]):  # as it is, and as it travels
            self.assertNotIn(shown, done.stdout + done.stderr)
        self.said = " ".join(done.stdout.split())
        return done

    def files(self, folder):
        return {path.name: path.read_text() for path in folder.iterdir()} if folder.exists() else {}

    def lose_the_primary(self):
        shutil.rmtree(self.own)
        self.own.mkdir()

    def test_the_first_run_copies_the_keys_for_root_only_and_a_second_changes_nothing(self):
        done = self.run_play(named=(1, 2))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(len(self.files(self.own)), 6)
        self.assertEqual(self.files(self.copy), self.files(self.own))
        self.assertEqual(stat.S_IMODE(self.copy.stat().st_mode), 0o700)
        for path in self.copy.iterdir():
            found = path.stat()
            self.assertEqual((stat.S_IMODE(found.st_mode), found.st_uid, found.st_gid), (0o600, 0, 0), path.name)
        again = self.run_play(named=(8, 9))
        self.assertIn("changed=0", again.stdout, again.stdout)

    def test_a_rebuilt_primary_signs_with_the_keys_that_it_had(self):
        self.run_play(named=(1, 2))
        before = self.files(self.own)
        self.lose_the_primary()
        done = self.run_play(named=(8, 9))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.files(self.own), before)
        self.assertIn("SIGNING KEYS COME BACK to one from two", self.said)
        self.assertIn("RELOADED", self.said)
        private = self.own / names(ZONES[0], 1)[1]
        self.assertEqual((stat.S_IMODE(private.stat().st_mode), grp.getgrgid(private.stat().st_gid).gr_name), (0o600, "root"))

    def test_a_restore_that_was_cut_off_begins_again(self):
        self.run_play(named=(1, 2))
        before = self.files(self.own)
        for zone, number in zip(ZONES, (1, 2)):
            (self.own / names(zone, number)[1]).unlink()
        self.assertEqual(self.run_play(named=(8, 9)).returncode, 0)
        self.assertEqual(self.files(self.own), before)

    def test_a_rebuilt_primary_stops_while_the_secondary_is_down(self):
        self.run_play(named=(1, 2))
        kept = self.files(self.copy)
        self.lose_the_primary()
        down = {"ansible_connection": "ssh", "ansible_host": "127.0.0.1", "ansible_port": 1, "ansible_ssh_retries": 0}
        done = self.run_play(named=(8, 9), two=down)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("can't be reached. named would make new ones", self.said)
        self.assertEqual((self.files(self.own), self.files(self.copy)), ({}, kept))
        # The operator can say that nothing is lost by new ones.
        self.assertEqual(self.run_play(named=(8, 9), two=down, bind9_server_dnssec_new_keys=True).returncode, 0, self.said)
        self.assertIn("SIGNING KEYS NOT COPIED: two can't be reached", self.said)
        self.assertEqual(self.files(self.copy), kept)

    def test_a_secondary_that_is_down_does_not_stop_a_primary_with_its_keys(self):
        self.run_play(named=(1, 2))
        done = self.run_play(two={"ansible_connection": "ssh", "ansible_host": "127.0.0.1", "ansible_port": 1, "ansible_ssh_retries": 0})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("SIGNING KEYS NOT COPIED", self.said)

    def test_a_copy_that_is_older_than_the_primarys_keys_is_brought_up_to_them(self):
        self.run_play(named=(1, 2))
        for name in names(ZONES[0], 5):  # named has made a second key for a zone since then
            (self.own / name).write_text(f"{SECRET}-5\n")
        (self.own / names(ZONES[0], 1)[2]).write_text("a newer state\n")
        done = self.run_play()
        self.assertEqual(done.returncode, 0, self.said)
        self.assertEqual(self.files(self.copy), self.files(self.own))
        self.assertEqual(len(self.files(self.own)), 9)

    def test_other_keys_than_the_kept_ones_are_refused_and_nothing_is_overwritten(self):
        self.run_play(named=(1, 2))
        kept = self.files(self.copy)
        self.lose_the_primary()
        self.run_play(named=(8, 9), bind9_server_dnssec_copy_on="")  # a primary that signed before it had a look
        self.assertIn("NO COPY OF THE SIGNING KEYS", self.said)
        own = self.files(self.own)
        done = self.run_play()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("but not those that two keeps", self.said)
        self.assertEqual((self.files(self.own), self.files(self.copy)), (own, kept))

    def test_check_mode_says_what_would_come_back_and_changes_nothing(self):
        self.run_play(named=(1, 2))
        self.lose_the_primary()
        done = self.run_play(check=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("SIGNING KEYS WOULD COME BACK to one from two", self.said)
        self.assertEqual(self.files(self.own), {})


class RoleTests(unittest.TestCase):
    def test_the_keys_come_back_before_the_zones_are_declared_and_the_copy_is_made_after(self):
        tasks = [task["name"] for task in yaml.safe_load((ROLE / "tasks/main.yml").read_text())]
        order = [tasks.index(name) for name in ("Create the DNSSEC key directory", "Bring kept signing keys back before named makes new ones",
                                                "Declare the zones", "Enable and start named", "Make sure that named has read its files",
                                                "Give the secondary a copy of the signing keys")]
        self.assertEqual(order, sorted(order))

    def test_every_task_that_holds_a_key_is_silent(self):
        def flat(tasks):
            for task in tasks:
                yield task
                yield from flat(task.get("block", []))

        for name in ("dnssec-restore.yml", "dnssec-copy.yml"):
            for task in flat(yaml.safe_load((ROLE / "tasks" / name).read_text())):
                if "ansible.builtin.slurp" in task or "ansible.builtin.copy" in task:
                    self.assertIs(task.get("no_log"), True, f"{name}: {task['name']}")


if __name__ == "__main__":
    unittest.main()
