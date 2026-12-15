"""A rebuilt Proxmox host keeps a stored token secret (proxmox_access files/set-token-secret.py and its tasks)."""

import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "orchestration/ansible/roles/proxmox_access"
SPEC = importlib.util.spec_from_file_location("set_token_secret", ROLE / "files/set-token-secret.py")
SCRIPT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SCRIPT)

TOKEN = "agent@pve!grumpylab"
OLD = "11111111-2222-3333-4444-555555555555"
STORED = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
FILE = f"root@pam!other 99999999-2222-3333-4444-555555555555\n{TOKEN} {OLD}\n"


class ScriptTests(unittest.TestCase):
    def run_script(self, text, secret=STORED, accepted=True, tokenid=TOKEN):
        asked = []

        def check(tokenid, secret):
            asked.append((tokenid, secret))
            return accepted

        err = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "token.cfg"
            path.write_text(text)
            out = io.StringIO()
            stdout, stderr = sys.stdout, sys.stderr
            sys.stdout, sys.stderr = out, err
            try:
                code = SCRIPT.main(io.StringIO(json.dumps({"tokenid": tokenid, "secret": secret})), path, check)
            finally:
                sys.stdout, sys.stderr = stdout, stderr
            return code, path.read_text(), out.getvalue() + err.getvalue(), asked

    def test_the_stored_secret_replaces_the_new_one_and_is_never_printed(self):
        code, text, output, asked = self.run_script(FILE)
        self.assertEqual(code, 0)
        self.assertEqual(text, f"root@pam!other 99999999-2222-3333-4444-555555555555\n{TOKEN} {STORED}\n")
        self.assertEqual(output, "changed\n")
        self.assertEqual(asked, [(TOKEN, STORED)])

    def test_a_second_run_changes_nothing(self):
        code, text, output, _ = self.run_script(f"{TOKEN} {STORED}\n")
        self.assertEqual((code, output), (0, "unchanged\n"))

    def test_bad_input_changes_nothing_and_shows_no_secret(self):
        for secret, tokenid, contents, message in (
                ("not-a-secret\nroot@pam!x " + STORED, TOKEN, FILE, "not a Proxmox token secret"),
                (STORED, "agent@pve!other", FILE, "0 times"),
                (STORED, TOKEN, FILE + f"{TOKEN} {OLD}\n", "2 times"),
                (STORED, "agent@pve!x y", FILE, "malformed")):
            with self.subTest(message=message):
                code, text, output, asked = self.run_script(contents, secret=secret, tokenid=tokenid)
                self.assertEqual(code, 2)
                self.assertEqual(text, contents)
                self.assertIn(message, output)
                self.assertNotIn(STORED, output)
                self.assertEqual(asked, [])

    def test_a_secret_the_api_refuses_fails(self):
        code, _, output, _ = self.run_script(FILE, accepted=False)
        self.assertEqual(code, 2)
        self.assertIn("refuses the stored secret", output)
        self.assertNotIn(STORED, output)


class TaskTests(unittest.TestCase):
    def setUp(self):
        tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        self.names = [t.get("name") for t in tasks]
        self.tasks = {t.get("name"): t for t in tasks}

    def test_the_secret_goes_on_standard_input_and_is_never_logged(self):
        task = self.tasks["Give tokens the secret already stored for them"]
        self.assertTrue(task["no_log"])
        self.assertEqual(task["ansible.builtin.command"]["argv"],
                         ["python3", "-c", "{{ lookup('ansible.builtin.file', 'set-token-secret.py') }}"])
        self.assertIn("'secret': lookup('ansible.builtin.env', item.value.secret_env)",
                      task["ansible.builtin.command"]["stdin"])
        self.assertEqual(task["when"][0], "proxmox_access_stored_secrets | bool")

    def test_every_configured_token_is_set_so_a_failed_run_is_repaired(self):
        # Not only the tokens this run created: a token left with an unknown secret gets the stored one.
        for name in ("Give tokens the secret already stored for them",
                     "Remove token files that the stored secret makes outdated"):
            self.assertEqual(self.tasks[name]["loop"],
                             "{{ proxmox_access_target.identities | default({}) | dict2items }}", name)
        order = [self.names.index(name) for name in ("Create privilege-separated tokens",
                                                       "Give tokens the secret already stored for them",
                                                       "Keep new token secrets on the controller only")]
        self.assertEqual(order, sorted(order))
        keep = self.tasks["Keep new token secrets on the controller only"]["when"]
        self.assertIn("not (proxmox_access_stored_secrets | bool", keep)
        remove = self.tasks["Remove token files that the stored secret makes outdated"]
        self.assertEqual((remove["ansible.builtin.file"]["state"], remove["delegate_to"]), ("absent", "localhost"))

    def test_only_the_sandbox_host_keeps_its_stored_secret(self):
        defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
        self.assertFalse(defaults["proxmox_access_stored_secrets"])
        playbooks = ROOT / "orchestration/ansible/playbooks"
        sandbox = (playbooks / "converge-sandbox-host.yml").read_text()
        self.assertIn("proxmox_access_stored_secrets: true", sandbox)
        self.assertNotIn("proxmox_access_stored_secrets", (playbooks / "bootstrap-proxmox-access.yml").read_text())
        self.assertIn("$(if $(SANDBOX_NEW_TOKEN),-e proxmox_access_stored_secrets=false)", (ROOT / "Makefile").read_text())


if __name__ == "__main__":
    unittest.main()
