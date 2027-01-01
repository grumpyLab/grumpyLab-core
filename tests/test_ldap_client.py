"""The directory's logins on an ordinary host (ldap_client)."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROLE = Path(__file__).resolve().parents[1] / "orchestration/ansible/roles/ldap_client"


@unittest.skipUnless(shutil.which("ansible-playbook"), "needs Ansible (run in the toolbox)")
class PamTests(unittest.TestCase):
    def test_a_stack_that_asks_sssd_first_is_put_back_and_stops_the_run(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        text = (ROLE / "tasks/main.yml").read_text().replace("/etc/pam.d/", f"{tmp}/")
        part = text[text.index("- name: Read the PAM account stack"):text.index("- name: Let the admin group use sudo")]
        (tmp / "play.yml").write_text("- hosts: localhost\n  gather_facts: false\n  tasks:\n" + "".join(f"    {line}\n" for line in part.splitlines()))
        (tmp / "pam-auth-update").write_text(f'#!/bin/sh\n[ "$*" = "--disable sss" ] && echo > {tmp}/asked\nsed -i /pam_sss/d {tmp}/common-account\n')
        (tmp / "pam-auth-update").chmod(0o755)
        (tmp / "ansible.cfg").write_text("[defaults]\n")
        local, sss = "account\tsufficient\t\t\tpam_localuser.so\n", "account\t[default=bad success=ok]\tpam_sss.so\n"
        for stack, right in ((local + sss, True), (sss + local, False)):
            with self.subTest(stack=stack):
                (tmp / "asked").unlink(missing_ok=True)
                (tmp / "common-account").write_text(stack)
                done = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", str(tmp / "play.yml")], capture_output=True, text=True, check=False,
                                      env={**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}", "ANSIBLE_CONFIG": str(tmp / "ansible.cfg"), "ANSIBLE_NOCOLOR": "1"})
                self.assertEqual((done.returncode == 0, (tmp / "asked").exists(), "pam_sss" in (tmp / "common-account").read_text()), (right, not right, right), done.stdout + done.stderr)
                self.assertEqual("pam_sss is turned off again" in " ".join(done.stdout.split()), not right)


if __name__ == "__main__":
    unittest.main()
