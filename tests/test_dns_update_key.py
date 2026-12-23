"""octoDNS gets the update key from the DNS primary, and a rotation proves itself or goes back."""

import base64
import contextlib
import io
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import checkout_paths  # noqa: E402
import dns_update_key  # noqa: E402

ROTATE = ROOT / "orchestration/ansible/roles/bind9_server/files/grumpylab-dns-key-rotate"
KEY = base64.b64encode(b"throwaway key, only for this test").decode()


def key_file(secret=KEY, name="grumpylab-update", algorithm="hmac-sha256", head=""):
    return f'{head}key "{name}" {{\n\talgorithm {algorithm};\n\tsecret "{secret}";\n}};\n'


class FromThePrimary(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        shutil.copytree(ROOT / "tests/config", self.tmp / "config")
        self.vms = self.tmp / "config/hosts/infra/infra-vms.yaml"
        self.vms.write_text("infra_vms:\n- {name: a, roles: [dns-primary, ldap], address: 192.0.2.53}\n"
                            "- {name: b, roles: [dns-secondary], address: 192.0.2.54}\n")
        self.login = self.tmp / "ansible.key"
        self.login.write_text("x")
        self.root = checkout_paths.Tree(ROOT, self.tmp / "config")
        self.environ = {"ANSIBLE_PRIVATE_KEY_FILE": str(self.login)}
        self.ansible_user = dns_update_key.ansible_user  # the real one, for its own tests
        self.enterContext(mock.patch.object(dns_update_key, "ansible_user", return_value="someone"))

    def ask(self, stdout="", code=0, stderr=""):
        done = subprocess.CompletedProcess([], code, stdout, stderr)
        with mock.patch.object(dns_update_key.subprocess, "run", return_value=done) as run:
            try:
                return dns_update_key.secret(self.root, self.environ)
            finally:
                self.argv = run.call_args.args[0] if run.called else None

    def refused(self, text, **answer):
        with self.assertRaises(dns_update_key.KeyProblem) as caught:
            self.ask(**answer)
        self.assertIn(text, str(caught.exception))
        self.assertNotIn(KEY, str(caught.exception))

    def test_the_key_is_read_over_ansibles_login_with_the_pinned_host_key(self):
        for text in (key_file(), key_file(head="// Ansible managed (bind9_server role): RFC2136 update key.\n").replace("\t", "    ")):
            self.assertEqual(self.ask(text), KEY)
        self.assertEqual(self.argv[-2], "someone@192.0.2.53")
        self.assertEqual(self.argv[-1], "sudo -n cat /etc/bind/keys/update.key")
        for word in ("StrictHostKeyChecking=yes", "GlobalKnownHostsFile=/dev/null", "BatchMode=yes", str(self.login),
                     f'UserKnownHostsFile="{self.tmp}/config/metadata/config/private/ssh/known_hosts"'):
            self.assertIn(word, self.argv)

    def test_what_stops_it(self):
        self.refused("holds no TSIG key", stdout="")
        self.refused("holds no TSIG key", stdout=KEY)
        self.refused("Permission denied", code=255, stderr="x@192.0.2.53: Permission denied (publickey).")
        self.refused("names grumpylab-update", stdout=key_file(name="older"))
        self.refused("names grumpylab-update", stdout=key_file(algorithm="hmac-sha512"))
        with mock.patch.object(dns_update_key.subprocess, "run", side_effect=subprocess.TimeoutExpired("ssh", 60, output=KEY)):
            with self.assertRaisesRegex(dns_update_key.KeyProblem, "was not read .TimeoutExpired."):
                dns_update_key.secret(self.root, self.environ)
        self.login.unlink()
        self.refused("make ansible-keys-prepare")
        self.assertIsNone(self.argv)

    @unittest.skipUnless(shutil.which("ansible-inventory"), "needs Ansible (the toolbox has it)")
    def test_the_login_is_the_one_ansible_uses(self):
        # The test inventory has infra01 in old_login_vms; Ansible's own program answers.
        environ = {**os.environ, "GRUMPYLAB_CONFIG_DIR": str(self.tmp / "config")}
        inventory = yaml.safe_load((self.tmp / "config/metadata/inventory/private/hosts.yml").read_text())["all"]
        old = inventory["children"]["old_login_vms"]
        self.assertIn("infra01", old["hosts"])
        self.assertNotEqual(old["vars"]["ansible_user"], inventory["vars"]["ansible_user"])
        for host, user in (("infra01", old["vars"]["ansible_user"]), ("infra02", inventory["vars"]["ansible_user"]),
                           ("not-in-it", inventory["vars"]["ansible_user"])):
            self.assertEqual(self.ansible_user(self.root, environ, host), user, host)

    def test_an_inventory_that_cannot_be_read_stops_it(self):
        for given, said in (({"return_value": subprocess.CompletedProcess([], 1, "", "ERROR! no inventory")}, "no inventory"),
                            ({"return_value": subprocess.CompletedProcess([], 0, "not json", "")}, "was not read"),
                            ({"side_effect": FileNotFoundError()}, "run this in the toolbox")):
            with mock.patch.object(dns_update_key.subprocess, "run", **given):
                with self.assertRaisesRegex(dns_update_key.KeyProblem, said):
                    self.ansible_user(self.root, {}, "infra01")

    def test_it_needs_exactly_one_primary(self):
        for text in ("infra_vms: []\n", "infra_vms:\n- {roles: [dns-primary], address: 192.0.2.1}\n- {roles: [dns-primary], address: 192.0.2.2}\n",
                     "infra_vms:\n- {roles: [dns-primary], address: }\n"):
            self.vms.write_text(text)
            self.refused("exactly one dns-primary")

    def run_it(self, ssh, *command, live=True):
        """The script itself, with a fake ssh first in PATH; returns the finished process."""
        folder = self.tmp / "bin"
        folder.mkdir(exist_ok=True)
        (folder / "ansible-inventory").write_text("#!/bin/sh\necho '{\"_meta\": {\"hostvars\": {}}}'\n")
        (folder / "ansible-inventory").chmod(0o755)
        (folder / "ssh").write_text(ssh)
        (folder / "ssh").chmod(0o755)
        (self.tmp / "config" / checkout_paths.MARKER).write_text(f"example: {'false' if live else 'true'}\n")
        return subprocess.run([sys.executable, str(ROOT / "scripts/dns_update_key.py"), "run", *command], capture_output=True, text=True,
                              check=False, env={"PATH": f"{folder}:{os.environ['PATH']}", "INTERNAL_DNS_KEY_SECRET": "left-over",
                                                "GRUMPYLAB_CONFIG_DIR": str(self.tmp / "config"), **self.environ})

    def test_the_command_gets_the_primarys_key_in_its_environment_only(self):
        ssh = f"#!/bin/sh\ncat <<'EOF'\n{key_file()}EOF\n"
        seen = self.tmp / "seen"
        done = self.run_it(ssh, "sh", "-c", f'printf %s "$INTERNAL_DNS_KEY_SECRET" > {seen}; tr "\\0" " " < /proc/$$/cmdline; exit 7', "octodns-sync")
        self.assertEqual((done.returncode, seen.read_text()), (7, KEY), done.stderr)
        self.assertNotIn(KEY, done.stdout + done.stderr)

    def test_the_command_does_not_start_without_it(self):
        for ssh, live in (("#!/bin/sh\necho no route >&2\nexit 255\n", True), (f"#!/bin/sh\necho '{KEY}'\n", True), ("#!/bin/sh\n", False)):
            done = self.run_it(ssh, "echo", "started", live=live)
            self.assertNotEqual(done.returncode, 0)
            self.assertNotIn("started", done.stdout)
            self.assertNotIn(KEY, done.stdout + done.stderr)

    def test_usage(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(dns_update_key.main([]), 2)


class TheConverge(unittest.TestCase):
    """Which key the converge hands to the role: the settings from before still work beside the new ones."""

    OLD = {"name_env": "A_NAME", "secret_env": "A_SECRET", "algorithm_env": "AN_ALGORITHM"}
    NEW = {"generate": True, "name": "k", "algorithm": "hmac-sha256"}

    def handed_over(self, key, role, environ):
        play = next(play for play in yaml.safe_load((ROOT / "orchestration/ansible/playbooks/converge-dns-server.yml").read_text())
                    if play["name"] == "Check the DNS server settings")
        env = jinja2.Environment(undefined=jinja2.StrictUndefined)
        env.globals["lookup"] = lambda plugin, name: environ.get(name, "")
        facts = {"dns_server": {"update_key": key}, "dns_server_my_role": role, "dns_server_profile_name": "production"}

        def value(text):
            text = text.strip()
            return env.compile_expression(text[2:-2].strip(), undefined_to_none=False)(**facts)

        facts["dns_server_update_key_old"] = value(play["vars"]["dns_server_update_key_old"])
        for task in play["pre_tasks"]:
            module = next((name for name in ("ansible.builtin.set_fact", "ansible.builtin.assert") if name in task), None)
            if not module or "update key" not in task["name"] or not env.compile_expression(task["when"])(**facts):
                continue
            if module.endswith("assert"):
                facts["required"] = all(env.compile_expression(line)(**facts) for line in task[module]["that"])
            else:
                given = task[module]["dns_server_update_key"]
                facts["dns_server_update_key"] = value(given) if isinstance(given, str) else {k: value(v) for k, v in given.items()}
        return facts.get("dns_server_update_key"), facts.get("required")

    def test_old_settings_read_the_environment(self):
        environ = {"A_NAME": "k", "A_SECRET": KEY}
        self.assertEqual(self.handed_over(self.OLD, "primary", environ), ({"name": "k", "algorithm": "hmac-sha256", "secret": KEY}, True))
        self.assertFalse(self.handed_over(self.OLD, "primary", {"A_NAME": "k"})[1])

    def test_new_settings_leave_it_to_the_primary(self):
        self.assertEqual(self.handed_over(self.NEW, "primary", {"A_SECRET": KEY}), (self.NEW, None))

    def test_a_secondary_gets_none(self):
        for key in (self.OLD, self.NEW):
            self.assertEqual(self.handed_over(key, "secondary", {"A_SECRET": KEY}), ({}, None))


# named's part: it takes the key file when it reloads, and answers for that key only.
NAMED = {
    "rndc": """#!/bin/bash
[[ -e $LAB/reload-fails ]] && exit 1
[[ -e $LAB/reload-hangs ]] && { touch $LAB/hanging; rm $LAB/reload-hangs; sleep 5; }
[[ -e $LAB/reload-ignored ]] || cp "$GRUMPYLAB_DNS_KEY_FILE" $LAB/loaded
""",
    "dig": """#!/bin/bash
while [[ $1 != -k ]]; do shift; done
[[ -e $LAB/accepts-all ]] || cmp -s "$2" $LAB/loaded || { echo ";; ->>HEADER<<- opcode: QUERY, status: NOTAUTH"; exit 0; }
echo ";; ->>HEADER<<- opcode: QUERY, status: NOERROR"
""",
    "tsig-keygen": """#!/bin/bash
printf 'key "%s" {\\n\\talgorithm %s;\\n\\tsecret "bmV3IGtleQ%s==";\\n};\\n' "$3" "$2" $RANDOM
""",
    "sleep": "#!/bin/bash\n[[ $1 == 5 ]] && exec /bin/sleep 5\nexit 0\n",
}


class Rotation(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.key = self.tmp / "keys/update.key"
        self.key.parent.mkdir()
        self.key.write_text(key_file())
        self.key.chmod(0o640)
        shutil.copy(self.key, self.tmp / "loaded")
        for name, text in NAMED.items():
            tool = self.tmp / "bin" / name
            tool.parent.mkdir(exist_ok=True)
            tool.write_text(text)
            tool.chmod(0o755)
        self.environ = {"PATH": f"{self.tmp}/bin:{os.environ['PATH']}", "LAB": str(self.tmp), "GRUMPYLAB_DNS_KEY_FILE": str(self.key)}
        self.argv = ["bash", str(ROTATE), "grumpylab-update", "hmac-sha256", "lab.example.net"]

    def rotate(self):
        return subprocess.run(self.argv, env=self.environ, capture_output=True, text=True, check=False)

    def old_key_is_back(self, done, why):
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(why, done.stderr)
        self.assertEqual(self.key.read_text(), key_file())
        self.assertEqual([path.name for path in self.key.parent.iterdir()], ["update.key"])

    def test_a_new_key_replaces_the_old_one(self):
        done = self.rotate()
        self.assertEqual((done.returncode, done.stdout), (0, "ROTATED: the new key works, the old one is refused\n"), done.stderr)
        self.assertNotIn(KEY, self.key.read_text())
        self.assertEqual(self.key.read_text(), (self.tmp / "loaded").read_text())
        self.assertEqual(self.key.stat().st_mode & 0o777, 0o640)
        self.assertEqual([path.name for path in self.key.parent.iterdir()], ["update.key"])
        self.assertNotIn("bmV3", done.stdout + done.stderr)

    def test_a_failure_puts_the_old_key_back(self):
        (self.tmp / "reload-ignored").touch()
        self.old_key_is_back(self.rotate(), "doesn't accept the new key")
        (self.tmp / "reload-ignored").unlink()
        (self.tmp / "accepts-all").touch()
        self.old_key_is_back(self.rotate(), "still accepts the old key")
        (self.tmp / "accepts-all").unlink()
        (self.tmp / "reload-fails").touch()
        self.old_key_is_back(self.rotate(), "putting the old key back failed too")

    def test_an_interruption_puts_the_old_key_back(self):
        (self.tmp / "reload-hangs").touch()
        running = subprocess.Popen(self.argv, env=self.environ, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
        for _ in range(100):
            if (self.tmp / "hanging").exists():
                break
            time.sleep(0.05)
        self.assertNotEqual(self.key.read_text(), key_file())
        os.killpg(running.pid, signal.SIGTERM)
        _, stderr = running.communicate(timeout=20)
        self.old_key_is_back(subprocess.CompletedProcess([], running.returncode, "", stderr), "the old key is back and works")

    def test_a_rotation_that_was_killed_half_way_is_finished_by_the_next(self):
        (self.tmp / "loaded").write_text(key_file(secret="b2xkZXI="))
        self.assertEqual(self.rotate().returncode, 0)

    def test_no_key_yet(self):
        self.key.unlink()
        done = self.rotate()
        self.assertEqual((done.returncode, list(self.key.parent.iterdir())), (1, []))
        self.assertIn("the converge makes it", done.stderr)


if __name__ == "__main__":
    unittest.main()
