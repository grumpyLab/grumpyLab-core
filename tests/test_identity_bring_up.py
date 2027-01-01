# check-fast: slow (121 s)
"""make identity-bring-up: a new directory on LDAP servers that have none (grumpyLab-core, docs/runbooks/converge-identity-server.md)."""

import contextlib
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest import mock

import yaml

import configuration

ROOT = Path(__file__).resolve().parents[1]
PLAYBOOKS = ROOT / "orchestration/ansible/playbooks"
_LIVE = contextlib.ExitStack()


def setUpModule():
    configuration.live_copy(_LIVE, fakes={"ansible-playbook": configuration.passthrough("ansible-playbook")})


def tearDownModule():
    _LIVE.close()


def load(path, name):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


rules = load(PLAYBOOKS / "filter_plugins/directory_bring_up.py", "directory_bring_up")
export = load(PLAYBOOKS / "filter_plugins/directory_export.py", "directory_export")
state = load(PLAYBOOKS / "files/directory-state.py", "directory_state")
guard = load(ROOT / "scripts/agent-guard", "agent_guard_for_bring_up")


def server(name, entries=0, csn=(), note=None, why=""):
    return {"name": name, "entries": entries, "csn": list(csn), "note": note and {"time": "2026-01-02T03:04:05+00:00", "csn": list(note)}, "why": why}


class DecisionTests(unittest.TestCase):
    def decide(self, *states):
        return rules.directory_bring_up(list(states))

    def test_empty_servers_get_a_new_directory(self):
        self.assertEqual(self.decide(server("a"), server("b"))["do"], "new")
        self.assertEqual(self.decide(server("a"))["do"], "new")

    def test_its_own_unfinished_run_goes_on(self):
        for other in (server("b"), server("b", 6, ["1"])):
            self.assertEqual(self.decide(server("a", 6, ["1"], ["1"]), other)["do"], "finish")

    def test_an_unfinished_run_goes_on_only_with_the_export_that_it_loaded(self):
        """FROM was forgotten, the run stopped after the loading, and started again with FROM: that is no directory from the export."""
        empty, loaded = server("a", 6, ["1"], ["1"]), server("a", 606, ["1"], ["1"])
        loaded["note"]["export"] = "sum"
        for first, source, do, why in ((empty, "sum", "refuse", "without an export"), (loaded, "other", "refuse", "FROM names another one"), (loaded, "sum", "finish-export", "the one that FROM names"),
                                       (loaded, "", "finish-export", "from an export"), (empty, "", "finish", "nobody is in it")):
            found = rules.directory_bring_up([first, server("b")], source)
            self.assertEqual(found["do"], do, found)
            self.assertIn(why, found["why"])

    def test_a_directory_in_use_is_refused(self):
        for first, other, why in (
                (server("a", 6, ["1"]), server("b", 6, ["1"]), "in use"),  # no note: a finished run, or none
                (server("a", 7, ["2"], ["1"]), server("b", 7, ["2"]), "in use"),  # somebody was added since
                (server("a", 6, ["2"], ["1"]), server("b", 6, ["2"]), "in use"),  # a new password
                (server("a", 6, ["1"], ["1"]), server("b", 9, ["7"]), "in use"),  # the other has a directory of its own
                (server("a", 6, [], []), server("b", 6, []), "in use")):  # no mark says nothing
            found = self.decide(first, other)
            self.assertEqual(found["do"], "refuse", found)
            self.assertIn(why, found["why"])

    def test_one_that_was_lost_is_no_new_directory(self):
        for states, holds in (((server("a", 6, ["1"]), server("b")), "a holds a directory, and b doesn't"), ((server("a"), server("b", 6, ["1"])), "b holds a directory, and a doesn't"),
                              ((server("a", 7, ["2"], ["1"]), server("b")), "a holds")):
            found = self.decide(*states)
            self.assertEqual(found["do"], "refuse")
            self.assertIn(holds, found["why"])
            self.assertIn('"One server lost"', found["why"])

    def test_what_nobody_could_read_is_not_empty(self):
        for states in ((server("a", why="it did not answer"), server("b")), (server("a"), server("b", why="it did not answer")),
                       (server("a", 6, ["1"], ["1"]), server("b", why="it did not answer"))):
            found = self.decide(*states)
            self.assertEqual(found["do"], "refuse")
            self.assertIn("it did not answer", found["why"])
        self.assertEqual(self.decide()["do"], "refuse")

    def test_the_sections_it_names_are_there(self):
        runbook = (ROOT / rules.RUNBOOK).read_text()
        for title in ("One server lost", "A bring-up that was killed", "A bring-up with the wrong entries"):
            self.assertIn(f"# {title}", runbook)

    def test_each_server_needs_a_certificate_of_its_own(self):
        def entry(name, *hosts, path=rules.CERTIFICATE):
            return {"name": name, "targets": [{"hosts": list(hosts), "files": [{"content": "fullchain", "path": path}]}]}
        both = [entry("b-ldap", "b"), entry("web", "a", path="/etc/web.crt"), entry("a-ldap", "a")]
        self.assertEqual(rules.directory_certificates(both, ["a", "b"]), {"names": ["a-ldap", "b-ldap"], "problems": []})
        self.assertIn("b has no certificate", rules.directory_certificates(both[1:], ["a", "b"])["problems"][0])
        self.assertIn("a has 2 certificates", rules.directory_certificates([*both, entry("more", "a")], ["a", "b"])["problems"][0])
        self.assertTrue(rules.directory_certificates([entry("a; reboot", "a")], ["a"])["problems"])
        self.assertTrue(rules.directory_certificates(None, ["a"])["problems"])


class StateTests(unittest.TestCase):
    CONFIGURED = "dn: olcDatabase={-1}frontend,cn=config\nolcDatabase: {-1}frontend\n\ndn: x\nolcDatabase: {0}config\n\ndn: y\nolcDatabase: {1}mdb\nolcDbDirectory: FOLDER\n"

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.usual, self.other = self.folder / "usual", self.folder / "other"
        for folder in (self.usual, self.other, self.folder / "slapd.d"):
            folder.mkdir()
        for name, value in (("DATABASES", str(self.usual)), ("NOTE", str(self.folder / "note")), ("CONFIGURATIONS", (str(self.folder / "slapd.d"),))):
            self.enterContext(mock.patch.object(state, name, value))

    def look(self, entries=None, configuration=None, more=""):
        """`entries` is what a stand-in for slapcat does for a database; None: there is no slapcat."""
        program = self.folder / "slapcat"
        (self.folder / "configuration").write_text((configuration or self.CONFIGURED).replace("FOLDER", str(self.usual)) + more.replace("OTHER", str(self.other)))
        program.write_text(f"#!/bin/sh\nif [ $2 = 0 ]; then {'cat ' + str(self.folder / 'configuration') if configuration != 'fails' else 'echo no such file >&2; exit 1'}; exit; fi\n{entries}\n")
        program.chmod(0o755)
        with mock.patch.object(state.shutil, "which", lambda *_, **__: str(program) if entries is not None else None):
            try:
                return state.state()
            except state.Unknown as error:
                return str(error)

    EMPTY = {"entries": 0, "people": 0, "csn": [], "note": None, "why": ""}

    def test_a_server_without_slapd_or_its_configuration_is_empty(self):
        self.assertEqual(self.look(), self.EMPTY)
        (self.folder / "slapd.d").rmdir()
        self.assertEqual(self.look("exit 1"), self.EMPTY)  # nobody asks slapcat there
        (self.usual / "data.mdb").touch()
        for entries in (None, "exit 1"):
            self.assertIn("data.mdb is there, and no configuration of slapd names it", self.look(entries))

    def test_it_counts_and_shows_no_name(self):
        (self.usual / "data.mdb").touch()
        self.assertEqual(self.look("true"), self.EMPTY)
        (self.folder / "note").write_text('{"time": "t", "csn": ["2#", "1#"], "entries": 9, "people": 3}')
        found = self.look("printf 'dn: dc=x\ncontextCSN: 2#\ncontextCSN: 1#\nuserPassword:: invented\n\ndn: uid=ann, OU=People,dc=x\n\ndn:: dWlkPWLDtmIsb3U9cGVvcGxlLGRjPXg=\n\ndn: ou=people,dc=x\n'")
        self.assertEqual(found, {"entries": 4, "people": 2, "csn": ["1#", "2#"], "note": {"time": "t", "csn": ["1#", "2#"], "entries": 9, "people": 3, "export": ""}, "why": ""})

    def test_whatever_slapcat_can_not_read_is_not_empty(self):
        """Also without a database file, and with slapd's own words."""
        for there in (False, True):
            (self.usual / "data.mdb").touch() if there else None
            said = self.look("echo 'bi_db_open failed! (2)' >&2; exit 1")
            self.assertIn("slapcat can't read database 1 (it ended with 1): bi_db_open failed! (2)", said)
            self.assertIn("slapcat can't read the configuration of slapd (it ended with 1): no such file", self.look("true", "fails"))
        with mock.patch.object(state, "SECONDS", 0.3):
            self.assertIn("no answer", self.look("exec sleep 5"))

    def test_every_database_is_read_where_the_configuration_says(self):
        second = "\ndn: z\nolcDatabase: {2}mdb\nolcDbDirectory: OTHER\n"
        found = self.look("[ $2 = 2 ] && printf 'dn: dc=other\ncontextCSN: 7#\n'; true", more=second)
        self.assertEqual((found["entries"], found["csn"]), (1, ["7#"]))
        self.assertIn("can't read database 2", self.look("[ $2 = 1 ]", more=second))
        # The usual folder has a database that this configuration doesn't name.
        (self.usual / "data.mdb").touch()
        self.assertIn("no configuration of slapd names it", self.look("true", self.CONFIGURED.replace("FOLDER", str(self.other))))
        self.assertIn("doesn't know", self.look("true", self.CONFIGURED.replace("olcDbDirectory:", "olcDbDirectory::")))

    @unittest.skipUnless(os.getuid() == 0, "needs root, to give a file away")
    def test_a_database_that_slapd_can_not_open(self):
        (self.usual / "data.mdb").touch()
        os.chown(self.usual, 1501, 1501)
        said = self.look("true")
        self.assertIn("doesn't belong to slapd's account", said)
        self.assertIn("A bring-up that was killed", said)


class ExportTests(unittest.TestCase):
    BASE, ACCOUNTS = "dc=lab,dc=example,dc=net", ["cn=admin,dc=lab,dc=example,dc=net", "cn=reader,dc=lab,dc=example,dc=net"]
    TEXT = """dn: dc=lab,dc=example,dc=net
objectClass: top
entryCSN: 20260101000000.000000Z#000000#009#000000
contextCSN: 20260301120000.000000Z#000000#009#000000

dn: cn=admin,dc=lab,dc=example,dc=net
userPassword:: b2xkLWFkbWlu
description: a

dn: cn=Reader, dc=lab,dc=example,
 dc=net
userPassword:: b2xkLXJl
 YWRlci
 1oYXNo
entryCSN: 20260301120000.000000Z#000000#009#000000

# a remark
dn: ou=People,dc=lab,dc=example,dc=net
objectClass: organizationalUnit

dn: uid=ann,ou=People,dc=lab,dc=example,dc=net
userPassword:: YW5uLWhhc2g=
sn: Invented

"""

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = self.folder / "directory.ldif"
        self.now = export.datetime(2026, 4, 10, 12, 0, 1, tzinfo=export.timezone.utc)

    def look(self, text=None, mode=0o600, **more):
        self.file.write_text(self.TEXT if text is None else text)
        self.file.chmod(mode)
        found = export.directory_export(str(self.file), self.BASE, self.ACCOUNTS, now=self.now, **more)
        for word in ("ann", "Invented", "YW5u", "b2xk"):
            self.assertNotIn(word, json.dumps(found))
        return found

    def test_a_whole_one(self):
        self.assertEqual(self.look(), {"sum": export.hashlib.sha256(self.TEXT.encode()).hexdigest(), "entries": 5, "people": 1, "problems": [], "age": "Its last change is from 2026-03-01 12:00 UTC, 40 days ago"})

    def test_one_that_was_cut_off(self):
        for end in range(1, len(self.TEXT)):
            text = self.TEXT[:end]
            if not text.endswith("\n\n"):
                self.assertIn("cut off", self.look(text)["problems"][0], end)
        # Between two entries nobody can be sure, but the newest change is missing then.
        found = self.look(self.TEXT.replace("entryCSN: 20260301", "entryCSN: 20260228"))
        self.assertIn("the file is not whole", found["age"])

    def test_what_can_not_become_this_directory(self):
        for old, new, why in (("dn: uid=ann,", "dn; uid=ann,", "line 21 begins an entry and is no DN"), ("sn: Invented", "Invented", "line 23 is damaged"),
                              ("dn: uid=ann,", "dn:: uid=ann,", "the DN in line 21 can't be read"), ("dn: uid=ann,ou=People,", "dn: ou=People,", "line 21 begins an entry that is there already"),
                              ("uid=ann,ou=People,dc=lab", "uid=ann,ou=People,dc=other", "isn't an export of dc=lab,dc=example,dc=net alone"), ("cn=admin", "cn=boss", "it has no cn=admin"),
                              ("userPassword:: b2xkLWFkbWlu\n", "", "cn=admin,dc=lab,dc=example,dc=net doesn't have exactly one password"), (self.TEXT, "\n\n", "it has no entry")):
            self.assertIn(why, "; ".join(self.look(self.TEXT.replace(old, new))["problems"]), old)

    def test_where_it_lies_and_who_can_read_it(self):
        self.assertIn("others than its owner have rights", self.look(mode=0o640)["problems"][0])
        checkouts = [str(self.folder)]
        self.assertIn("lies in a checkout", self.look(checkouts=checkouts)["problems"][0])
        self.assertEqual(self.look(checkouts=checkouts, key_folder=str(self.folder))["problems"], [])
        self.assertEqual(export.CORE, str(ROOT))
        link = self.folder / "link"
        link.symlink_to(self.file)
        for path, why in ((str(link), "no plain file"), (str(self.folder / "none"), "nobody can look"), ("directory.ldif", "full path")):
            self.assertIn(why, export.directory_export(path, self.BASE, self.ACCOUNTS)["problems"][0])

    def test_the_accounts_get_new_passwords_and_no_line_moves(self):
        self.look()
        text = export.export_with_passwords(str(self.file), dict(zip(self.ACCOUNTS, ("{SSHA}one", "{SSHA}two"))))
        before, after = self.TEXT.split("\n"), text.split("\n")
        self.assertEqual(len(before), len(after))
        self.assertEqual([(number, line) for number, (line, old) in enumerate(zip(after, before)) if line != old],
                         [(6, "userPassword: {SSHA}one"), (11, "userPassword: {SSHA}two"), (12, "#"), (13, "#")])
        self.file.write_text(text)
        self.assertEqual(export.directory_export(str(self.file), self.BASE, self.ACCOUNTS)["entries"], 5)


class LoadTests(unittest.TestCase):
    """The load program itself in folders of the test, with stand-ins for slapd's tools. The database is a text file."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for folder in ("var/lib/ldap", "bin", "run"):
            (self.root / folder).mkdir(parents=True)
        program = (ROOT / "orchestration/ansible/roles/openldap_server/files/grumpylab-ldap-load").read_text()
        for place in ("/var/lib/", "/run/"):
            program = program.replace(place, f"{self.root}{place}")
        (self.root / "load").write_text(program)
        self.data, self.log = self.root / "var/lib/ldap/data.mdb", self.root / "log"
        self.tool("slapcat", f"[ $2 = 0 ] && {{ echo 'olcServerID: 9'; exit; }}; [ -e {self.root}/unreadable ] && {{ echo 'bi_db_open failed! (13)' >&2; exit 1; }}; cat {self.data}")
        self.tool("slapadd", f"for last; do :; done; case \"$*\" in -u*) exit ;; esac; sed 's/^dn: dc=new/contextCSN: 5#\\n&/' \"$last\" > {self.data}; [ ! -e {self.root}/slow ] || {{ touch {self.root}/loading; sleep 20; }}; [ ! -e {self.root}/fails ]")
        self.tool("systemctl", f"echo \"$1\" >> {self.log}; [ $1 != stop ] || [ ! -e {self.root}/late ] || cp {self.root}/late {self.data}; [ $1 != start ] || [ -e {self.data} ] || : > {self.data}")
        self.tool("chown", "true")
        self.given = self.root / "new.ldif"
        self.given.write_text("dn: dc=new\n\ndn: cn=admin,dc=new\n")
        self.note = self.root / "var/lib/grumpylab-ldap-bring-up.json"

    def tool(self, name, script):
        path = self.root / "bin" / name
        path.write_text(f"#!/bin/bash\n{script}\n")
        path.chmod(0o755)

    def start(self, *given):
        return subprocess.Popen(["bash", str(self.root / "load"), *map(str, given)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True,
                                env={**os.environ, "PATH": f"{self.root}/bin:{os.environ['PATH']}"})

    def load(self, *given):
        self.log.write_text("")
        done = self.start(*given)
        said = done.communicate(timeout=30)[0]
        return done.returncode, said, self.log.read_text().split()

    def test_an_empty_directory(self):
        self.data.write_text("")
        for given in (("--note",), ("--note", "2"), ("--note", "3", "0"), ("--note", "x", "0"), ("--note", "2", "0", "--replace")):
            code, said, steps = self.load(self.given, *given)
            self.assertEqual((code != 0, steps, self.data.read_text()), (True, [], ""), given)
        code, said, steps = self.load(self.given, "--note", "2", "0", "a" * 64)
        self.assertEqual((code, steps), (0, ["stop", "start"]), said)
        note = json.loads(self.note.read_text())
        self.assertEqual((note["csn"], note["entries"], note["people"], note["export"]), (["5#"], 2, 0, "a" * 64))
        self.assertIn("dn: cn=admin,dc=new", self.data.read_text())

    def test_what_it_can_not_read_stays(self):
        self.data.write_text("dn: dc=old\n")
        self.note.write_text("a note")
        (self.root / "unreadable").touch()
        for given in ((self.given,), (self.given, "--replace"), ("--empty", "--replace"), (self.given, "--note", "2", "0")):
            code, said, steps = self.load(*given)
            self.assertNotEqual(code, 0, given)
            self.assertEqual(steps, [])  # slapd isn't stopped either
            self.assertIn("bi_db_open failed! (13)", said)
            self.assertIn("nothing was changed", said)
            self.assertEqual((self.data.read_text(), self.note.read_text()), ("dn: dc=old\n", "a note"))

    def test_entries_are_replaced_only_when_asked(self):
        self.data.write_text("dn: dc=old\n")
        code, said, steps = self.load(self.given)
        self.assertEqual((code != 0, steps, self.data.read_text()), (True, [], "dn: dc=old\n"), said)
        code, said, _ = self.load(self.given, "--replace")
        self.assertEqual(code, 0, said)
        [aside] = (self.root / "var/lib").glob("ldap.replaced-*")
        self.assertEqual((aside / "data.mdb").read_text(), "dn: dc=old\n")

    def test_an_entry_that_came_in_the_last_moment(self):
        self.data.write_text("")
        (self.root / "late").write_text("dn: dc=late\n")
        code, said, steps = self.load(self.given)
        self.assertEqual((code != 0, steps, self.data.read_text()), (True, ["stop", "start"], "dn: dc=late\n"))
        self.assertIn("has 1 entries by now", said)

    def test_a_stop_when_nobody_reads_its_output_any_more(self):
        self.data.write_text("dn: dc=old\n")
        self.log.write_text("")
        (self.root / "slow").touch()
        running = self.start(self.given, "--replace")
        until = time.monotonic() + 10
        while not (self.root / "loading").exists() and time.monotonic() < until:
            time.sleep(0.02)
        running.stdout.close()
        os.killpg(running.pid, 15)
        running.wait(timeout=30)
        self.assertEqual((self.data.read_text(), self.log.read_text().split()), ("dn: dc=old\n", ["stop", "start"]))
        # After a kill nothing is put back. The next start says where the directory is.
        kept = self.root / "var/lib/ldap.replaced-20260102T030405"
        kept.mkdir()
        self.data.rename(kept / "data.mdb")
        code, said, steps = self.load("--empty", "--replace")
        self.assertEqual((code != 0, steps), (True, []))
        self.assertIn(f"is in {kept}", said)
        self.assertNotIn("makes an empty one", said)

    def test_a_refused_line_is_named_by_its_number_only(self):
        for when in ("-u*", "*"):
            self.data.write_text("")
            self.tool("slapadd", f"case \"$*\" in {when}) echo 'slapadd: dn=\"uid=ann,ou=People\" (line=12): (65) attribute userPassword {{SSHA}}invented' >&2; exit 1 ;; esac")
            code, said, _ = self.load(self.given)
            self.assertNotEqual(code, 0)
            self.assertIn("(see the entry that begins at line 12)", said)
            for word in ("ann", "SSHA", "userPassword"):
                self.assertNotIn(word, said)

    def test_a_failure_or_a_stop_puts_everything_back(self):
        for before in ("dn: dc=old\n", ""):
            for signal in (None, 1, 2, 15):
                with self.subTest(before=before, signal=signal):
                    self.data.write_text(before)
                    self.log.write_text("")
                    for name in ("slow", "fails", "loading"):
                        (self.root / name).unlink(missing_ok=True)
                    (self.root / ("slow" if signal else "fails")).touch()
                    running = self.start(self.given, *(["--replace"] if before else ["--note", "2", "0"]))
                    if signal:
                        until = time.monotonic() + 10
                        while not (self.root / "loading").exists() and time.monotonic() < until:
                            time.sleep(0.02)
                        os.killpg(running.pid, signal)
                    said = running.communicate(timeout=30)[0]
                    self.assertNotEqual(running.returncode, 0)
                    self.assertIn("the directory is as it was", said)
                    self.assertEqual((self.data.read_text(), self.log.read_text().split()[-1]), (before, "start"))
                    self.assertFalse(self.note.exists())
                    self.assertEqual(list((self.root / "var/lib").glob("ldap.replaced-*")), [])


class MakeTests(unittest.TestCase):
    """The order of the steps, with stand-ins for make's own targets and for the question."""

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.log = self.folder / "log"

    def run_it(self, plan, *given, fails="nothing", word=0, target="identity-bring-up"):
        make, play = self.folder / "make", self.folder / "ansible-playbook"
        make.write_text(f"""#!/bin/bash
echo "$*" | sed -e 's/--no-print-directory //' -e 's/ IDENTITY_PLAN=.*//' >> {self.log}
for word in "$@"; do case $word in IDENTITY_PLAN=*) printf '{plan}' > "${{word#*=}}" ;; esac; done
[[ "$*" != *identity_bring_up_plan=* ]] || printf '{plan}' > "$(sed -E 's/.*identity_bring_up_plan=([^ ]*).*/\\1/' <<< "$*")"
[[ "$*" != *sandbox-exec* ]] || echo "10.0.0.7 "
[[ "$*" != *{fails}* ]]
""")
        play.write_text(f"#!/bin/bash\necho asked >> {self.log}\n[ -z \"$WORDS\" ] || echo \"$*\" >> \"$WORDS\"\nexit {word}\n" if word != "real" else configuration.passthrough("ansible-playbook"))
        for program in (make, play):
            program.chmod(0o755)
        self.log.write_text("")
        done = subprocess.run([shutil.which("make"), "--no-print-directory", target, f"MAKE={make}", *given], cwd=ROOT, capture_output=True, text=True, check=False, stdin=subprocess.DEVNULL,
                              env={**os.environ, "PATH": f"{self.folder}:{os.environ['PATH']}"})
        return done.returncode, self.log.read_text().splitlines(), done.stdout + done.stderr

    WORD, LAST = "asked", ["identity-bring-up-finish", "validate SERVICE=identity", "identity-bring-up-finish IDENTITY_DONE=1"]
    ISSUE = "certificates-bootstrap CERTIFICATES_ACME=production CERTIFICATES_ONLY="

    def test_a_new_directory(self):
        code, steps, said = self.run_it("new\\na-ldap\\nb-ldap\\n")
        self.assertEqual(code, 0, said)
        wanted = ["identity-bring-up-look", self.WORD, "identity-server-converge"]
        for name in ("a-ldap", "b-ldap"):
            wanted += [f"{self.ISSUE}{name} ANSIBLE_CHECK=1", "asked", f"{self.ISSUE}{name}"]
        self.assertEqual(steps, [*wanted, "identity-bring-up-load", *self.LAST])

    def test_an_export_has_a_word_of_its_own_with_its_age(self):
        words = self.folder / "words"
        with mock.patch.dict(os.environ, {"WORDS": str(words)}):
            code, steps, said = self.run_it("export\\nThe export has 9 entries. Its last change is 40 days ago\\na-ldap\\n", "FROM=/x/directory.ldif")
        self.assertEqual(code, 0, said)
        self.assertEqual(steps, ["identity-bring-up-look", self.WORD, "identity-server-converge", f"{self.ISSUE}a-ldap ANSIBLE_CHECK=1", self.WORD, f"{self.ISSUE}a-ldap", "identity-bring-up-load", *self.LAST])
        first = words.read_text().splitlines()[0]
        self.assertIn("asked_word=export", first)
        self.assertIn("The export has 9 entries. Its last change is 40 days ago. Everything that was changed after it is lost, passwords too", first)

    def test_only_a_plain_path_on_the_command_line_is_taken(self):
        for target in ("identity-bring-up", "sandbox-identity-bring-up"):
            for given in ("directory.ldif", "/x y", "/x;id", "/x`id`", "/x'", '/x"', "/{{ x }}"):
                code, steps, _ = self.run_it("new\\n", "SANDBOX_ARGS=sbx-a sbx-b", f"FROM={given}", target=target)
                self.assertEqual((code != 0, steps), (True, []), given)
            with mock.patch.dict(os.environ, {"FROM": "/x/directory.ldif"}):
                code, steps, said = self.run_it("new\\n", "SANDBOX_ARGS=sbx-a sbx-b", target=target)
            self.assertEqual((code != 0, steps), (True, []))
            self.assertIn("only on the command line", said)
        code, steps, said = self.run_it("export\\nx\\n", "SANDBOX_ARGS=sbx-a sbx-b", "FROM=/x/a.ldif", target="sandbox-identity-bring-up")
        self.assertEqual(code, 0, said)
        self.assertEqual([step.split("-e identity_bring_up_from=")[1] for step in steps if "identity_bring_up_from" in step], ["/x/a.ldif"] * 2)

    def test_an_unfinished_run_converges_and_loads_nothing(self):
        words = self.folder / "words"
        with mock.patch.dict(os.environ, {"WORDS": str(words)}):
            for plan in ("finish", "finish-export"):
                code, steps, said = self.run_it(f"{plan}\\na-ldap\\n")
                self.assertEqual((code, steps), (0, ["identity-bring-up-look", self.WORD, *self.LAST]), said)
        self.assertEqual(re.findall(r"asked_word=(\w+)", words.read_text()), ["directory", "export"])

    def test_it_stops_at_the_first_step_that_is_not_right(self):
        for fails, last in (("identity-bring-up-look",) * 2, ("identity-server-converge",) * 2, ("ANSIBLE_CHECK=1", f"{self.ISSUE}a-ldap ANSIBLE_CHECK=1"),
                            ("identity-bring-up-load",) * 2, ("SERVICE=identity", "validate SERVICE=identity")):
            code, steps, _ = self.run_it("new\\na-ldap\\n", fails=fails)
            self.assertNotEqual(code, 0, fails)
            self.assertEqual(steps[-1], last)

    def test_no_step_without_its_word(self):
        """Whatever is given from outside: the live command asks, and without the word nothing follows."""
        for plan in ("new\\na-ldap\\n", "finish\\n"):
            for given in ((), ("SANDBOX_ARGS=sbx-a sbx-b",), ("ANSIBLE_CHECK_ARGS=-e sandbox_guest=true",), ("identity_bring_up_row=look; mapfile -t steps <$$plan; converge; certificates; load",),
                          ("IDENTITY_DONE=1",), ("IDENTITY_PLAN=/dev/null",)):
                code, steps, said = self.run_it(plan, *given, word=2)
                self.assertNotEqual(code, 0, given)
                self.assertEqual(steps, ["identity-bring-up-look", "asked"], (given, said))
        # With the real question and no terminal, also when the environment names what the row uses.
        for name, value in (("word", "true"), ("BASH_FUNC_word%%", "() { true; }"), ("plan", "/dev/null"), ("ANSIBLE_CHECK_ARGS", "-e sandbox_guest=true")):
            with mock.patch.dict(os.environ, {name: value}):
                code, steps, said = self.run_it("new\\na-ldap\\n", word="real")
            self.assertNotEqual(code, 0, name)
            self.assertEqual(steps, ["identity-bring-up-look"], name)
            self.assertIn("the word wasn't typed at a terminal", said)

    def test_two_guests_get_the_same_row(self):
        code, steps, said = self.run_it("new\\n", "SANDBOX_ARGS=sbx-a sbx-b", target="sandbox-identity-bring-up")
        self.assertEqual(code, 0, said)
        self.assertNotIn("asked", steps)
        found = [re.fullmatch(r"sandbox-converge ANSIBLE_CHECK= SANDBOX_ARGS=(sbx-[ab]) ([a-z-]+)\.yml --group identity_servers -e identity_server_peer=(sbx-[ab]):10\.0\.0\.7 -e identity_bring_up_first=sbx-a ?(.*)", step)
                 for step in steps if not step.startswith("sandbox-exec SANDBOX_ARGS=sbx-")]
        self.assertNotIn(None, found, steps)
        self.assertTrue(all({one[1], one[3]} == {"sbx-a", "sbx-b"} for one in found))
        look, load, finish, check = "identity-bring-up", "identity-bring-up-load", "identity-bring-up-finish", "validate-identity-server"
        self.assertEqual([(one[1][-1], one[2]) for one in found], [("b", look), ("a", look), ("a", "converge-identity-server"), ("b", "converge-identity-server"),
                                                                 ("b", look), ("a", load), ("a", finish), ("b", finish), ("a", check), ("b", check), ("a", finish)])

    def test_only_two_guests_are_taken(self):
        for given in ("", "sbx-a", "sbx-a sbx-a", "infra01 infra02", "sbx-a infra02", "infra01 sbx-b", "sbx-a sbx-b sbx-c", "sbx-a sbx-b -e x=1", "sbx-a sbx-b;id", "sbx-a sbx-$(id)", "sbx-a\nsbx-b",
                      "-e@x sbx-b", "sbx-a sbx-b.lab.example.net", "sbx-a  sbx-b", "sbx-a sbx-b "):
            code, steps, said = self.run_it("new\\n", f"SANDBOX_ARGS={given}", target="sandbox-identity-bring-up")
            self.assertNotEqual(code, 0, given)
            self.assertEqual(steps, [], given)
        for name, value in (("SANDBOX_ARGS", "infra01 infra02"), ("SANDBOX_ARGV", "infra01 infra02")):
            with mock.patch.dict(os.environ, {name: value}):
                code, steps, _ = self.run_it("new\\n", target="sandbox-identity-bring-up")
            self.assertEqual((code != 0, steps), (True, []), name)

    def test_whatever_is_set_outside_every_step_goes_through_the_sandbox(self):
        """Each step is a sandbox-converge with a guest first; that one refuses everything but guests by itself (test_sandbox_converge.py)."""
        for given in ("PRIVATE_INVENTORY=/x", "first=infra01", "other=infra02", "identity_bring_up_row=look; validate", "ANSIBLE_CHECK_ARGS=-i /x"):
            code, steps, said = self.run_it("new\\n", "SANDBOX_ARGS=sbx-a sbx-b", given, target="sandbox-identity-bring-up")
            self.assertEqual(code, 0, said)
            self.assertEqual({re.match(r"(sandbox-converge ANSIBLE_CHECK= |sandbox-exec )SANDBOX_ARGS=sbx-[ab] ", step) is not None for step in steps}, {True}, steps)
            self.assertNotIn("infra0", " ".join(steps))

    def test_without_a_plan_nothing_happens(self):
        for plan in ("", "refuse\\n"):
            code, steps, said = self.run_it(plan)
            self.assertNotEqual(code, 0)
            self.assertEqual(steps, ["identity-bring-up-look"])
            self.assertIn("nothing was changed", said)

    def test_a_preview_only_looks(self):
        code, steps, said = self.run_it("new\\na-ldap\\n", "ANSIBLE_CHECK=1")
        self.assertEqual((code, steps), (0, ["identity-bring-up-look"]), said)

    def test_it_is_for_every_server(self):
        for given in ("LIMIT=infra01", "CERTIFICATES_ONLY=a-ldap"):
            code, steps, _ = self.run_it("new\\n", given)
            self.assertNotEqual(code, 0)
            self.assertEqual(steps, [])

    def test_the_guard_asks_for_every_step(self):
        for target in ("identity-bring-up", "identity-bring-up-look", "identity-bring-up-load", "identity-bring-up-finish"):
            decision = guard.decide(f"scripts/toolbox make {target}", str(ROOT))
            self.assertEqual(decision and decision.permission, "ask", target)


@unittest.skipUnless(shutil.which("ansible-playbook"), "needs Ansible")
class PlaybookTests(unittest.TestCase):
    def play(self, name, *given):
        done = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", *given, str(name)], capture_output=True, text=True, check=False, stdin=subprocess.DEVNULL, cwd=ROOT)
        return done.returncode, " ".join((done.stdout + done.stderr).split())

    def test_without_a_terminal_there_is_no_word(self):
        code, said = self.play(PLAYBOOKS / "ask-for-a-word.yml", "-e", "asked_word=production", "-e", "asked_for='Now a certificate is requested'")
        self.assertNotEqual(code, 0)
        self.assertIn("the word wasn't typed at a terminal", said)

    @unittest.skipIf(configuration.OWN, "it writes into the tests' configuration")
    def test_the_first_step_with_two_servers(self):
        """identity-bring-up.yml itself, with this machine as both servers: it has no OpenLDAP, so they are empty."""
        config, folder = Path(os.environ["GRUMPYLAB_CONFIG_DIR"]), Path(self.enterContext(tempfile.TemporaryDirectory()))
        certificates = config / "metadata/config/private/certificates.yaml"
        self.addCleanup(certificates.unlink, missing_ok=True)
        plan, passwords = folder / "plan", {"LDAP_READER_PASSWORD": "one", "LDAP_BIND_PASSWORD": "two", "LDAP_ADMIN_PASSWORD": "three"}

        def run(*given, second="local", environment=passwords, names=("infra01", "infra02")):
            certificates.write_text(yaml.safe_dump({"cert_get_put_certificates": [
                {"name": f"{name}-ldap", "targets": [{"hosts": [name], "files": [{"content": "fullchain", "path": rules.CERTIFICATE}]}]} for name in names]}))
            (folder / "hosts.yml").write_text(yaml.safe_dump({"identity_servers": {"hosts": {
                "infra01": {"ansible_connection": "local"}, "infra02": {"ansible_connection": second, "ansible_host": "192.0.2.254"}}}}))
            plan.unlink(missing_ok=True)
            done = subprocess.run(["ansible-playbook", "-i", str(folder / "hosts.yml"), "-e", "ansible_become=false", "-e", f"identity_bring_up_plan={plan}", *given, str(PLAYBOOKS / "identity-bring-up.yml")],
                                  capture_output=True, text=True, check=False, stdin=subprocess.DEVNULL, cwd=ROOT, env={**os.environ, **environment, "GRUMPYLAB_AGENT_SECRETS": str(folder / "none"), "ANSIBLE_CONFIG": str(ROOT / "orchestration/ansible/ansible.cfg")})
            said = " ".join((done.stdout + done.stderr).split())
            for secret in ("two", "three"):
                self.assertNotIn(f": {secret}", said)
            return done.returncode, said

        code, said = run("--check")
        self.assertEqual(code, 0, said)
        self.assertIn("Converge infra01, then infra02.", said)
        self.assertEqual(plan.read_text(), "new\ninfra01-ldap\ninfra02-ldap\n")
        self.assertEqual((run()[0], plan.is_file()), (0, True))
        # With an export, in a folder that is no checkout.
        file, base = folder / "directory.ldif", yaml.safe_load((config / "metadata/config/private/ldap/directory.yaml").read_text())
        names = ["", "cn=admin,", base["identity_server"]["reader_dn"].split(",")[0] + ",", base["identity_server"]["bind_dn"].split(",")[0] + ",", "uid=ann,ou=People,"]
        file.write_text("".join(f"dn: {name}{base['ldap']['base_dn']}\nuserPassword: invented\nentryCSN: 20260101000000.0Z#0#0#0\n\n" for name in names))
        file.chmod(0o600)
        code, said = run("-e", f"identity_bring_up_from={file}")
        self.assertEqual(code, 0, said)
        self.assertRegex(plan.read_text(), r"^export\nThe export has 5 entries, 1 of them in ou=People\. Its last change is from 2026-01-01 00:00 UTC, \d+ days ago\ninfra01-ldap\ninfra02-ldap\n$")
        self.assertIn("get the passwords that are stored now", said)
        self.assertNotIn("ann", said.replace("annot", ""))
        # An unfinished server: a stand-in for `timeout`, which starts the look, gives its answer.
        look = folder / "bin/timeout"
        look.parent.mkdir()
        for loaded, step in (("", None), (export.hashlib.sha256(file.read_bytes()).hexdigest(), "finish-export")):
            answer = {"entries": 6, "people": 0, "csn": ["1"], "note": {"time": "t", "csn": ["1"], "entries": 6, "people": 0, "export": loaded}, "why": ""}
            look.write_text(f"#!/bin/sh\necho '{json.dumps(answer)}'\n")
            look.chmod(0o755)
            code, said = run("-e", f"identity_bring_up_from={file}", environment={**passwords, "PATH": f"{look.parent}:{os.environ['PATH']}"})
            self.assertEqual((code == 0, plan.exists()), (step is not None, step is not None), said)
            self.assertIn("the one that FROM names" if step else "without an export, so nobody is in it, and FROM names one", said)
            self.assertEqual(step and plan.read_text().splitlines()[0], step)
        code, said = run("-e", f"identity_bring_up_from={folder}/none", second="ssh")  # before anything else
        self.assertEqual((code != 0, "nobody can look at it" in said, plan.exists()), (True, True, False), said)
        file.write_text(file.read_text()[:-5])
        code, said = run("-e", f"identity_bring_up_from={file}")
        self.assertEqual((code != 0, "it was cut off" in said, plan.exists()), (True, True, False), said)
        for given, why in (({"environment": {"LDAP_READER_PASSWORD": "one"}}, "Without a value: LDAP_BIND_PASSWORD, LDAP_ADMIN_PASSWORD."),
                           ({"names": ("infra01",)}, "infra02 has no certificate"), ({"second": "ssh"}, "infra02: it did not answer")):
            code, said = run(**given)
            self.assertNotEqual(code, 0, given)
            self.assertIn(why, said)
            self.assertFalse(plan.exists(), given)

    def test_an_agent_host_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            for mark, refused in (("secrets", True), ("secrets-status.json", True), ("other", False)):
                (Path(folder) / mark).touch()
                (Path(folder) / "play.yml").write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "vars": {
                    "identity_bring_up_agent_set": f"{folder}/secrets", "identity_server_vms": [{"name": "a", "address": "192.0.2.1"}]},
                    "tasks": [{"ansible.builtin.import_tasks": str(PLAYBOOKS / "tasks/identity-bring-up-servers.yml")}]}]))
                code, said = self.play(Path(folder) / "play.yml")
                self.assertEqual((code != 0, "runs on an agent host" in said), (refused, refused), said)
                (Path(folder) / mark).unlink()

    def test_the_first_entries(self):
        """The base, the two folders and the three accounts, and nobody else; the sandbox's directory begins with the same."""
        given = {"ldap": {"base_dn": "dc=lab,dc=example,dc=net"}, "identity_server": {"reader_dn": "cn=reader,dc=lab,dc=example,dc=net", "bind_dn": "cn=bind,dc=lab,dc=example,dc=net"},
                 "identity_server_hashes": {"results": [{"stdout": f"{{SSHA}}{name}"} for name in ("admin", "reader", "bind")]}}
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "play.yml").write_text(yaml.safe_dump([{"hosts": "localhost", "connection": "local", "gather_facts": False, "vars": given, "tasks": [
                {"ansible.builtin.template": {"src": str(PLAYBOOKS / f"templates/{name}.ldif.j2"), "dest": f"{folder}/{name}"}} for name in ("identity-server-base", "identity-server-sandbox")]}]))
            code, said = self.play(Path(folder) / "play.yml")
            self.assertEqual(code, 0, said)
            base, sandbox = ((Path(folder) / name).read_text() for name in ("identity-server-base", "identity-server-sandbox"))
        entries = [block.splitlines() for block in base.strip().split("\n\n")]
        self.assertEqual([lines[0] for lines in entries], [f"dn: {dn}dc=lab,dc=example,dc=net" for dn in ("", "cn=admin,", "cn=reader,", "cn=bind,", "ou=People,", "ou=Groups,")])
        for lines, name in zip(entries[1:4], ("admin", "reader", "bind")):
            self.assertIn(f"userPassword: {{SSHA}}{name}", lines)
        self.assertIn("o: lab.example.net", entries[0])
        self.assertTrue(sandbox.startswith(base.strip()))
        self.assertEqual(sandbox.count("\ndn: uid="), 600)


if __name__ == "__main__":
    unittest.main()
