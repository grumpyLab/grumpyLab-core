# check-fast: slow (123 s)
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
# What `systemctl` and `journalctl` say, for each unit from a file of its own. `start` notes that it was asked, and gives the state that belongs to the outcome.
SYSTEMCTL = """#!/usr/bin/env python3
import json, pathlib, sys
here = pathlib.Path({folder!r})
unit, _, kind = sys.argv[2 if sys.argv[1] == "show" else -1].rpartition(".")
if sys.argv[1] == "stop":
    (here / unit.replace("pod-run-job", "keeper")).unlink()
    sys.exit()
state = json.loads((here / (unit + ".json")).read_text())
if sys.argv[1] == "start":
    with open(here / "started", "a") as file:
        file.write(" ".join(sys.argv[2:]) + "\\n")
    state["service"].update(state["after"])
    (here / (unit + ".json")).write_text(json.dumps(state))
    print(state["error"], end="", file=sys.stderr)
    sys.exit(state["code"])
ran = (here / "started").exists() and "--wait " + unit + ".service" in (here / "started").read_text().splitlines()
if ran and state["timer"]["ActiveState"] != "active" and not (here / ("keeper-" + unit)).exists() and state["after"]["ActiveState"] == "inactive":
    state["service"].update(Result="success", InvocationID="")  # nothing refers to it: forgotten
for name in [word.split("=")[1] for word in sys.argv[3:]]:
    print(name + "=" + state[kind].get(name, ""))
"""
JOURNALCTL = """#!/usr/bin/env python3
import json, sys
# As on a guest: what the container writes is there from Podman's own log, with a line break, and from the unit.
for entry in ({{"MESSAGE": "asked for " + " ".join(sys.argv[5:])}}, {{"MESSAGE": {podman!r}}}, {{"MESSAGE": "web: not due\\n", "CONTAINER_NAME": "job"}},
              {{"MESSAGE": "web: not due"}}, {{"MESSAGE": "only in Podman's log\\n", "CONTAINER_NAME": "job"}}, {{"MESSAGE": None}}, {{"MESSAGE": "x" * 5000 + "end" if "--all" in sys.argv else None}}):
    print(json.dumps(entry))
"""
SYSTEMD_RUN = """#!/bin/sh
for word; do case "$word" in --property=After=*.service) unit="${{word#--property=After=}}"; touch "{folder}/keeper-${{unit%.service}}" ;; esac; done
"""
SUDO = '#!/bin/sh\nwhile [ "$1" != /bin/sh ]; do shift; done\nexec "$@"\n'


@unittest.skipUnless(shutil.which("ansible-playbook"), "needs Ansible")
class RunTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name, text in (("systemctl", SYSTEMCTL.format(folder=str(self.folder))), ("journalctl", JOURNALCTL.format(podman=PODMAN_LINE)), ("sudo", SUDO),
                           ("systemd-run", SYSTEMD_RUN.format(folder=self.folder))):
            (self.folder / name).write_text(text)
            (self.folder / name).chmod(0o755)
        (self.folder / "config/metadata/config/private/podman").mkdir(parents=True)
        (self.folder / "config/grumpylab-config.yaml").write_text("example: false\n")
        host = {"ansible_connection": "local", "ansible_become_exe": str(self.folder / "sudo")}
        self.lab([{"name": "job", "host": "app01", "started_by": "timer"}, {"name": "page", "host": "app01"},
                  {"name": "named", "unit": "job", "host": "app01", "started_by": "timer"}], {"app01": host, "app02": host})
        self.place(1, "pod-layout-move: job never had files in another place", error=True)
        self.state()

    def lab(self, services, pod_hosts, **more):
        (self.folder / "config/metadata/config/private/podman/services.yaml").write_text(yaml.safe_dump({"podman_pod_services": services}))
        (self.folder / "inventory.yml").write_text(yaml.safe_dump({"all": {"children": {"podman_hosts": {"hosts": pod_hosts}}, **more}}))

    def place(self, code, text="", error=False, name="move"):
        """What `pod-layout-move may-start` answers."""
        (self.folder / name).write_text(f'#!/bin/sh\necho "$@" > {self.folder}/asked\necho "{text}" >&{2 if error else 1}\nexit {code}\n')
        (self.folder / name).chmod(0o755)

    def state(self, result="success", active="inactive", timer="active", code=0, last="01d", new="f00d", error="", unit="job", **service):
        (self.folder / f"{unit}.json").write_text(json.dumps({
            "service": {"LoadState": "loaded", "ActiveState": "inactive", "Result": "success", "InvocationID": last, **service},
            "timer": {"LoadState": "loaded", "ActiveState": timer},
            "after": {"Result": result, "ActiveState": active, "InvocationID": new}, "code": code, "error": error}))

    def run_it(self, *options, service="job", playbook="run-pod-job.yml", **extra):
        """(exit code, what it said); every host is this machine, and nothing is a real unit."""
        return self.play(options, playbook, **{"pod_service": service, "pod_job_move_program": str(self.folder / "move"), **extra})

    def run_each(self, states, *options, places=(), **extra):
        """One run for cases that differ only in their data: job0 on host0, job1 on host1 and so on, each with its state and, if given, its own answer
        of `pod-layout-move`. A host that fails stops alone. Returns the numbers of those that failed, and what the run said."""
        hosts = {}
        for number, state in enumerate(states):
            self.state(unit=f"job{number}", **state)
            if places:
                self.place(*places[number], name=f"move{number}")
            hosts[f"host{number}"] = {"ansible_connection": "local", "ansible_become_exe": str(self.folder / "sudo"), "pod_service": f"job{number}",
                                      "pod_job_move_program": str(self.folder / (f"move{number}" if places else "move"))}
        # The first play runs on localhost and asks for one service there.
        self.lab([{"name": f"job{number}", "host": f"host{number}", "started_by": "timer"} for number in range(len(states))], hosts,
                 hosts={"localhost": {"ansible_connection": "local", "pod_service": "job0"}})
        code, said = self.play(options, "run-pod-job.yml", **extra)
        ended = {int(number): failed != "0" for number, failed in re.findall(r"host(\d+) +: ok=\d+ +changed=\d+ +unreachable=0 +failed=(\d+)", said)}
        self.assertEqual(sorted(ended), list(range(len(states))), said)
        self.assertEqual(code != 0, any(ended.values()), said)
        return [number for number in sorted(ended) if ended[number]], said

    def assertShowsTheLog(self, said, number):
        self.assertRegex(said, rf"ok: \[host{number}\] => msg: ((?!ok: \[|TASK \[).)*web: not due")

    def keepers(self):
        return [path.name for path in self.folder.glob("keeper-*")]

    def play(self, options, playbook, **extra):
        run = subprocess.run(["ansible-playbook", "-i", str(self.folder / "inventory.yml"), "-e", json.dumps({"pod_job_look_every": 1, **extra}), *options,
                              str(ANSIBLE / "playbooks" / playbook)], cwd=ANSIBLE, capture_output=True, text=True, check=False,
                             env={**os.environ, "PATH": f"{self.folder}:{os.environ['PATH']}", "ANSIBLE_CONFIG": str(ANSIBLE / "ansible.cfg"),
                                  "GRUMPYLAB_CONFIG_DIR": str(self.folder / "config"), "ANSIBLE_VARS_ENABLED": "grumpylab_settings", "ANSIBLE_NOCOLOR": "1", "ANSIBLE_STDOUT_CALLBACK": "default"})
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
        cases = (({"ActiveState": "active"}, "it runs already"), ({"ActiveState": "activating"}, "it runs already"),
                 ({"LoadState": "masked"}, "it is masked"), ({"LoadState": "not-found"}, "there is no such unit; its converge comes first"),
                 ({"timer": "inactive"}, "its timer is off. Somebody may have stopped it on purpose"))
        for options in ((), ("--check",)):
            failed, said = self.run_each([state for state, _ in cases], *options)
            self.assertEqual(failed, [0, 1, 2, 3, 4], said)
            for number, (state, why) in enumerate(cases):
                with self.subTest(state=state, options=options):
                    self.assertIn(f"job{number}.service on host{number} was not started: {why}", said)
        self.assertEqual(self.started(), [])

    def test_with_its_timer_off_only_when_a_person_says_so(self):
        # The second: systemd forgets a run that nothing refers to, and a refused one would look like a success.
        # The last two: it never starts one that runs or is masked, whatever a person says.
        states = ({}, {"result": "exec-condition"}, {"ActiveState": "active"}, {"LoadState": "masked"})
        failed, said = self.run_each([{"timer": "inactive", **state} for state in states], pod_job_timer_is_off=True)
        self.assertEqual(failed, [1, 2, 3], said)
        self.assertEqual(sorted(self.started()), ["--wait job0.service", "--wait job1.service"])
        self.assertShowsTheLog(said, 0)
        self.assertIn("job1.service on host1 was refused by the pod layout", said)
        self.assertEqual(self.keepers(), [])

    def test_never_in_the_wrong_place_whatever_a_person_says(self):
        moved = "its files have moved, and its unit still names the old place. Its converge comes first: make demo-converge"
        answers = (((3, moved), moved), ((3, "its files are being moved at this moment"), "its files are being moved at this moment"),
                   ((1, "a broken record", True), "nobody can say whether its files have moved (a broken record)"),
                   ((2, "invalid choice: may-start", True), "nobody can say whether its files have moved (invalid choice: may-start). "
                    "The converge of this host brings the program that knows: make podman-converge"))
        cases = [(timer, place, why) for timer in ("active", "inactive") for place, why in answers]
        self.assertIn("nobody can say", self.run_it(pod_job_move_program="/nowhere/pod-layout-move", pod_job_timer_is_off=True)[1])
        self.place(0)
        one = {path: path.read_text() for path in (self.folder / "inventory.yml", self.folder / "config/metadata/config/private/podman/services.yaml")}
        for options in ((), ("--check",)):
            failed, said = self.run_each([{"timer": timer} for timer, _, _ in cases], *options, places=[place for _, place, _ in cases], pod_job_timer_is_off=True)
            self.assertEqual(failed, list(range(len(cases))), said)
            for number, (timer, place, why) in enumerate(cases):
                with self.subTest(place=place, timer=timer, options=options):
                    self.assertIn(f"job{number}.service on host{number} was not started: {why}", said)
        for path, text in one.items():
            path.write_text(text)
        self.assertEqual(self.started(), [])
        self.assertEqual(self.run_it(service="named")[0], 0)  # asked by the service's name, started by its unit's
        self.assertEqual(((self.folder / "asked").read_text(), self.started()), ("may-start named\n", ["--wait job.service"]))

    def test_the_program_says_so_of_a_service_that_never_moved(self):
        self.assertIn("never had files in another place", (ANSIBLE / "roles/pod_layout/files/pod-layout-move").read_text())

    def test_a_run_that_did_not_end_well(self):
        cases = (({"result": "exit-code", "active": "failed", "code": 1}, "ended with an error; its log is above"),
                 ({"result": "exec-condition"}, "was refused by the pod layout"), ({"active": "activating", "code": 1}, "has not ended within"))
        failed, said = self.run_each([state for state, _ in cases])
        self.assertEqual(failed, [0, 1, 2], said)
        for number, (state, why) in enumerate(cases):
            with self.subTest(state=state):
                self.assertIn(f"job{number}.service on host{number} {why}", said)
                self.assertShowsTheLog(said, number)  # all the same

    def test_a_start_that_systemd_did_not_make(self):
        """Then its outcome and its log are those of the run before."""
        mount = "A dependency job for job.service failed. See 'journalctl -xe' for details."
        masked = "Failed to start job.service: Unit job.service is masked."
        cases = [({"last": last, "new": last, **state}, why) for last in ("01d", "")  # with a run before, and without
                 for state, why in (({}, "it gives no error, so a condition of the unit was not met"), ({"code": 1, "error": mount}, mount), ({"code": 1, "error": masked}, masked))]
        failed, said = self.run_each([state for state, _ in cases])
        self.assertEqual(failed, [0, 1, 2, 3, 4, 5], said)
        for number, (state, why) in enumerate(cases):
            with self.subTest(state=state):
                self.assertIn(f"job{number}.service on host{number} was not started by systemd: {why}", said)
        self.assertNotIn("web: not due", said)
        self.assertNotIn("ended well", said)
        self.assertEqual(self.keepers(), [])


class JournalTests(unittest.TestCase):
    def test_each_form_of_a_line(self):
        lines = [json.dumps(entry) for entry in (
            {"MESSAGE": "one"}, {"MESSAGE": "one\n", "CONTAINER_NAME": "job"}, {"MESSAGE": "two\n", "CONTAINER_NAME": "job"}, {"MESSAGE": None}, {},
            {"MESSAGE": list(b"\x1b[32mgreen\x1b[0m")}, {"MESSAGE": list(b"\xff bad")}, {"MESSAGE": ["first", "second"]}, {"MESSAGE": PODMAN_LINE})]
        self.assertEqual(journal.journal_lines(lines), ["one", "two", "(a line that journalctl didn't give)", "", "\x1b[32mgreen\x1b[0m", "\ufffd bad", "first\nsecond"])


if __name__ == "__main__":
    unittest.main()
