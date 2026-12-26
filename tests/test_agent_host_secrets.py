"""The agent host's secrets fetch: the one replaceable step of the refresh.

Runs the fetch script against a stand-in source with invented values; no
Bitwarden, no real token.
"""

import base64
import contextlib
import datetime
import grp
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
import configuration  # noqa: E402  (the configuration the tests are given)
ROLE = ROOT / "orchestration/ansible/roles/agent_host"
PLAYBOOKS = ROOT / "orchestration/ansible/playbooks"
# No compiled copies next to the role's files: other tests read every file there.
sys.dont_write_bytecode = True

TOKEN = "0.example-token-" + "t" * 40
KEYS = ["AGENT_RO_SSH_PRIVATE_KEY_B64", "AGENT_RO_TOKEN_SECRET_NODE01", "SANDBOX_TOKEN_SECRET"]


def load():
    path = ROLE / "files/grumpylab-agent-secrets"
    loader = importlib.machinery.SourceFileLoader("grumpylab_agent_secrets", str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


secrets = load()


def ssh_key(folder: Path) -> str:
    path = folder / "made.key"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "test", "-f", str(path)], check=True)
    value = base64.b64encode(path.read_bytes()).decode()
    path.unlink()
    (folder / "made.key.pub").unlink()
    return value


@unittest.skipUnless(shutil.which("ssh-keygen"), "needs ssh-keygen")
class FetchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.answer = self.tmp / "answer.json"
        self.log = self.tmp / "source.log"
        self.source = self.tmp / "source"
        # The stand-in records how it was called, then prints the answer, or fails.
        self.source.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            f"log = {str(self.log)!r}\n"
            "with open(log, 'a') as f:\n"
            "    f.write(json.dumps({'argv': sys.argv[1:], 'home': os.environ.get('HOME'),\n"
            "        'home_empty': not os.listdir(os.environ['HOME']), 'token': os.environ.get('BWS_ACCESS_TOKEN')}) + '\\n')\n"
            "open(os.path.join(os.environ['HOME'], 'state'), 'w').write('session')\n"
            f"answer = open({str(self.answer)!r}).read()\n"
            "if answer.startswith('FAIL'):\n"
            "    sys.stderr.write('could not log in with ' + os.environ['BWS_ACCESS_TOKEN'] + '\\n'); sys.exit(3)\n"
            "sys.stdout.write(answer)\n")
        self.source.chmod(0o755)
        (self.tmp / "token").write_text(TOKEN + "\n")
        self.values = {KEYS[0]: ssh_key(self.tmp), KEYS[1]: "node-secret-1", KEYS[2]: "it's a $secret"}
        self.answer_with(self.values)
        self.config = {"source": str(self.source), "project_id": "00000000-0000-0000-0000-000000000001",
                       "keys": KEYS, "token": str(self.tmp / "token"), "dir": str(self.tmp / "run/secrets"),
                       "group": grp.getgrgid(os.getgid()).gr_name}
        self.config_file = self.tmp / "config.json"
        self.config_file.write_text(json.dumps(self.config))

    def answer_with(self, values, extra=()):
        entries = [{"id": str(n), "key": key, "value": value, "projectId": "p"} for n, (key, value) in
                   enumerate(list(values.items()) + list(extra))]
        self.answer.write_text(json.dumps(entries))

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = secrets.main(list(argv), self.config_file)
        return code, out.getvalue(), err.getvalue()

    def status(self):
        return json.loads((self.tmp / "run/secrets-status.json").read_text())

    def test_the_set_is_written_for_the_account_to_read(self):
        code, out, err = self.run_main()
        self.assertEqual(code, 0, err)
        folder = self.tmp / "run/secrets"
        self.assertTrue(folder.is_symlink())
        self.assertEqual((folder / KEYS[1]).read_text(), "node-secret-1")
        env = (folder / "env").read_text()
        self.assertIn("AGENT_RO_TOKEN_SECRET_NODE01=node-secret-1\n", env)
        self.assertNotIn("_B64", env)
        self.assertEqual(subprocess.run(["bash", "-c", f"source {folder}/env; printf %s \"$SANDBOX_TOKEN_SECRET\""],
                                        capture_output=True, text=True).stdout, "it's a $secret")
        self.assertTrue((folder / "agent-ro.key").read_bytes().startswith(b"-----BEGIN OPENSSH PRIVATE KEY"))
        self.assertTrue((folder / "agent-ro.pub").read_text().startswith("ssh-ed25519 "))
        for name in ("env", KEYS[1], "agent-ro.key"):
            self.assertEqual(stat.S_IMODE((folder / name).stat().st_mode), 0o440, name)
        self.assertEqual(stat.S_IMODE(folder.resolve().stat().st_mode), 0o750)
        self.assertEqual(self.status()["last_error"], "")
        self.assertEqual(self.status()["keys"], KEYS)
        for value in self.values.values():
            self.assertNotIn(value, out + err + json.dumps(self.status()))

    def test_the_source_gets_the_token_and_an_empty_home_that_is_deleted(self):
        self.run_main()
        [call] = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual(call["argv"], [self.config["project_id"]])
        self.assertEqual(call["token"], TOKEN)
        self.assertTrue(call["home_empty"])
        self.assertFalse(Path(call["home"]).exists(), "the source's HOME, with its session, must be gone")

    def test_a_new_set_replaces_the_old_one_as_a_whole(self):
        self.run_main()
        first = (self.tmp / "run/secrets").resolve()
        self.answer_with({**self.values, KEYS[1]: "node-secret-2"})
        self.assertEqual(self.run_main()[0], 0)
        self.assertEqual((self.tmp / "run/secrets" / KEYS[1]).read_text(), "node-secret-2")
        self.assertFalse(first.exists())
        self.assertEqual(sorted(p.name for p in (self.tmp / "run").iterdir() if not p.name.startswith(".")),
                         ["secrets", "secrets-status.json"])

    def test_a_bad_answer_keeps_the_previous_set_and_says_why_by_name(self):
        self.run_main()
        for answer, reason in (
            ({k: v for k, v in self.values.items() if k != KEYS[2]}, f"missing: {KEYS[2]}"),
            ({**self.values, KEYS[1]: " "}, f"empty: {KEYS[1]}"),
            ({**self.values, KEYS[0]: "not base64!"}, f"{KEYS[0]} is not base64"),
            ({**self.values, KEYS[0]: base64.b64encode(b"no key").decode()}, f"{KEYS[0]} is not an SSH private key"),
        ):
            with self.subTest(reason=reason):
                self.answer_with(answer)
                code, out, err = self.run_main()
                self.assertEqual(code, 1)
                self.assertIn(reason, err)
                self.assertIn(reason, self.status()["last_error"])
                self.assertEqual((self.tmp / "run/secrets" / KEYS[1]).read_text(), "node-secret-1")
                self.assertNotIn("node-secret", err)
        self.answer_with(self.values, extra=[(KEYS[1], "node-secret-9")])
        code, _, err = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn(f"there more than once: {KEYS[1]}", err)
        self.assertNotIn("node-secret", err)

    def test_a_vanished_token_is_noted_with_the_date_that_it_had(self):
        (self.tmp / "token").unlink()
        (self.tmp / "expires").write_text("2099-01-01\n")
        code, _, err = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("cannot read the token: No such file or directory", err)
        self.assertEqual(self.status()["last_error"], "cannot read the token: No such file or directory")
        self.assertEqual(self.status()["token_expires"], "2099-01-01")

    def test_a_damaged_note_is_written_anew(self):
        self.run_main()
        for text in ("", "{", "[]", "7", '"x"', "null"):
            with self.subTest(text=text):
                (self.tmp / "run/secrets-status.json").write_text(text)
                self.assertEqual(self.run_main()[0], 0)
                self.assertEqual(self.status()["last_error"], "")

    def test_a_failing_source_never_shows_the_token(self):
        self.answer.write_text("FAIL")
        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("the source failed (exit 3)", err)
        self.assertNotIn(TOKEN, err + out + json.dumps(self.status()))
        self.assertFalse((self.tmp / "run/secrets").exists())

    def test_a_token_is_tested_without_writing_anything(self):
        other = self.tmp / "candidate"
        other.write_text("0.candidate-" + "c" * 40)
        code, out, err = self.run_main("--test", str(other))
        self.assertEqual(code, 0, err)
        self.assertIn("the token works; found " + ", ".join(KEYS), out)
        self.assertFalse((self.tmp / "run").exists())
        self.assertIn("0.candidate-", self.log.read_text())

    def test_missing_settings_and_bad_key_names_are_named(self):
        self.config_file.write_text(json.dumps({**self.config, "project_id": "", "token": ""}))
        code, _, err = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("not set: project_id, token", err)
        self.config_file.write_text(json.dumps({**self.config, "keys": ["lower", KEYS[0]]}))
        self.assertIn("keys must be distinct names", self.run_main()[2])


class RoleTests(unittest.TestCase):
    def test_the_fetch_comes_last_and_only_with_a_project(self):
        tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        self.assertEqual(tasks[-1]["ansible.builtin.import_tasks"], "secrets.yml")
        self.assertEqual(tasks[-1]["when"], "agent_host_secrets_project_id | length > 0")
        defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
        self.assertEqual(defaults["agent_host_secrets_project_id"], "")
        self.assertTrue(defaults["agent_host_secrets_dir"].startswith("/run/"))

    def test_only_secrets_yml_knows_the_source(self):
        # The replaceable step: swapping the source touches secrets.yml and the defaults only.
        for path in (ROLE / "tasks").glob("*.yml"):
            if path.name != "secrets.yml":
                self.assertNotIn("bws", path.read_text(), path.name)

    def test_bws_is_the_toolboxs_release(self):
        containerfile = (ROOT / "services/containers/bootstrap/podman-compose/Containerfile").read_text()
        defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
        self.assertIn(f"ARG BWS_VERSION={defaults['agent_host_bws_version']}", containerfile)
        for arch, checksum in defaults["agent_host_bws_sha256"].items():
            self.assertIn(f"bws_arch={arch}; bws_sha256={checksum}", containerfile)

    def test_the_service_runs_at_boot_daily_and_retries(self):
        service = (ROLE / "templates/grumpylab-agent-secrets.service.j2").read_text()
        timer = (ROLE / "templates/grumpylab-agent-secrets.timer.j2").read_text()
        # Either one is enough: the date without its token means that the token has vanished, and that must fail.
        self.assertEqual([line for line in service.splitlines() if line.startswith("Condition")],
                         ["ConditionPathExists=|{{ agent_host_secrets_token_dir }}/token", "ConditionPathExists=|{{ agent_host_secrets_token_dir }}/expires"])
        self.assertIn("Restart=on-failure", service)
        # At boot through the service itself: the timer's random delay would hold the first fetch back.
        self.assertIn("WantedBy=multi-user.target", service)
        self.assertNotIn("OnBootSec", timer)
        for line in ("OnCalendar=daily", "FixedRandomDelay=yes", "Persistent=true"):
            self.assertIn(line, timer)
        tasks = (ROLE / "tasks/secrets.yml").read_text()
        self.assertIn("name: grumpylab-agent-secrets.service\n    enabled: true", tasks)

    def test_the_tools_are_executable_and_installed_root_owned(self):
        for name in ("grumpylab-agent-secrets", "grumpylab-agent-secrets-bws"):
            self.assertTrue(os.access(ROLE / "files" / name, os.X_OK), name)
        tasks = (ROLE / "tasks/secrets.yml").read_text()
        self.assertIn("loop: [grumpylab-agent-secrets, grumpylab-agent-secrets-bws]", tasks)
        self.assertIn('mode: "0700"', tasks)

    def test_the_playbook_gives_the_catalogs_agents_keys(self):
        playbook = (PLAYBOOKS / "converge-agent-host.yml").read_text()
        self.assertIn("lookup('ansible.builtin.env', 'BWS_PROJECT_ID_AGENTS')", playbook)
        self.assertIn("selectattr('project', 'equalto', 'agents')", playbook)
        catalog = yaml.safe_load((configuration.path("metadata/config/shared/secrets-manager-catalog.yaml")).read_text())
        agents = [k["name"] for k in catalog["keys"] if isinstance(k, dict) and k.get("project") == "agents"]
        self.assertGreater(len(agents), 0)
        self.assertTrue(all(re.fullmatch(r"[A-Z][A-Z0-9_]*", name) for name in agents))


class TokenPlaybookTests(unittest.TestCase):
    def setUp(self):
        self.text = (PLAYBOOKS / "install-agent-secrets-token.yml").read_text()
        [self.play] = yaml.safe_load(self.text)

    def test_both_prompts_are_hidden_and_say_so(self):
        # The date's too: a token pasted there would stay in the terminal's history.
        self.assertEqual([p["name"] for p in self.play["vars_prompt"]], ["secrets_token", "secrets_token_expires"])
        for prompt in self.play["vars_prompt"]:
            self.assertIs(prompt["private"], True, prompt["name"])
            self.assertIn("hidden", prompt["prompt"])

    def test_the_accepted_date_is_shown_at_the_end(self):
        [install] = [t for t in self.play["tasks"] if t["name"] == "Install the token"]
        self.assertIn("secrets_token_expires", json.dumps(install["block"][-1]["ansible.builtin.debug"]))

    def test_the_token_is_never_logged(self):
        for task in self.play["tasks"]:
            for step in task.get("block", [task]):
                if "secrets_token |" in json.dumps(step) and "assert" not in json.dumps(step):
                    self.assertTrue(step.get("no_log"), step["name"])
        self.assertTrue(self.play["tasks"][0]["no_log"])

    def test_the_candidate_is_tried_before_it_replaces_the_token(self):
        [install] = [t for t in self.play["tasks"] if t["name"] == "Install the token"]
        names = [step["name"] for step in install["block"]]
        self.assertLess(names.index("Fetch with the candidate before it replaces the token in use"),
                        names.index("Put the candidate in use"))
        self.assertIn("token.new", json.dumps(install["rescue"]))

    @unittest.skipUnless(shutil.which("ansible-playbook"), "needs Ansible (run in the toolbox)")
    def test_an_expiry_date_that_is_not_to_come_stops_it_before_anything_is_written(self):
        # The playbook's own tasks up to the first one that looks at the host, then a stand-in for the rest.
        names = [task["name"] for task in self.play["tasks"]]
        checks = self.play["tasks"][:names.index("Require the fetch service from the agent host converge")]
        self.assertNotIn("copy", json.dumps(checks))
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (tmp / "ansible.cfg").write_text("[defaults]\n")
        (tmp / "play.yml").write_text(yaml.safe_dump([{
            "hosts": "one", "connection": "local", "gather_facts": False,
            "tasks": [*checks, {"name": "Go on", "ansible.builtin.debug": {"msg": "WOULD WRITE"}}]}]))

        def run(date):
            done = subprocess.run(
                ["ansible-playbook", "-i", "one,", "play.yml", "-e",
                 json.dumps({"secrets_token": "invented-token", "secrets_token_expires": date})],
                cwd=tmp, capture_output=True, text=True, check=False,
                env={**os.environ, "ANSIBLE_NOCOLOR": "1", "ANSIBLE_CONFIG": str(tmp / "ansible.cfg")})
            return done.returncode, " ".join((done.stdout + done.stderr).split())

        today = datetime.date.today()
        for date in ("", " ", str(today + datetime.timedelta(days=2)), f" {today.year + 1}-03-01 "):
            with self.subTest(accepted=date):
                code, said = run(date)
                self.assertEqual(code, 0, said)
                self.assertIn("WOULD WRITE", said)
        for date in (str(today), str(today - datetime.timedelta(days=1)), f"{today.year + 1}-02-30", f"{today.year + 1}-3-1",
                     f"01.03.{today.year + 1}", "none", "0.invented-token:pasted-here"):
            with self.subTest(refused=date):
                code, said = run(date)
                self.assertNotEqual(code, 0)
                self.assertNotIn("WOULD WRITE", said)
                self.assertIn("The expiry date was refused, and nothing was written.", said)
                self.assertNotIn("pasted-here", said)
                self.assertNotIn("invented-token", said)

    def test_make_target_runs_it_for_one_host(self):
        makefile = (ROOT / "Makefile").read_text()
        self.assertRegex(makefile, r"agent-secrets-token: .*\n.*AGENT_VM.*\n.*install-agent-secrets-token\.yml --limit")


class RehearsalTests(unittest.TestCase):
    def setUp(self):
        self.text = (PLAYBOOKS / "test-agent-host-secrets.yml").read_text()

    def test_the_service_can_read_the_stand_in(self):
        # The service runs with ProtectHome=yes, which hides /root from the source.
        self.assertIn("ProtectHome=yes", (ROLE / "templates/grumpylab-agent-secrets.service.j2").read_text())
        self.assertNotIn("/root/secrets-stand-in", self.text)

    def test_every_assertion_is_a_condition(self):
        # An unquoted "text: more" in a condition is a mapping to YAML, and Ansible refuses it.
        for play in yaml.safe_load(self.text):
            for task in play.get("tasks", []) + play.get("pre_tasks", []):
                that = task.get("ansible.builtin.assert", {}).get("that", [])
                for condition in that if isinstance(that, list) else [that]:
                    self.assertIsInstance(condition, str, task["name"])


if __name__ == "__main__":
    unittest.main()
