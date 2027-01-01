"""The directory and a host's own accounts never share a number under two names (role ldap_client, core#683)."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
TASKS = ROOT / "orchestration/ansible/roles/ldap_client/tasks/numbers.yml"
# Like the real one: the directory answers only for the numbers that are asked, and with 2 when one isn't there.
GETENT = """#!/bin/bash
[ "$1" = -s ] || exit 9
file="$FAKE/$2-$3"; shift 3
[ $# -gt 0 ] || { [[ "$file" = *files-* ]] || exit 9; cat "$file"; exit; }
code=0
for number; do [ "$number" -ge 70000 ] || exit 9; grep -E "^[^:]*:[^:]*:$number:" "$file" || code=2; done
exit $code
"""


@unittest.skipUnless(shutil.which("ansible-playbook"), "needs ansible-playbook (scripts/toolbox make check)")
class SharedNumbers(unittest.TestCase):
    def converge(self, people, groups):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name, text in {"files-passwd": "root:x:0:0::/root:/bin/sh\nada:x:70001:70001::/home/ada:/bin/sh\nbob:x:70002:70002::/home/bob:/bin/sh\n",
                               "files-group": "root:x:0:\nada:x:70001:\n", "sss-passwd": people, "sss-group": groups}.items():
                (folder / name).write_text(text)
            (folder / "ansible.cfg").write_text("")
            (folder / "getent").write_text(GETENT)
            (folder / "getent").chmod(0o755)
            play = {"hosts": "localhost", "gather_facts": False, "vars": {"ldap_client_min_id": 70000}, "tasks": [{"include_tasks": str(TASKS)}]}
            (folder / "play.yml").write_text(json.dumps([play]))
            done = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", str(folder / "play.yml")], cwd=folder, capture_output=True, text=True,
                                  env={**os.environ, "FAKE": tmp, "PATH": f"{tmp}:{os.environ['PATH']}", "ANSIBLE_HOME": tmp, "ANSIBLE_LOCAL_TEMP": tmp,
                                       "ANSIBLE_CONFIG": f"{tmp}/ansible.cfg", "ANSIBLE_NOCOLOR": "1"})
            return done.returncode, " ".join((done.stdout + done.stderr).split())

    def test_the_same_name_passes_and_another_one_stops(self):
        code, out = self.converge("ada:*:70001:70001:::\n", "ada:*:70001:\n")
        self.assertEqual(code, 0, out)
        code, out = self.converge("ada:*:70001:70001:::\neve:*:70002:70002:::\n", "")
        self.assertNotEqual(code, 0)
        self.assertIn("UID 70002 is bob on localhost and eve in the directory.", out)
        code, out = self.converge("", "staff:*:70001:\n")
        self.assertNotEqual(code, 0)
        self.assertIn("GID 70001 is ada on localhost and staff in the directory.", out)


if __name__ == "__main__":
    unittest.main()
