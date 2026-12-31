# check-fast: slow (154 s)
"""The validations of the Podman services and the mail hub end when the storage of a container's folder is silent (core#551).

Their own tasks run here, with programs in the place of podman, realpath and grep that hang, and with limits of a second.
The package cache's validation has its tests in test_package_cache.py.
"""

import copy
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ANSIBLE = ROOT / "orchestration/ansible"
HANGS = ("exec sleep 90", "trap '' TERM\nwhile :; do sleep 1; done")  # the second one ends only by a kill
SHORT = {"--kill-after=5": "--kill-after=1", "30": "1", "600": "1"}


@unittest.skipUnless(shutil.which("ansible-playbook"), "needs ansible-playbook")
class LimitTests(unittest.TestCase):
    def run_tasks(self, name, tasks, programs, **variables):
        """The exit code, the text and the seconds of these tasks of a validation."""
        [play] = yaml.safe_load((ANSIBLE / "playbooks" / name).read_text())
        chosen = [copy.deepcopy(task) for task in play["tasks"] if task["name"] in tasks]
        self.assertEqual([task["name"] for task in chosen], list(tasks))
        limits = {key: [SHORT.get(word, word) for word in value] if value[0] == "timeout" else value for key, value in play["vars"].items()}
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for program, text in programs.items():
            (folder / program).write_text(f"#!/bin/bash\n{text}\n")
            (folder / program).chmod(0o755)
        playbook = folder / "play.yml"
        playbook.write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "vars": {**limits, **variables}, "tasks": chosen}], sort_keys=False))
        # Beside the playbook Ansible looks for the filters that the validation's own folder has.
        (folder / "filter_plugins").symlink_to(ANSIBLE / "playbooks/filter_plugins")
        began = time.monotonic()
        done = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", str(playbook)], cwd=ROOT, capture_output=True, text=True, timeout=120,
                              env={**os.environ, "PATH": f"{folder}:{os.environ['PATH']}", "ANSIBLE_CONFIG": str(ANSIBLE / "ansible.cfg"), "ANSIBLE_NOCOLOR": "1"})
        return done.returncode, " ".join((done.stdout + done.stderr).split()), time.monotonic() - began

    def ends(self, said, *arguments, **variables):
        code, text, seconds = self.run_tasks(*arguments, **variables)
        self.assertNotEqual(code, 0, text)
        self.assertIn(said, text)
        self.assertLess(seconds, 60)

    def test_the_folders_that_containers_mount(self):
        tasks = ("Follow the links in what they mount", "Require an answer from every folder")
        mounts = {"podman_container_mounts": {"stdout_lines": ['{"Name": "app", "Mounts": [{"Type": "bind", "Source": "/vol/pods/app"}]}']}}
        for hang in HANGS:
            with self.subTest(hang=hang):
                self.ends("gave no answer in 30 seconds. Its storage is probably silent", "validate-podman-services.yml", tasks, {"realpath": hang}, **mounts)
        self.ends("could not be followed: too many links", "validate-podman-services.yml", tasks, {"realpath": "echo too many links >&2; exit 1"}, **mounts)
        for programs, variables in (({"realpath": 'echo "${@: -1}"'}, mounts), ({"realpath": "exit 1"}, {"podman_container_mounts": {"stdout_lines": []}})):
            code, text, _ = self.run_tasks("validate-podman-services.yml", tasks, programs, **variables)
            self.assertEqual(code, 0, text)

    SEARCH = ("Look for private keys in the folders of the host that containers read", "Require that it found none", "Require that the search came to its end",
              "Find the links that lead nowhere", "Require that everything else was read")

    def search(self, *folders, programs=()):
        services = [{"name": "app", "host": "localhost", "host_files": {str(folder): "why" for folder in folders}}] if folders else []
        return "validate-podman-services.yml", self.SEARCH, dict(programs), {"podman_pod_services": services}

    def test_the_search_for_private_keys(self):
        """With the real grep and find. It passes only when it has read everything and found none."""
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in ("clean", "key", "dead", "unread", "behind"):
            (folder / name).mkdir()
            (folder / name / "ca.pem").write_text("-----BEGIN CERTIFICATE-----\n")
        (folder / "clean/again").symlink_to("../clean")  # a folder in itself, which grep only warns of
        os.mkfifo(folder / "clean/pipe")  # reading it would never end
        (folder / "key/server.pem").write_text("-----BEGIN " + "PRIVATE KEY-----\n")  # in two parts, or the publication check takes it for one
        (folder / "dead/gone.pem").symlink_to("/nowhere/gone.pem")
        (folder / "unread/ca.key").symlink_to("/proc/self/mem")  # a file that nobody can read from its start, root neither
        (folder / "behind/further").symlink_to("../dead")
        (folder / "top").symlink_to("/nowhere")
        for names in (["clean"], ["dead"], ["behind", "clean"], []):
            with self.subTest(passes=names):
                name, tasks, programs, variables = self.search(*(folder / name for name in names))
                code, text, _ = self.run_tasks(name, tasks, programs, **variables)
                self.assertEqual(code, 0, text)
        found, unread = f"that a container reads: {folder}/key/server.pem", "couldn't read everything in the folders"
        for names, said in ((["key"], [found]), (["key", "missing"], [found]), (["dead", "key"], [found]), (["unread", "key"], [found]),
                            (["clean", "missing"], [unread, f"grep: {folder}/missing: No such file or directory"]), (["top"], [unread, f"grep: {folder}/top: No such file or directory"]),
                            (["unread", "dead"], [unread, f"nobody knows whether there is one: grep: {folder}/unread/ca.key: Input/output error"])):
            with self.subTest(fails=names):
                name, tasks, programs, variables = self.search(*(folder / name for name in names))
                code, text, _ = self.run_tasks(name, tasks, programs, **variables)
                self.assertNotEqual(code, 0, text)
                for part in said:
                    self.assertIn(part, text)

    def test_a_search_that_did_not_come_to_its_end(self):
        """That must never count as "there is none". What it found before counts all the same."""
        ends = [(hang, "took longer than 10 minutes and was ended, so nobody knows") for hang in HANGS]
        ends += [(f"kill -{signal} $$", "The search for private keys broke off (it ended with ") for signal in ("SEGV", "TERM")]
        ends += [(f"exit {code}", f"broke off (it ended with {code}), so nobody knows") for code in (0, 3, 126, 127)]
        ends += [("exit 2", "so nobody knows whether there is one: it gave no reason"), ("echo /srv/certificates/key; exit 3", "that a container reads: /srv/certificates/key"),
                 ("echo /srv/certificates/key; exit 2", "that a container reads: /srv/certificates/key")]
        for program, said in ends:
            with self.subTest(program=program):
                name, tasks, programs, variables = self.search("/srv/certificates", programs={"grep": program})
                self.ends(said, name, tasks, programs, **variables)
        # The look for the links breaks off: then nothing explains what wasn't read.
        name, tasks, programs, variables = self.search("/srv/certificates", programs={"grep": "echo 'grep: /srv/certificates/x: No such file or directory' >&2; exit 2", "find": "exit 1"})
        self.ends("/srv/certificates/x: No such file or directory", name, tasks, programs, **variables)

    def test_the_mail_hub(self):
        tasks = ("Read where it listens, its firewall and its waiting mail", "Require an answer about the waiting mail")
        others = {"ss": "exit 0", "ufw": "exit 1"}
        hub = {"mail_hub_now": {"port": 25}}
        for hang in HANGS:
            with self.subTest(hang=hang):
                self.ends("gave no answer in 30 seconds to the question for its waiting mail", "validate-mail-hub.yml", tasks, {**others, "podman": hang}, **hub)
        self.ends("no such container", "validate-mail-hub.yml", tasks, {**others, "podman": "echo no such container >&2; exit 125"}, **hub)
        code, text, _ = self.run_tasks("validate-mail-hub.yml", tasks, {**others, "podman": '[[ "$*" == "exec mail-hub exim -bp" ]]'}, **hub)
        self.assertEqual(code, 0, text)


class EveryQuestionTests(unittest.TestCase):
    def test_no_validation_asks_in_a_container_without_a_limit(self):
        for path in sorted((ANSIBLE / "playbooks").glob("validate-*.yml")):
            for play in yaml.safe_load(path.read_text()):
                for word in [str(play.get("vars", {}))] + [str(task) for task in play.get("tasks") or []]:
                    if "'podman', 'exec'" in word:
                        self.assertRegex(word, r"'timeout', '--kill-after=5', '\d+', 'podman', 'exec'", path.name)


if __name__ == "__main__":
    unittest.main()
