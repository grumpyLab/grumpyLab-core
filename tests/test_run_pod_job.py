# check-fast: slow (631 s)
"""make pod-run-job: one job of the pod layout, started once (playbooks/run-pod-job.yml), against an invented systemd."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ANSIBLE = ROOT / "orchestration/ansible"
sys.path.insert(0, str(ANSIBLE / "playbooks/filter_plugins"))
import journal  # noqa: E402

PODMAN_LINE = "2026-12-28 19:30:43 -0600 CST m=+0.07 container create " + "a1" * 32 + " (image=x, name=job)"
# What `systemctl` and `journalctl` say. `start` notes that it was asked, and gives the state that belongs to the outcome.
SYSTEMCTL = """#!/usr/bin/env python3
import json, pathlib, sys
here = pathlib.Path({folder!r})
state = json.loads((here / "state.json").read_text())
if sys.argv[1] == "start":
    with open(here / "started", "a") as file:
        file.write(" ".join(sys.argv[2:]) + "\\n")
    state["job.service"].update(state["after"])
    (here / "state.json").write_text(json.dumps(state))
    print(state["error"], end="", file=sys.stderr)
    sys.exit(state["code"])
if sys.argv[1] == "stop":
    (here / "keeper").unlink()
    sys.exit()
if (here / "started").exists() and state["job.timer"]["ActiveState"] != "active" and not (here / "keeper").exists() and state["after"]["ActiveState"] == "inactive":
    state["job.service"].update(Result="success", InvocationID="")  # nothing refers to it: forgotten
unit = state.get(sys.argv[2], {{"LoadState": "not-found", "ActiveState": "inactive"}})
for name in [word.split("=")[1] for word in sys.argv[3:]]:
    print(name + "=" + unit.get(name, ""))
"""
JOURNALCTL = """#!/usr/bin/env python3
import json, sys
# As on a guest: what the container writes is there from Podman's own log, with a line break, and from the unit.
for entry in ({{"MESSAGE": "asked for " + " ".join(sys.argv[5:])}}, {{"MESSAGE": {podman!r}}}, {{"MESSAGE": "web: not due\\n", "CONTAINER_NAME": "job"}},
              {{"MESSAGE": "web: not due"}}, {{"MESSAGE": "only in Podman's log\\n", "CONTAINER_NAME": "job"}}, {{"MESSAGE": None}}, {{"MESSAGE": "x" * 5000 + "end" if "--all" in sys.argv else None}}):
    print(json.dumps(entry))
"""
SYSTEMD_RUN = "#!/bin/sh\ncase \"$*\" in *--property=After=job.service*) touch {folder}/keeper ;; esac\n"
SUDO = '#!/bin/sh\nwhile [ "$1" != /bin/sh ]; do shift; done\nexec "$@"\n'


@unittest.skipUnless(shutil.which("ansible-playbook"), "needs Ansible")
class RunTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name, text in (("systemctl", SYSTEMCTL.format(folder=str(self.folder))), ("journalctl", JOURNALCTL.format(podman=PODMAN_LINE)), ("sudo", SUDO),
                           ("systemd-run", SYSTEMD_RUN.format(folder=self.folder))):
            (self.folder / name).write_text(text)
            (self.folder / name).chmod(0o755)
        services = self.folder / "config/metadata/config/private/podman/services.yaml"
        services.parent.mkdir(parents=True)
        (self.folder / "config/grumpylab-config.yaml").write_text("example: false\n")
        services.write_text(yaml.safe_dump({"podman_pod_services": [{"name": "job", "host": "app01", "started_by": "timer"}, {"name": "page", "host": "app01"},
                                                                    {"name": "named", "unit": "job", "host": "app01", "started_by": "timer"}]}))
        host = {"ansible_connection": "local", "ansible_become_exe": str(self.folder / "sudo")}
        (self.folder / "inventory.yml").write_text(yaml.safe_dump({"all": {"children": {"podman_hosts": {"hosts": {"app01": host, "app02": host}}}}}))
        self.place(1, "pod-layout-move: job never had files in another place", error=True)
        self.state()

    def place(self, code, text="", error=False):
        """What `pod-layout-move may-start` answers."""
        (self.folder / "move").write_text(f'#!/bin/sh\necho "$@" > {self.folder}/asked\necho "{text}" >&{2 if error else 1}\nexit {code}\n')
        (self.folder / "move").chmod(0o755)

    def state(self, result="success", active="inactive", timer="active", code=0, last="01d", new="f00d", error="", **service):
        (self.folder / "state.json").write_text(json.dumps({
            "job.service": {"LoadState": "loaded", "ActiveState": "inactive", "Result": "success", "InvocationID": last, **service},
            "job.timer": {"LoadState": "loaded", "ActiveState": timer},
            "after": {"Result": result, "ActiveState": active, "InvocationID": new}, "code": code, "error": error}))

    def run_it(self, *options, service="job", playbook="run-pod-job.yml", **extra):
        """(exit code, what it said); every host is this machine, and nothing is a real unit."""
        run = subprocess.run(["ansible-playbook", "-i", str(self.folder / "inventory.yml"), "-e", json.dumps({"pod_service": service, "pod_job_move_program": str(self.folder / "move"), "pod_job_look_every": 1, **extra}), *options,
                              str(ANSIBLE / "playbooks" / playbook)], cwd=ANSIBLE, capture_output=True, text=True, check=False,
                             env={**os.environ, "PATH": f"{self.folder}:{os.environ['PATH']}", "ANSIBLE_CONFIG": str(ANSIBLE / "ansible.cfg"),
                                  "GRUMPYLAB_CONFIG_DIR": str(self.folder / "config"), "ANSIBLE_NOCOLOR": "1", "ANSIBLE_STDOUT_CALLBACK": "default"})
        return run.returncode, " ".join((run.stdout + run.stderr).split())

    def started(self):
        path = self.folder / "started"
        return path.read_text().splitlines() if path.exists() else []

    def test_it_runs_once_on_its_host_and_shows_this_runs_log(self):
        code, said = self.run_it()
        self.assertEqual(code, 0, said)
        self.assertEqual(self.started(), ["--wait job.service"])
        self.assertIn("asked for _SYSTEMD_INVOCATION_ID=f00d + INVOCATION_ID=f00d", said)
        self.assertEqual((said.count("web: not due"), said.count("only in Podman's log")), (1, 1))
        self.assertNotIn("container create", said)
        self.assertIn("xxxend", said)  # a long line is whole
        self.assertNotIn("None", said)
        self.assertIn("job.service on app01 ended well", said)
        self.assertNotRegex(said, r"app02 : ok=\d+ changed=[1-9]")

    def test_a_run_that_reaches_nobody_is_no_success(self):
        """Every host that isn't the entry's passes, so without a question the run would end well and have done nothing."""
        inventory = self.folder / "inventory.yml"
        good = yaml.safe_load(inventory.read_text())
        host = good["all"]["children"]["podman_hosts"]["hosts"]["app01"]
        for playbook, extra in (("run-pod-job.yml", {}), ("move-pod-files.yml", {"pod_move": "in"})):
            for hosts, more, why in (({"app02": host, "app03": host}, (), "not in podman_hosts of the inventory"), ({}, (), "not in podman_hosts of the inventory"),
                                     ({"app01": host, "app02": host}, ("--limit", "localhost,app02"), "left out of this run by its limit")):
                for check in ((), ("--check",)):
                    with self.subTest(playbook=playbook, hosts=sorted(hosts), more=more, check=check):
                        inventory.write_text(yaml.safe_dump({"all": {"children": {"podman_hosts": {"hosts": hosts}}}}))
                        code, said = self.run_it(*more, *check, playbook=playbook, **extra)
                        self.assertNotEqual(code, 0, said)
                        self.assertIn("Nothing was done: job is on app01 (podman/services.yaml), and that host is", said)
                        self.assertIn(why, said)
        self.assertEqual(self.started(), [])

    def test_a_unit_with_another_name(self):
        self.assertEqual(self.run_it(service="named")[0], 0)
        self.assertEqual(self.started(), ["--wait job.service"])

    def test_a_preview_starts_nothing(self):
        code, said = self.run_it("--check")
        self.assertEqual(code, 0, said)
        self.assertIn("Would start job.service on app01 once. Nothing was started.", said)
        self.assertEqual(self.started(), [])

    def test_what_is_not_started(self):
        for service in ("page", "nobody"):
            with self.subTest(service=service):
                code, said = self.run_it(service=service)
                self.assertNotEqual(code, 0)
                self.assertIn("that a timer starts", said)
        for state, why in (({"ActiveState": "active"}, "it runs already"), ({"ActiveState": "activating"}, "it runs already"),
                           ({"LoadState": "masked"}, "it is masked"), ({"LoadState": "not-found"}, "there is no such unit; its converge comes first"),
                           ({"timer": "inactive"}, "Somebody may have stopped it on purpose")):
            for options in ((), ("--check",)):
                with self.subTest(state=state, options=options):
                    self.state(**state)
                    code, said = self.run_it(*options)
                    self.assertNotEqual(code, 0)
                    self.assertIn(f"job.service on app01 was not started: {why}", said.replace("its timer is off. ", ""))
        self.assertEqual(self.started(), [])

    def test_with_its_timer_off_only_when_a_person_says_so(self):
        self.state(timer="inactive")
        code, said = self.run_it(pod_job_timer_is_off=True)
        self.assertEqual(code, 0, said)
        self.assertEqual(self.started(), ["--wait job.service"])
        self.assertIn("web: not due", said)
        self.assertFalse((self.folder / "keeper").exists())
        # systemd forgets a run that nothing refers to, and a refused one would look like a success.
        (self.folder / "started").unlink()
        self.state(timer="inactive", result="exec-condition")
        self.assertIn("was refused by the pod layout", self.run_it(pod_job_timer_is_off=True)[1])
        # It never starts one that runs or is masked, whatever a person says.
        for state in ({"ActiveState": "active"}, {"LoadState": "masked"}):
            self.state(timer="inactive", **state)
            self.assertNotEqual(self.run_it(pod_job_timer_is_off=True)[0], 0)
        self.assertEqual(len(self.started()), 1)

    def test_never_in_the_wrong_place_whatever_a_person_says(self):
        moved = "its files have moved, and its unit still names the old place. Its converge comes first: make demo-converge"
        for code, text, error, why in ((3, moved, False, moved), (3, "its files are being moved at this moment", False, "its files are being moved at this moment"),
                                       (1, "a broken record", True, "nobody can say whether its files have moved (a broken record)"), (2, "invalid choice: may-start", True, "make podman-converge")):
            self.place(code, text, error)
            for timer in ("active", "inactive"):
                for options in ((), ("--check",)):
                    with self.subTest(text=text, timer=timer, options=options):
                        self.state(timer=timer)
                        code, said = self.run_it(*options, pod_job_timer_is_off=True)
                        self.assertNotEqual(code, 0)
                        self.assertIn("job.service on app01 was not started: ", said)
                        self.assertIn(why, said)
        self.assertIn("nobody can say", self.run_it(pod_job_move_program="/nowhere/pod-layout-move")[1])
        self.assertEqual(self.started(), [])
        self.place(0)
        self.state()
        self.assertEqual(self.run_it(service="named")[0], 0)  # asked by the service's name, started by its unit's
        self.assertEqual(((self.folder / "asked").read_text(), self.started()), ("may-start named\n", ["--wait job.service"]))

    def test_the_program_says_so_of_a_service_that_never_moved(self):
        self.assertIn("never had files in another place", (ANSIBLE / "roles/pod_layout/files/pod-layout-move").read_text())

    def test_a_run_that_did_not_end_well(self):
        for state, why in (({"result": "exit-code", "active": "failed", "code": 1}, "ended with an error; its log is above"),
                           ({"result": "exec-condition"}, "was refused by the pod layout"), ({"active": "activating", "code": 1}, "has not ended within")):
            with self.subTest(state=state):
                self.state(**state)
                code, said = self.run_it()
                self.assertNotEqual(code, 0)
                self.assertIn(why, said)
                self.assertIn("web: not due", said)  # the log is shown all the same


    def test_a_start_that_systemd_did_not_make(self):
        """Then its outcome and its log are those of the run before."""
        mount = "A dependency job for job.service failed. See 'journalctl -xe' for details."
        masked = "Failed to start job.service: Unit job.service is masked."
        for state, why in (({}, "it gives no error, so a condition of the unit was not met"), ({"code": 1, "error": mount}, mount), ({"code": 1, "error": masked}, masked)):
            for last in ("01d", ""):  # with a run before, and without
                with self.subTest(state=state, last=last):
                    self.state(last=last, new=last, **state)
                    code, said = self.run_it()
                    self.assertNotEqual(code, 0)
                    self.assertIn(f"job.service on app01 was not started by systemd: {why}", said)
                    self.assertNotIn("web: not due", said)
                    self.assertNotIn("ended well", said)
                    self.assertFalse((self.folder / "keeper").exists())


class JournalTests(unittest.TestCase):
    def test_each_form_of_a_line(self):
        lines = [json.dumps(entry) for entry in (
            {"MESSAGE": "one"}, {"MESSAGE": "one\n", "CONTAINER_NAME": "job"}, {"MESSAGE": "two\n", "CONTAINER_NAME": "job"}, {"MESSAGE": None}, {},
            {"MESSAGE": list(b"\x1b[32mgreen\x1b[0m")}, {"MESSAGE": list(b"\xff bad")}, {"MESSAGE": ["first", "second"]}, {"MESSAGE": PODMAN_LINE})]
        self.assertEqual(journal.journal_lines(lines), ["one", "two", "(a line that journalctl didn't give)", "", "\x1b[32mgreen\x1b[0m", "\ufffd bad", "first\nsecond"])


class TargetTests(unittest.TestCase):
    def test_the_target_checks_the_name_and_changes_a_live_host(self):
        makefile = (ROOT / "Makefile").read_text()
        recipe = re.search(r"^pod-run-job: ansible-keys-prepare\n((?:\t.*\n)+)", makefile, re.M)[1]
        self.assertTrue(recipe.startswith("\t$(pod_service_given)\n\t$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/run-pod-job.yml "))
        checked = re.search(r"^override CORE_CHECKED_TARGETS := ((?:.*\\\n)*.*)", makefile, re.M)[1]
        self.assertIn(" pod-run-job ", checked)


if __name__ == "__main__":
    unittest.main()
