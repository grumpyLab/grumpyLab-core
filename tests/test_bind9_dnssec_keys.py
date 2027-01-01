# check-fast: slow (600 s)
"""The primary's DNSSEC signing keys have a copy on the secondary, and a rebuilt primary gets them back before it signs."""

import base64
import grp
import hashlib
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


class Key:
    """An invented key in the three files that named writes. The halves don't belong together, but each is of the right size."""

    def __init__(self, zone, number, half=None):
        public = hashlib.sha512(f"{zone} {number}".encode()).digest()
        self.half = base64.b64encode(hashlib.sha256(f"private {zone} {half or number}".encode()).digest()).decode()
        text = base64.b64encode(public).decode()
        self.zone, self.tag = zone, dnssec_keys._tag(bytes((1, 1, 3, 13)) + public)
        self.name = f"K{zone}.+013+{self.tag:05}"
        self.files = {
            f"{self.name}.key": f"; This is a key-signing key, keyid {self.tag}, for {zone}.\n{zone}. 3600 IN DNSKEY 257 3 13 "
                                f"{text[:56]} {text[56:]}\n",
            f"{self.name}.private": f"Private-key-format: v1.3\nAlgorithm: 13 (ECDSAP256SHA256)\nPrivateKey: {self.half}\nCreated: 20261227000000\n",
            f"{self.name}.state": f"; This is the state of key {self.tag}, for {zone}.\nAlgorithm: 13\nLength: 256\nKSK: yes\nZSK: yes\n",
        }

    def write(self, folder):
        for name, text in self.files.items():
            (folder / name).write_text(text)

    def paths(self, *ends, folder="/b"):
        return [f"{folder}/{self.name}.{end}" for end in ends or ("key", "state", "private")]


DOWN = {"ansible_connection": "ssh", "ansible_host": "127.0.0.1", "ansible_port": 1, "ansible_ssh_retries": 0}
ONE, TWO, LATER, OTHER = Key(ZONES[0], 1), Key(ZONES[1], 2), Key(ZONES[0], 5), (Key(ZONES[0], 8), Key(ZONES[1], 9))


def read(folder, *files):
    return [{"item": f"{folder}/{name}", "content": base64.b64encode(text.encode()).decode()} for one in files for name, text in one.items()]


def without(key, end):
    return {name: text for name, text in key.files.items() if not name.endswith(end)}


def changed(key, end, text):
    return {**key.files, f"{key.name}.{end}": text}


class LookTests(unittest.TestCase):
    def look(self, own=(), kept=()):
        """Only what there is something to say about."""
        found = dnssec_keys.look(ZONES, read("/a", *own), read("/b", *kept))
        return {name: value for name, value in found.items() if value}

    def test_nothing_anywhere_is_a_first_time(self):
        self.assertEqual(self.look(), {"new": ZONES, "unkept": ZONES})

    def test_a_primary_and_its_copy(self):
        both = (ONE.files, TWO.files)
        self.assertEqual(self.look(both, both), {"whole": sorted(ONE.paths("key", "state", folder="/a") + TWO.paths("key", "state", folder="/a"))
                                                 + sorted(ONE.paths("private", folder="/a") + TWO.paths("private", folder="/a"))})

    def test_kept_keys_come_back_only_for_zones_without_their_own(self):
        found = self.look([ONE.files], [ONE.files, TWO.files])
        self.assertEqual((found["new"], found["back"]), ([ZONES[1]], TWO.paths()))
        self.assertFalse({"strange", "unkept", "broken"} & set(found))

    def test_other_keys_than_the_kept_ones_are_strange(self):
        self.assertEqual(self.look([LATER.files], [ONE.files])["strange"], [ZONES[0]])
        # One in common is the same line of keys: named replaces keys by itself with some policies.
        self.assertNotIn("strange", self.look([LATER.files, ONE.files], [ONE.files]))

    def test_a_key_that_the_primary_does_not_have_any_more_is_an_old_one(self):
        self.assertEqual(self.look([LATER.files], [LATER.files, ONE.files])["old"], [ONE.name])

    def test_a_file_that_is_no_good_is_named_with_the_reason(self):
        good = ONE.files[f"{ONE.name}.private"]
        for end, text, reason in (
                ("private", "", "is empty"), ("private", "\n", "is empty"), ("private", good[:70], "holds no whole private key"),
                ("private", good.replace(ONE.half, ONE.half[:20]), "holds no whole private key"),
                ("private", good.replace(": 13", ": 14"), "names no or another algorithm"),
                ("key", "", "is empty"), ("key", LATER.files[f"{LATER.name}.key"], "holds another public key than its name says, or not a whole one"),
                ("key", ONE.files[f"{ONE.name}.key"][:-20], "holds another public key than its name says, or not a whole one"),
                ("state", "", "is empty")):
            with self.subTest(end=end, text=text):
                bad = changed(ONE, end, text)
                for kept in ([], [ONE.files], [bad]):  # equal broken files are no better
                    found = self.look([bad], kept)
                    self.assertEqual(found["broken"], [f"{ONE.name}.{end} {reason}"])
                    self.assertIn(ZONES[0], found["new"])
                    self.assertNotIn(ONE.half[:12], str(found))
                self.assertEqual(self.look([], [bad])["kept_broken"], [f"{ONE.name}.{end} {reason}"])
                self.assertNotIn("back", self.look([], [bad]))
                # A copy that is no good is written again from a good primary.
                self.assertFalse({"broken", "kept_broken", "other"} & set(self.look([ONE.files], [bad])))

    def test_a_key_without_one_of_its_halves(self):
        half = without(ONE, ".private")
        self.assertEqual(self.look([half])["broken"], [f"{ONE.name}.private is missing"])
        self.assertEqual(self.look([], [half])["kept_broken"], [f"{ONE.name}.private is missing"])
        self.assertEqual(self.look([without(ONE, ".key")], [ONE.files])["broken"], [f"{ONE.name}.key is missing"])
        # A restore that was cut off: the private half is written last.
        again = self.look([half], [ONE.files])
        self.assertEqual((again.get("broken"), again["back"]), (None, ONE.paths()))

    def test_another_key_under_the_same_name(self):
        twin = Key(ZONES[0], 1, half="twin")
        self.assertEqual(self.look([twin.files], [ONE.files])["other"], [f"{ONE.name}.private"])
        # New dates are the same key, which goes into the copy again.
        dated = changed(ONE, "private", ONE.files[f"{ONE.name}.private"] + "SyncPublish: 20261228000000\n")
        found = self.look([dated], [ONE.files])
        self.assertEqual((found.get("other"), found["uncopied"]), (None, [f"{ONE.name}.private"]))

    def test_a_private_half_without_the_zero_bytes_at_its_beginning_is_whole(self):
        """BIND 9.18 leaves them out, and 9.20 writes the same key with them."""
        for algorithm, size in ((13, 32), (14, 48)):
            def private(half, end="\nCreated: 20261227000000\n"):
                return dnssec_keys._private(f"Private-key-format: v1.3\nAlgorithm: {algorithm} (X)\nPrivateKey: "
                                            f"{base64.b64encode(half).decode()}{end}", algorithm, 1)

            for zeros in range(4):
                short = bytes(range(1, size + 1 - zeros))
                with self.subTest(algorithm=algorithm, zeros=zeros):
                    self.assertEqual(private(short)[0], "")
                    self.assertEqual(private(short), private(bytes(zeros) + short))
                    self.assertNotEqual(private(short), private(short[:-1] + b"x"))
            for half in (bytes(range(1, size - 3)), bytes(range(size + 1))):  # four too few, and one too many
                self.assertEqual(private(half)[0], "holds no whole private key")
            # Cut off in the middle of the line: a few bytes are missing at the end, not at the beginning.
            self.assertEqual(private(bytes(range(1, size - 1)), end="")[0], "holds no whole private key")
        self.assertEqual(dnssec_keys._private("Algorithm: 15 (ED25519)\nPrivateKey: " + base64.b64encode(b"x" * 31).decode() + "\n", 15, 1)[0],
                         "holds no whole private key")

    def test_a_short_key_goes_through_and_its_filled_up_copy_is_the_same_key(self):
        half = b"\0" + bytes(range(1, 32))
        name = f"{ONE.name}.private"
        filled = changed(ONE, "private", ONE.files[name].replace(ONE.half, base64.b64encode(half).decode()))
        short = changed(ONE, "private", ONE.files[name].replace(ONE.half, base64.b64encode(half[1:]).decode()))
        for own, kept in ((short, short), (short, filled), (filled, short)):
            found = self.look([own], [kept])
            self.assertFalse({"broken", "other"} & set(found), found)
            self.assertEqual(found.get("uncopied"), None if own == kept else [name])
        self.assertEqual(self.look([], [short])["back"], ONE.paths())

    def test_a_zone_inside_another_is_another_zone(self):
        self.assertEqual(dnssec_keys.look(["example.net"], [], read("/b", ONE.files))["unkept"], ["example.net"])

    def test_the_number_of_a_key_that_everybody_can_look_up(self):
        # The root zone's key-signing key of 2017.
        key = ("AwEAAaz/tAm8yTn4Mfeh5eyI96WSVexTBAvkMgJzkKTOiW1vkIbzxeF3+/4RgWOq7HrxRixHlFlExOLAJr5emLvN7SWXgnLh4+B5xQlNVz8Og8kvArMtNROxVQuCaSnIDdD5"
               "LKyWbRd2n9WGe2R8PzgCmr3EgVLrjyBxWezF0jLHwVN8efS3rCj/EWgvIWgb9tarpVUDK/b58Da+sqqls3eNbuv7pr+eoZG+SrDK6nWeL3c6H5Apxz7LjVc1uTIdsIXxuOLY"
               "A4/ilBmSVIzuDWfdRUfhHdY6+cn8HFRm+2hM8AnXGXws9555KrUB5qihylGa8subX2Nn6UwNR1AkUTV74bU=")
        self.assertEqual(dnssec_keys._tag(bytes((1, 1, 3, 8)) + base64.b64decode(key)), 20326)


@unittest.skipUnless(shutil.which("make"), "needs make")
class SwitchTests(unittest.TestCase):
    """DNS_NEW_SIGNING_KEYS counts for the one run on whose command line it stands."""

    def make(self, *args, **environment):
        text = (ROOT / "Makefile").read_text()
        lines = text[text.index("DNS_NEW_KEYS_ARGS = "):text.index("dns-server-converge: ansible-keys-prepare")]
        self.assertIn("$(DNS_NEW_KEYS_ARGS) $(ANSIBLE_CHECK_ARGS)", text)
        clean = {name: value for name, value in os.environ.items() if name not in ("MAKEFLAGS", "MAKELEVEL", "DNS_NEW_SIGNING_KEYS")}
        return subprocess.run(["make", "-s", "-f", "-", "show", *args], input=f"{lines}show:\n\t@echo 'args:$(DNS_NEW_KEYS_ARGS)'\n",
                              capture_output=True, text=True, check=False, env={**clean, **environment})

    def test_it_counts_only_on_the_command_line(self):
        self.assertEqual(self.make().stdout, "args:\n")
        self.assertEqual(self.make("DNS_NEW_SIGNING_KEYS=1").stdout, "args:-e bind9_server_dnssec_new_keys=true\n")
        left = self.make(DNS_NEW_SIGNING_KEYS="1")
        self.assertNotEqual(left.returncode, 0)
        self.assertIn("set outside the command line", left.stderr)
        self.assertNotEqual(self.make("DNS_NEW_SIGNING_KEYS=yes").returncode, 0)


@unittest.skipUnless(shutil.which("ansible-playbook"), "needs Ansible (run in the toolbox)")
@unittest.skipUnless(os.geteuid() == 0, "the copy belongs to root (the toolbox runs as root)")
class HandingOnTests(unittest.TestCase):
    """The role's own tasks in real plays: two invented hosts, both on a local connection, and a stand-in for named."""

    @classmethod
    def setUpClass(cls):
        cls.signed = Path(cls.enterClassContext(tempfile.TemporaryDirectory())) / "signed"

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.own, self.copy = self.tmp / "one", self.tmp / "two/copy"
        self.own.mkdir()
        self.copy.parent.mkdir()
        (self.tmp / "ansible.cfg").write_text(f"[defaults]\nfilter_plugins = {ROLE / 'filter_plugins'}\nlibrary = {ROLE.parents[1] / 'plugins/modules'}\n"
                                              "[connection]\npipelining = True\n")

    def run_play(self, check=False, named=(), two=None, only_check=False, zones=ZONES[:1], **settings):
        """`named` are the keys that named makes, one per zone, when a zone has none.

        Always with a diff and as wordy as Ansible gets: no run may show a key.
        """
        hosts = {"one": {"ansible_connection": "local"}, "two": {"ansible_connection": "local", **(two or {})}}
        (self.tmp / "hosts.yml").write_text(yaml.safe_dump({"all": {"hosts": hosts}}))
        made = self.tmp / "made"
        shutil.rmtree(made, ignore_errors=True)
        for key in named:
            (made / key.name).mkdir(parents=True)
            key.write(made / key.name)
        stand_in = "\n".join(f"ls '{self.own}'/K{key.zone}.*.private >/dev/null 2>&1 || cp '{made / key.name}'/* '{self.own}'" for key in named)
        tasks = [{"ansible.builtin.import_tasks": str(ROLE / "tasks/dnssec-restore.yml")},
                 {"name": "named", "ansible.builtin.shell": stand_in or "true", "changed_when": False, "no_log": True},
                 {"ansible.builtin.import_tasks": str(ROLE / "tasks/dnssec-copy.yml"), "when": "not ansible_check_mode"}]
        if only_check:
            tasks = [{"ansible.builtin.import_tasks": str(ROLE / "tasks/dnssec-check.yml")}]
        (self.tmp / "play.yml").write_text(yaml.safe_dump([{
            "hosts": "one", "gather_facts": False,
            "vars": {"bind9_server_zones": [{"name": zone} for zone in zones], "bind9_server_dnssec_policy": "default",
                     "bind9_server_dnssec_key_dir": str(self.own), "bind9_server_dnssec_copy_dir": str(self.copy),
                     "bind9_server_dnssec_copy_on": "two", "bind9_server_dnssec_new_keys": False, "bind9_server_transfer_retries": 1,
                     "bind9_server_user": pwd.getpwuid(os.getuid()).pw_name, **settings},
            "tasks": tasks,
            "handlers": [{"name": "Reload named", "ansible.builtin.debug": {"msg": "RELOADED"}}],
        }]))
        done = subprocess.run(["ansible-playbook", "-i", "hosts.yml", "--diff", "-vvvv", *(["--check"] if check else []), "play.yml"],
                              cwd=self.tmp, capture_output=True, text=True, check=False,
                              env={**os.environ, "ANSIBLE_NOCOLOR": "1", "ANSIBLE_CONFIG": str(self.tmp / "ansible.cfg")})
        for key in (ONE, TWO, LATER, *OTHER):  # as it is in its file, and as the file travels
            for shown in (key.half, base64.b64encode(key.files[f"{key.name}.private"].encode()).decode()[:200]):
                self.assertNotIn(shown, done.stdout + done.stderr)
        self.said = " ".join(done.stdout.split())
        return done

    def first_run(self):
        """A primary that signs and its copy, as a first run leaves them: one real run, then the same files for each case."""
        if self.signed.exists():
            self.lose_the_primary()
            shutil.copytree(self.signed / "one", self.own, dirs_exist_ok=True)
            shutil.copytree(self.signed / "copy", self.copy)
            return
        done = self.run_play(named=(ONE,))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.files(self.copy), ONE.files)
        shutil.copytree(self.own, self.signed / "one")
        shutil.copytree(self.copy, self.signed / "copy")

    def files(self, folder):
        return {path.name: path.read_text() for path in folder.iterdir()} if folder.exists() else {}

    def lose_the_primary(self):
        shutil.rmtree(self.own)
        self.own.mkdir()

    def test_the_first_run_copies_the_keys_for_root_only_and_a_second_changes_nothing(self):
        done = self.run_play(named=(ONE, TWO), zones=ZONES)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(len(self.files(self.own)), 6)
        self.assertEqual(self.files(self.copy), self.files(self.own))
        self.assertEqual(stat.S_IMODE(self.copy.stat().st_mode), 0o700)
        for path in self.copy.iterdir():
            found = path.stat()
            self.assertEqual((stat.S_IMODE(found.st_mode), found.st_uid, found.st_gid), (0o600, 0, 0), path.name)
        again = self.run_play(named=OTHER, zones=ZONES)
        self.assertIn("changed=0", again.stdout, again.stdout)

    def test_what_a_killed_run_left_beside_a_kept_key_goes_and_is_named(self):
        """In spite of no_log, and without the key: run_play looks for that in all that is said."""
        self.first_run()
        kept = self.files(self.copy)
        left = self.copy / f".{ONE.name}.private.part"
        left.write_text(ONE.files[f"{ONE.name}.private"])
        done = self.run_play(named=OTHER[:1])
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.files(self.copy), kept)
        self.assertIn(f"{left}: left by a run that was killed", " ".join((done.stdout + done.stderr).split()))

    def test_a_rebuilt_primary_signs_with_the_keys_that_it_had(self):
        self.first_run()
        before = self.files(self.own)
        self.lose_the_primary()
        done = self.run_play(named=OTHER[:1])
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.files(self.own), before)
        self.assertIn("SIGNING KEYS COME BACK to one from two", self.said)
        self.assertIn("RELOADED", self.said)
        private = self.own / f"{ONE.name}.private"
        self.assertEqual((stat.S_IMODE(private.stat().st_mode), grp.getgrgid(private.stat().st_gid).gr_name), (0o600, "root"))

    def test_a_restore_that_was_cut_off_begins_again(self):
        self.first_run()
        before = self.files(self.own)
        (self.own / f"{ONE.name}.private").unlink()
        self.assertEqual(self.run_play(named=OTHER[:1]).returncode, 0)
        self.assertEqual(self.files(self.own), before)

    def test_a_rebuilt_primary_stops_while_the_secondary_is_down(self):
        self.first_run()
        kept = self.files(self.copy)
        self.lose_the_primary()
        done = self.run_play(named=OTHER[:1], two=DOWN)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("can't be reached. named would make new ones", self.said)
        self.assertEqual((self.files(self.own), self.files(self.copy)), ({}, kept))
        # The operator can say that nothing is lost by new ones.
        self.assertEqual(self.run_play(named=OTHER[:1], two=DOWN, bind9_server_dnssec_new_keys=True).returncode, 0, self.said)
        self.assertIn("SIGNING KEYS NOT COPIED: two can't be reached", self.said)
        self.assertEqual(self.files(self.copy), kept)
        self.assertIn(f"NEW SIGNING KEYS on one for {ZONES[0]}.", self.said)

    def test_a_primary_without_keys_stops_also_under_insecure_while_the_secondary_is_down(self):
        self.first_run()
        self.lose_the_primary()
        done = self.run_play(two=DOWN, bind9_server_dnssec_policy="insecure")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("can't be reached. The zones would lose their signatures at once", self.said)
        self.assertEqual(self.run_play(bind9_server_dnssec_policy="insecure").returncode, 0, self.said)
        self.assertEqual(self.files(self.own), self.files(self.copy))

    def test_a_broken_key_never_replaces_the_good_copy(self):
        """Each way in which a file can be no good is in LookTests."""
        self.first_run()
        kept = self.files(self.copy)
        name = f"{ONE.name}.private"
        for text, new_keys in (("", False), (Key(ZONES[0], 1, half="twin").files[name], True)):
            (self.own / name).write_text(text)
            own = self.files(self.own)
            self.assertNotEqual(self.run_play(bind9_server_dnssec_new_keys=new_keys).returncode, 0)
            self.assertIn(name, self.said)
            self.assertIn("Nothing was copied.", self.said)
            self.assertEqual((self.files(self.own), self.files(self.copy)), (own, kept))
        # What the message says to do.
        self.lose_the_primary()
        self.assertEqual(self.run_play(named=OTHER[:1]).returncode, 0, self.said)
        self.assertEqual(self.files(self.own), kept)

    def test_a_copy_that_is_no_good_stops_a_rebuilt_primary_and_is_healed_by_a_good_one(self):
        self.first_run()
        good = self.files(self.own)
        (self.copy / f"{ONE.name}.private").write_text("")
        self.assertNotEqual(self.run_play(only_check=True).returncode, 0)
        self.assertEqual(self.run_play().returncode, 0, self.said)
        self.assertEqual(self.files(self.copy), good)
        (self.copy / f"{ONE.name}.private").write_text("")
        self.lose_the_primary()
        self.assertNotEqual(self.run_play(named=OTHER[:1]).returncode, 0)
        self.assertIn(f"is no good: {ONE.name}.private is empty", self.said)
        self.assertEqual(self.files(self.own), {})

    def test_after_new_keys_every_run_names_the_old_ones_until_they_are_moved_out(self):
        self.first_run()
        self.lose_the_primary()
        self.run_play(named=OTHER[:1], two=DOWN, bind9_server_dnssec_new_keys=True)
        self.assertNotEqual(self.run_play().returncode, 0, "the switch counts for one run")
        self.assertEqual(self.run_play(bind9_server_dnssec_new_keys=True).returncode, 0, self.said)
        for only_check in (False, True):
            self.assertEqual(self.run_play(only_check=only_check).returncode, 2 if only_check else 0)
            self.assertIn(f"OLD SIGNING KEYS IN THE COPY on two, in {self.copy}: {ONE.name}.", self.said)
        for path in ONE.paths(folder=self.copy):
            Path(path).unlink()
        self.assertEqual(self.run_play().returncode, 0)
        self.assertNotIn("OLD SIGNING KEYS", self.said)
        self.assertEqual(self.run_play(only_check=True).returncode, 0, self.said)

    def test_the_validation_wants_a_key_for_each_zone_and_the_same_in_the_copy(self):
        self.assertNotEqual(self.run_play(only_check=True).returncode, 0)
        self.assertIn(f"ZONE WITHOUT A SIGNING KEY on one, in {self.own}: {ZONES[0]}.", self.said)
        self.first_run()
        self.assertEqual(self.run_play(only_check=True).returncode, 0, self.said)
        self.assertIn("changed=0", self.said)
        self.assertNotEqual(self.run_play(only_check=True, two=DOWN).returncode, 0)
        self.assertIn("(NOT REACHED)", self.said)
        for folder in (self.own, self.copy):  # equal, and both no good
            (folder / f"{ONE.name}.private").write_text("")
        self.assertNotEqual(self.run_play(only_check=True).returncode, 0)
        self.assertIn(f"{ONE.name}.private is empty", self.said)
        self.lose_the_primary()
        TWO.write(self.own)  # one zone of two
        self.assertNotEqual(self.run_play(only_check=True, zones=ZONES).returncode, 0)
        self.assertIn(f"{self.own}: {ZONES[0]}. No DS record", self.said)

    def test_a_secondary_that_is_down_does_not_stop_a_primary_with_its_keys(self):
        self.first_run()
        done = self.run_play(two=DOWN)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("SIGNING KEYS NOT COPIED", self.said)

    def test_a_copy_that_is_older_than_the_primarys_keys_is_brought_up_to_them(self):
        self.first_run()
        LATER.write(self.own)  # named has made a second key for a zone since then
        with (self.own / f"{ONE.name}.state").open("a") as state:
            state.write("DNSKEYState: omnipresent\n")
        done = self.run_play()
        self.assertEqual(done.returncode, 0, self.said)
        self.assertEqual(self.files(self.copy), self.files(self.own))
        self.assertEqual(len(self.files(self.own)), 6)

    def test_other_keys_than_the_kept_ones_are_refused_and_nothing_is_overwritten(self):
        self.first_run()
        kept = self.files(self.copy)
        self.lose_the_primary()
        self.run_play(named=OTHER[:1], bind9_server_dnssec_copy_on="")  # a primary that signed before it had a look
        self.assertIn("NO COPY OF THE SIGNING KEYS", self.said)
        own = self.files(self.own)
        done = self.run_play()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("but not those that two keeps", self.said)
        self.assertEqual((self.files(self.own), self.files(self.copy)), (own, kept))

    def test_check_mode_says_what_would_come_back_and_changes_nothing(self):
        self.first_run()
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

    def test_every_task_that_holds_a_key_is_silent_and_puts_it_in_no_temporary_file(self):
        def flat(tasks):
            for task in tasks:
                yield task
                yield from flat(task.get("block", []))

        silent = 0
        for path in sorted((ROLE / "tasks").glob("dnssec-*.yml")):
            for task in flat(yaml.safe_load(path.read_text())):
                self.assertFalse({"ansible.builtin.copy", "ansible.builtin.template"} & set(task), f"{path.name}: {task['name']}")
                if "block" not in task and ("ansible.builtin.slurp" in task or ".results" in str(task)):
                    self.assertIs(task.get("no_log"), True, f"{path.name}: {task['name']}")
                    silent += 1
        self.assertEqual(silent, 5)
        self.assertIn("\npipelining = True\n", (ROOT / "orchestration/ansible/ansible.cfg").read_text())


if __name__ == "__main__":
    unittest.main()
