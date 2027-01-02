"""Two hosts that serve together are never in one maintenance run (playbooks/tasks/maintenance-start.yml, scripts/maintenance_pairs.py)."""

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import configuration  # noqa: E402
import maintenance_pairs  # noqa: E402

ANSIBLE = shutil.which("ansible-playbook")


class PairTests(unittest.TestCase):
    def refused(self, tree, options, says):
        done = subprocess.run([ANSIBLE, "-i", tree / "hosts.yml", "-c", "local", "--check", "-e", "ansible_become=false", *options, *([] if options[-1].endswith(".yml") else ["playbooks/orchestrate-reboots.yml"])],
                              cwd=ROOT / "orchestration/ansible", env={**os.environ, "ANSIBLE_CONFIG": "ansible.cfg"}, capture_output=True, text=True)
        self.assertIn(says, " ".join(done.stdout.split()), done.stdout + done.stderr)
        self.assertEqual(len(re.findall("(?:failed|unreachable)=1", done.stdout)), 1, "the run goes on to another host")
        self.assertNotIn("Read the host's family", done.stdout)

    def test_a_host_waits_for_the_one_that_serves_with_it(self):
        tree = configuration.live_copy(self, {"systemctl": '#!/bin/sh\n[ "$1" = is-system-running ] && echo running || echo broken.service\n'})
        (tree / "hosts.yml").write_text(yaml.safe_dump({"managed_linux": {"hosts": dict.fromkeys(("infra01", "infra02", "node01", "node02", "node03"))}}))
        (tree / "notes").mkdir()
        options = ["--limit", "infra02", "-e", "reboot_own_boot_id=another-machine", "-e", f"maintenance_folder={tree}/notes"]
        (tree / "notes/done").touch()
        self.refused(tree, options, "infra01 serves together with it, and had its own less than 3 days ago")
        os.utime(tree / "notes/done", (time.time() - 4 * 86400,) * 2)
        self.refused(tree, options, "Failed: broken.service")  # no longer the pause
        (tree / "notes/begun").touch()
        self.refused(tree, options, "its maintenance is going on or was broken off")
        for name in ("reboots", "package-maintenance"):  # the last word has the check
            self.assertIn("maintenance-end.yml", str(yaml.safe_load((ROOT / f"orchestration/ansible/playbooks/orchestrate-{name}.yml").read_text())[0]["tasks"][-1]))

    def test_of_two_runs_at_the_same_moment_at_most_one_goes_on(self):
        """Two real runs of the start, each held until the other one has looked at its partner too. Each host keeps its notes in a folder of its own."""
        tree = configuration.live_copy(self, {"systemctl": """#!/bin/sh
[ "$1" = is-system-running ] && echo running
[ "$2" = --state=failed ] || exit 0
touch "$NOTES/met"
for _ in $(seq 600); do [ -e "$NOTES/../infra01/met" ] && [ -e "$NOTES/../infra02/met" ] && exit 0; sleep 0.1; done
exit 1
"""})
        for host in ("infra01", "infra02"):
            (tree / host).mkdir()
            (tree / host / "python").write_text(f'#!/bin/sh\nNOTES={tree}/{host} exec {sys.executable} "$@"\n')
            (tree / host / "python").chmod(0o755)
        (tree / "hosts.yml").write_text(yaml.safe_dump({"all": {"hosts": {host: {"ansible_python_interpreter": f"{tree}/{host}/python"} for host in ("infra01", "infra02")}}}))
        books = ROOT / "orchestration/ansible/playbooks"
        (tree / "start.yml").write_text(yaml.safe_dump([{"hosts": "all", "gather_facts": False, "vars_files": [f"{books}/vars/maintenance.yml"],
                                                         "tasks": [{"import_tasks": f"{books}/tasks/maintenance-start.yml"}]}]))
        runs = {host: subprocess.Popen([ANSIBLE, "-i", tree / "hosts.yml", "-c", "local", "--limit", host, "-e", "reboot_own_boot_id=another-machine", "-e", "maintenance_folder=$NOTES",
                                        "-e", '{"maintenance": {"pairs": [["infra01", "infra02"]]}}', tree / "start.yml"], cwd=ROOT / "orchestration/ansible",
                                       env={**os.environ, "ANSIBLE_CONFIG": "ansible.cfg"}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for host in ("infra01", "infra02")}
        said = {host: run.communicate()[0] for host, run in runs.items()}
        self.assertLessEqual([run.returncode for run in runs.values()].count(0), 1, said)
        for host, run in runs.items():
            self.assertEqual((tree / host / "begun").exists(), run.returncode == 0, said[host])
            self.assertTrue(run.returncode == 0 or "its maintenance is going on" in " ".join(said[host].split()), said[host])

    def test_what_must_not_go_together_stops_the_run_before_a_change(self):
        """The real playbooks as a preview on this machine; systemctl is a stand-in that reports one failed service."""
        tree = configuration.live_copy(self, {"systemctl": '#!/bin/sh\n[ "$1" = is-system-running ] && { echo degraded; exit 1; }\necho broken.service\n'})
        self.assertEqual(maintenance_pairs.validate(tree), [])
        (tree / "hosts.yml").write_text(yaml.safe_dump({"managed_linux": {"hosts": {**dict.fromkeys(("app01", "infra01")), "infra02": {"ansible_connection": "ssh"}},
                                                                          "children": {"proxmox": {"hosts": dict.fromkeys(("node01", "node02", "node03"))}}}}))
        elsewhere = ["-e", "reboot_own_boot_id=another-machine"]
        for options, says, settings in (
                (["--limit", "infra01,infra02", *elsewhere], "at most one of each", None),
                (elsewhere, "This run needs a limit", None),
                (["--limit", "", *elsewhere], "This run needs a limit", None),
                (["--limit", "node01", *elsewhere], "A Proxmox node has a job of its own: node01", None),
                (["--limit", "node01", *elsewhere, "playbooks/orchestrate-package-maintenance.yml"], "A Proxmox node has a job of its own: node01", None),
                (["--limit", "app01"], "this run comes from it", None),
                (["--limit", "infra01", *elsewhere], "infra02 serves together with it and isn't well (no answer;", None),  # no login there in this test
                (["--limit", "infra02", *elsewhere, "-e", "ansible_connection=local"], "infra01 serves together with it and isn't well (degraded;", None),
                (["--limit", "app01,infra01", *elsewhere], "Failed: broken.service", None),
                (["--limit", "app01", *elsewhere], "doesn't know: typo02", "maintenance: {pairs: [[infra01, typo02]]}"),
                (["--limit", "app01", *elsewhere], "has no maintenance.pairs", "maintenance:"), (["--limit", "app01", *elsewhere], "has no maintenance.pairs", "")):
            with self.subTest(says=says, options=options):
                if settings is not None:
                    (tree / maintenance_pairs.FILE).write_text(settings)
                self.refused(tree, options, says)
        (tree / maintenance_pairs.FILE).write_text("maintenance: {pairs: [[infra01, typo02]]}")
        said = " ".join(maintenance_pairs.validate(tree))  # a server that left its pair
        self.assertIn("typo02 is not a host", said)
        self.assertIn("infra01, infra02 serve dns together", said)
