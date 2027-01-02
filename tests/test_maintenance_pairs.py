"""Two hosts that serve together are never in one maintenance run (playbooks/tasks/maintenance-start.yml, scripts/maintenance_pairs.py)."""

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import configuration  # noqa: E402
import maintenance_pairs  # noqa: E402

ANSIBLE = shutil.which("ansible-playbook")


class PairTests(unittest.TestCase):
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
                done = subprocess.run([ANSIBLE, "-i", tree / "hosts.yml", "-c", "local", "--check", "-e", "ansible_become=false", *options, *([] if options[-1].endswith(".yml") else ["playbooks/orchestrate-reboots.yml"])],
                                      cwd=ROOT / "orchestration/ansible", env={**os.environ, "ANSIBLE_CONFIG": "ansible.cfg"}, capture_output=True, text=True)
                self.assertIn(says, " ".join(done.stdout.split()), done.stdout + done.stderr)
                self.assertEqual(len(re.findall("(?:failed|unreachable)=1", done.stdout)), 1, "the run goes on to another host")
                self.assertNotIn("Read the host's family", done.stdout)
        (tree / maintenance_pairs.FILE).write_text("maintenance: {pairs: [[infra01, typo02]]}")
        said = " ".join(maintenance_pairs.validate(tree))  # a server that left its pair
        self.assertIn("typo02 is not a host", said)
        self.assertIn("infra01, infra02 serve dns together", said)
