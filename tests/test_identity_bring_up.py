"""make identity-bring-up: a new directory on LDAP servers that have none (grumpyLab-core, docs/runbooks/converge-identity-server.md)."""

import contextlib
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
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
        for title in ("One server lost", "A bring-up that was killed"):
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
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in ("DATABASE", "NOTE"):
            self.enterContext(mock.patch.object(state, name, str(self.folder / name)))

    def look(self, script=None):
        program = self.folder / "slapcat"
        if script:
            program.write_text(f"#!/bin/sh\n{script}\n")
            program.chmod(0o755)
        with mock.patch.object(state.shutil, "which", lambda *_, **__: str(program) if script else None):
            return state.state()

    def test_a_server_without_openldap_is_empty(self):
        self.assertEqual(self.look(), {"entries": 0, "csn": [], "note": None, "why": ""})
        (self.folder / "DATABASE").touch()
        self.assertIn("OpenLDAP isn't installed", self.look()["why"])

    def test_it_counts_and_shows_no_name(self):
        (self.folder / "DATABASE").touch()
        (self.folder / "NOTE").write_text('{"time": "t", "csn": ["2#", "1#"]}')
        found = self.look("printf 'dn: dc=x\\ncontextCSN: 2#\\ncontextCSN: 1#\\nuserPassword:: invented\\n\\ndn: uid=ann\\n'")
        self.assertEqual(found, {"entries": 2, "csn": ["1#", "2#"], "note": {"time": "t", "csn": ["1#", "2#"]}, "why": ""})

    def test_a_directory_that_cannot_be_read_is_not_empty(self):
        self.assertEqual(self.look("exit 1")["why"], "")  # configured, and no database yet
        (self.folder / "DATABASE").touch()
        self.assertIn("can't read the directory", self.look("exit 1")["why"])
        with mock.patch.object(state, "SECONDS", 0.2):
            self.assertIn("no answer", self.look("exec sleep 5")["why"])


class MakeTests(unittest.TestCase):
    """The order of the steps, with stand-ins for make's own targets and for the question."""

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.log = self.folder / "log"

    def run_it(self, plan, *given, fails="nothing", word=0):
        make, play = self.folder / "make", self.folder / "ansible-playbook"
        make.write_text(f"""#!/bin/bash
echo "$*" | sed -e 's/--no-print-directory //' -e 's/ IDENTITY_PLAN=.*//' >> {self.log}
for word in "$@"; do case $word in IDENTITY_PLAN=*) printf '{plan}' > "${{word#*=}}" ;; esac; done
[[ "$*" != *{fails}* ]]
""")
        play.write_text(f"#!/bin/bash\necho asked >> {self.log}\nexit {word}\n")
        for program in (make, play):
            program.chmod(0o755)
        self.log.write_text("")
        done = subprocess.run([shutil.which("make"), "--no-print-directory", "identity-bring-up", f"MAKE={make}", *given], cwd=ROOT, capture_output=True, text=True, check=False,
                              env={**os.environ, "PATH": f"{self.folder}:{os.environ['PATH']}"})
        return done.returncode, self.log.read_text().splitlines(), done.stdout + done.stderr

    LAST = ["identity-bring-up-finish", "ansible-validate-identity", "identity-bring-up-finish IDENTITY_DONE=1"]
    ISSUE = "certificates-bootstrap CERTIFICATES_ACME=production CERTIFICATES_ONLY="

    def test_a_new_directory(self):
        code, steps, said = self.run_it("new\\na-ldap\\nb-ldap\\n")
        self.assertEqual(code, 0, said)
        wanted = ["identity-bring-up-look", "identity-server-converge"]
        for name in ("a-ldap", "b-ldap"):
            wanted += [f"{self.ISSUE}{name} ANSIBLE_CHECK=1", "asked", f"{self.ISSUE}{name}"]
        self.assertEqual(steps, [*wanted, "identity-bring-up-load", *self.LAST])

    def test_an_unfinished_run_converges_and_loads_nothing(self):
        code, steps, said = self.run_it("finish\\na-ldap\\n")
        self.assertEqual((code, steps), (0, ["identity-bring-up-look", *self.LAST]), said)

    def test_it_stops_at_the_first_step_that_is_not_right(self):
        for fails, last in (("identity-bring-up-look",) * 2, ("identity-server-converge",) * 2, ("ANSIBLE_CHECK=1", f"{self.ISSUE}a-ldap ANSIBLE_CHECK=1"),
                            ("identity-bring-up-load",) * 2, ("ansible-validate-identity",) * 2):
            code, steps, _ = self.run_it("new\\na-ldap\\n", fails=fails)
            self.assertNotEqual(code, 0, fails)
            self.assertEqual(steps[-1], last)
        code, steps, _ = self.run_it("new\\na-ldap\\n", word=2)
        self.assertNotEqual(code, 0)
        self.assertEqual(steps[-1], "asked")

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
        for given in ("LDAP_LIMIT=infra01", "CERTIFICATES_ONLY=a-ldap"):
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
        for given, why in (({}, "the word wasn't typed at a terminal"), ({"environment": {"LDAP_READER_PASSWORD": "one"}}, "Without a value: LDAP_BIND_PASSWORD, LDAP_ADMIN_PASSWORD."),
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
