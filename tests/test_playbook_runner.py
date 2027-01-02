"""The automation hosts' runner: its image has the toolbox's Ansible, and run-playbook refuses what isn't sure
(orchestration/ansible/roles/playbook_runner)."""

import contextlib
import fcntl
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[1]
TOOLBOX = ROOT / "services/containers/bootstrap/podman-compose"
RUNNER = ROOT / "services/containers/playbook-runner/Containerfile"
COMMAND = ROOT / "orchestration/ansible/roles/playbook_runner/files/run-playbook"


def load():
    loader = importlib.machinery.SourceFileLoader("run_playbook", str(COMMAND))
    spec = importlib.util.spec_from_loader("run_playbook", loader)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.object(sys, "dont_write_bytecode", True):
        loader.exec_module(module)
    return module


def lines(path):
    found = [line.split("#", 1)[0].strip() for line in path.read_text().splitlines()]
    return [line for line in found if line]


class OneListOfVersions(unittest.TestCase):
    def test_the_toolbox_and_the_runner_install_the_same_list(self):
        self.assertIn("-r ansible-requirements.txt", lines(TOOLBOX / "requirements.txt"))
        for containerfile in (TOOLBOX / "Containerfile", RUNNER):
            self.assertIn("COPY ansible-requirements.txt /tmp/ansible-requirements.txt", containerfile.read_text(), containerfile)

    def test_every_package_in_it_has_one_exact_version(self):
        pinned = lines(TOOLBOX / "ansible-requirements.txt")
        for line in pinned:
            self.assertRegex(line, r"^[A-Za-z0-9_.-]+==[0-9][0-9.]*$")
        names = [line.split("==")[0].lower() for line in pinned]
        self.assertEqual(len(names), len(set(names)))
        self.assertLessEqual({"ansible", "ansible-core"}, set(names))

    def test_the_toolbox_names_none_of_them_with_another_version(self):
        pinned = {line.split("==")[0].lower() for line in lines(TOOLBOX / "ansible-requirements.txt")}
        others = {re.split(r"[<>=!~ \[]", line)[0].lower(): line for line in lines(TOOLBOX / "requirements.txt")}
        for name in pinned & set(others):
            self.assertNotIn("==", others[name])

    def test_both_images_start_from_the_same_base(self):
        # With the line above it, which tells make pinned-images why this Python stays.
        base = [re.search(r"^# stays: .+\nFROM \S+", path.read_text(), re.M).group(0) for path in (TOOLBOX / "Containerfile", RUNNER)]
        self.assertEqual(base[0], base[1])

    def test_the_runner_takes_nothing_that_is_not_in_the_list(self):
        recipe = RUNNER.read_text()
        self.assertIn("--no-deps", recipe)
        self.assertIn("pip check", recipe)
        self.assertEqual(re.findall(r"^COPY (\S+)", recipe, re.M), ["ansible-requirements.txt", "--from=collections"])
        # Git is only in the stage that fetches the collections, and the last one doesn't start from it.
        self.assertEqual(re.findall(r"^FROM (\S+)", recipe, re.M)[1:], ["ansible", "ansible"])
        self.assertNotRegex(recipe[recipe.rindex("\nFROM "):], r"\bgit\b")
        for other in ("curl", "terraform", "bws", "https://"):
            self.assertNotIn(other, recipe)


class RunPlaybook(unittest.TestCase):
    """The command on the host, with its folders in a temporary one and a fake podman."""

    def setUp(self):
        self.module = load()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        for name, value in {"STATE": self.tmp, "CORE": self.tmp / "core", "CONFIG": self.tmp / "config", "KEY": self.tmp / "key",
                            "LOGS": self.tmp / "logs", "LOCK": self.tmp / "lock"}.items():
            patch = mock.patch.object(self.module, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        root = mock.patch.object(self.module.os, "geteuid", return_value=0)
        root.start()
        self.addCleanup(root.stop)

        core, config = self.tmp / "core", self.tmp / "config"
        (self.tmp / "logs").mkdir()
        converging = mock.patch.multiple(self.module, CONVERGING=self.tmp / "converging", REBUILDING=self.tmp / "rebuild-lock", REBUILD_WAITS=0, LOCK_WAITS=5)
        converging.start()
        self.addCleanup(converging.stop)
        for relative in (self.module.CONTAINERFILE, self.module.VERSIONS, f"{self.module.PLAYBOOKS}/converge-base.yml"):
            (core / relative).parent.mkdir(parents=True, exist_ok=True)
            (core / relative).write_text("text\n")
        self.git(core, "init", "--quiet")
        self.commit(core)
        (config / self.module.KNOWN_HOSTS).parent.mkdir(parents=True)
        (config / self.module.KNOWN_HOSTS).write_text("host ssh-ed25519 AAAA\n")
        (config / "core.ref").write_text(self.git(core, "rev-parse", "HEAD"))
        (self.tmp / "key").write_text("a key\n")
        (self.tmp / "key").chmod(0o600)

        # The key's owner is whoever runs the test, which stands for root.
        real = Path.lstat

        def as_root(path):
            found = real(path)
            return os.stat_result((*found[:4], 0, *found[5:])) if path == self.tmp / "key" else found
        owner = mock.patch.object(Path, "lstat", as_root)
        owner.start()
        self.addCleanup(owner.stop)

        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        self.podman(bin_dir / "podman", "echo ran; exit 0")
        path = mock.patch.dict(os.environ, {"PATH": f"{bin_dir}:{os.environ['PATH']}"})
        path.start()
        self.addCleanup(path.stop)

    def podman(self, path, run, image="exit 0", container="exit 1", build="echo building"):
        """container: exit 1 is podman's word for "there is none"."""
        path.write_text(f'#!/bin/bash\nprintf "%s\\n" "$@" > {self.tmp}/argv.$1\necho "$*" >> {self.tmp}/calls\n'
                        f'case "$1" in image) {image} ;; container) {container} ;; run) {run} ;; build) {build} ;; esac\n')
        path.chmod(0o755)

    def git(self, folder, *argv):
        env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
        return subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.net", *argv],
                              check=True, capture_output=True, text=True, env=env).stdout

    def commit(self, folder):
        self.git(folder, "add", "--all")
        self.git(folder, "commit", "--quiet", "--message=x")

    def run_command(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        saved = {number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    code = self.module.main(list(argv))
                except SystemExit as exc:
                    code = exc.code
        finally:
            for number, handler in saved.items():
                signal.signal(number, handler)
        return code, out.getvalue(), err.getvalue()

    def calls(self):
        path = self.tmp / "calls"
        return path.read_text().splitlines() if path.exists() else []

    def started(self):
        path = self.tmp / "argv.run"
        return path.read_text().splitlines() if path.exists() else None

    def refused(self, *argv, because):
        code, out, err = self.run_command(*argv)
        self.assertEqual((code, self.started()), (64, None), out + err)
        self.assertRegex(err, because)

    def test_a_run_is_a_preview_unless_told_otherwise(self):
        code, out, _ = self.run_command("converge-base")
        self.assertEqual(code, 0)
        self.assertLessEqual({"--check", "--diff"}, set(self.started()))
        self.assertIn("converge-base.yml, preview,", out)

        code, out, _ = self.run_command("converge-base.yml", "--limit", "app01", "--apply")
        self.assertEqual(code, 0)
        self.assertNotIn("--check", self.started())
        self.assertIn("--limit=app01", self.started())
        self.assertIn("converge-base.yml, APPLY, hosts: app01,", out)

    def test_host_keys_are_checked_against_the_pinned_ones_only(self):
        self.run_command("converge-base")
        argv = self.started()
        self.assertIn("--env=ANSIBLE_HOST_KEY_CHECKING=True", argv)
        ssh = next(value for value in argv if value.startswith("--ssh-common-args="))
        for option in ("StrictHostKeyChecking=yes", "UserKnownHostsFile=/workspace/config/metadata/config/private/ssh/known_hosts",
                       "GlobalKnownHostsFile=/dev/null"):
            self.assertIn(f"-o {option}", ssh)

    def test_the_container_gets_everything_read_only_and_no_secret(self):
        with mock.patch.dict(os.environ, {"SOME_TOKEN": "secret-value"}):
            self.run_command("converge-base")
        argv = self.started()
        volumes = [value for value in argv if value.startswith("--volume=")]
        self.assertEqual(len(volumes), 3)
        self.assertTrue(all(value.endswith(":ro") for value in volumes), volumes)
        self.assertLessEqual({"--read-only", "--cap-drop=all", "--security-opt=no-new-privileges", "--pull=never"}, set(argv))
        self.assertNotIn("SOME_TOKEN", " ".join(argv))

    def test_the_exit_code_is_ansibles_and_the_output_is_kept(self):
        self.podman(self.tmp / "bin/podman", "echo out; echo problem >&2; exit 4")
        code, out, _ = self.run_command("converge-base", "--show")
        self.assertEqual(code, 4)
        log = next((self.tmp / "logs").iterdir())
        self.assertEqual(log.stat().st_mode & 0o777, 0o600)
        self.assertEqual(log.read_text(), out)
        for text in ("out\n", "problem\n", "exit code 4"):
            self.assertIn(text, out)

    def test_without_a_terminal_the_output_is_only_in_roots_log(self):
        """A preview can show what a file holds, and a timer's output goes to the journal."""
        self.podman(self.tmp / "bin/podman", "echo what a file holds; exit 0")
        code, out, _ = self.run_command("converge-base")
        self.assertEqual((code, out.count("\n")), (0, 2), out)
        self.assertNotIn("what a file holds", out)
        self.assertIn("what a file holds", next((self.tmp / "logs").iterdir()).read_text())
        self.assertIn("--log-driver=none", self.started())  # or podman itself writes it to the journal
        with mock.patch.object(self.module, "watched", return_value=True):
            self.assertIn("what a file holds", self.run_command("converge-base")[1])

    def test_a_wrong_name_is_refused(self):
        self.refused("converge-bas", because="there is no playbook converge-bas.yml")
        for name in ("../secrets", "vars/own-connections.yml", "/etc/x.yml", "converge-base.yml.bak", "-x"):
            code, _, _ = self.run_command("--", name)
            self.assertEqual((code, self.started()), (64, None), name)

    def test_the_commands_own_refusals_never_look_like_ansibles(self):
        for argv in ((), ("--unknown",), ("--prepare", "converge-base"), ("--prepare", "--apply")):
            self.refused(*argv, because="usage")

    def test_no_option_can_be_shortened(self):
        for short in ("--a", "--app", "--appl", "--lim=app01", "--prep"):
            self.refused("converge-base", short, because="usage")

    def test_the_lock_is_where_only_root_gets_in(self):
        """Read from the file itself: in the tests every path is another."""
        fresh = load()
        self.assertEqual(fresh.LOCK, Path("/var/lib/playbook-runner/lock"))
        role = COMMAND.parents[1] / "tasks"
        self.assertIn(f"argv: [flock, --nonblock, {fresh.LOCK}, \"true\"]", (role / "checkouts.yml").read_text())
        self.assertEqual({fresh.CONVERGING.parent, fresh.REBUILDING.parent}, {fresh.LOCK.parent})
        folders = next(task for task in yaml.safe_load((role / "main.yml").read_text()) if task["name"] == "Create the runner's folders")
        modes = {item["path"]: item["mode"] for item in folders["loop"]}
        self.assertEqual((modes[str(fresh.LOCK.parent)], folders["ansible.builtin.file"]["owner"]), ("0700", "root"))
        # What its container gets is where the layout has a container's files, closed to all but root.
        place = "{{ playbook_runner_local }}/playbook-runner"
        self.assertEqual([modes[f"{place}/{part}"] for part in ("config", "secrets")], ["0700", "0700"])
        self.assertEqual([str(path).replace("@LOCAL@", "{{ playbook_runner_local }}") for path in (fresh.CORE, fresh.CONFIG, fresh.KEY)],
                         [f"{place}/config/core", f"{place}/config/config", f"{place}/secrets/key"])

    def test_the_role_stops_for_the_move_after_its_folders_and_before_a_key(self):
        names = [task["name"] for task in yaml.safe_load((COMMAND.parents[1] / "tasks/main.yml").read_text())]
        order = [names.index(name) for name in ("Look whether it is the one that this host had", "Install Git", "Create the runner's folders", "Stop while its files are in the place from before the pod layout",
                                                "Install the command", "Make the host's key, or keep the one it has")]
        self.assertEqual(order, sorted(order))

    @unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-playbook is needed")
    def test_another_base_folder_is_refused_while_the_runners_files_are_in_the_first(self):
        """The role's own tasks, in a run and in a preview, on folders of the test."""
        tasks = COMMAND.parents[1] / "tasks"
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        first, other, remembers = root / "pods", root / "own", root / "playbook-runner.json"
        (root / "tasks.yml").write_text((tasks / "base-folder.yml").read_text().replace("/etc/grumpylab/pod-moves/playbook-runner.json", str(remembers)))
        (root / "play.yml").write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "tasks": [
            {"ansible.builtin.include_tasks": "tasks.yml"}, {"ansible.builtin.debug": {"msg": "A KEY WOULD BE MADE"}}]}]))

        def play(folder, *more):
            done = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", "-e", f"playbook_runner_local={folder}", *more, str(root / "play.yml")],
                                  capture_output=True, text=True, check=False)
            return done.returncode, " ".join((done.stdout + done.stderr).split())
        self.assertIn("A KEY WOULD BE MADE", play(other)[1])  # a new host
        remembers.write_text(json.dumps({"host": "runner01", "folders": {"local": str(first)}, "services": {}, "moves": {}}))
        for part in ("config", "secrets"):
            (first / "playbook-runner" / part).mkdir(parents=True)
        self.assertIn("A KEY WOULD BE MADE", play(other)[1])  # nothing is in it
        for file in ("secrets/key", "config/core"):
            (first / "playbook-runner" / file).write_text("invented")
            for more in ((), ("--check",)):
                with self.subTest(file=file, more=more):
                    code, said = play(other, *more)
                    self.assertNotEqual(code, 0)
                    self.assertIn(f"This host has {first} for the runner's files, and podman_pod_folders names {other} for local now", said)
                    self.assertIn(f"Set it back to {first}", said)
                    self.assertNotIn("A KEY WOULD BE MADE", said)
            self.assertIn("A KEY WOULD BE MADE", play(first)[1])
            (first / "playbook-runner" / file).unlink()

    def test_a_preview_on_a_new_host_skips_what_needs_git_or_the_folder(self):
        """It only pretends to make both, and then can't open the lock: that would look like a run going on."""
        tasks = yaml.safe_load((COMMAND.parents[1] / "tasks/main.yml").read_text())
        say, do = (next(task for task in tasks if task["name"] == name) for name in (
            "Say what a preview on a new host can't show", "Set up the checkouts and the image"))
        env = jinja2.Environment(undefined=jinja2.StrictUndefined)
        env.tests["changed"] = lambda result: result["changed"]
        for preview, git_new, folder, skipped, reason in (
                (True, True, False, True, "Git is not installed yet"), (True, False, False, True, "no folder here yet"),
                (True, False, True, False, None), (False, True, True, False, None), (False, False, True, False, None)):
            values = {"ansible_check_mode": preview, "playbook_runner_git": {"changed": git_new}, "playbook_runner_folder": {"stat": {"exists": folder}},
                      "playbook_runner_config_repository": "https://github.com/example-lab/lab-config.git", "playbook_runner_app_key": {"stat": {"exists": True}}}
            with self.subTest(preview=preview, git_new=git_new, folder=folder):
                self.assertEqual(env.compile_expression(say["when"])(**values), skipped)
                self.assertEqual(env.compile_expression(do["when"])(**values), not skipped)
                self.assertFalse(env.compile_expression(do["when"])(**{**values, "playbook_runner_app_key": {"stat": {"exists": False}}}))
                if reason:
                    self.assertIn(reason, env.from_string(say["ansible.builtin.debug"]["msg"]).render(**values))

    def test_an_empty_limit_is_refused(self):
        self.refused("converge-base", "--limit", "", because="every host")

    def test_another_core_than_core_ref_is_refused(self):
        (self.tmp / "core/new").write_text("x")
        self.commit(self.tmp / "core")
        self.refused("converge-base", because="converge this host again")
        (self.tmp / "config/core.ref").write_text("main\n")
        self.refused("converge-base", because="not a full commit")

    def test_an_edited_checkout_is_refused(self):
        (self.tmp / "core" / self.module.PLAYBOOKS / "converge-base.yml").write_text("changed\n")
        self.refused("converge-base", because="changes of its own")

    def test_a_file_that_git_ignores_counts_as_an_edit(self):
        """Ansible looks into the core's collections folder first, and Git ignores it."""
        core = self.tmp / "core"
        (core / ".gitignore").write_text("orchestration/ansible/collections/\n")
        self.commit(core)
        (self.tmp / "config/core.ref").write_text(self.git(core, "rev-parse", "HEAD"))
        self.assertEqual(self.run_command("converge-base")[0], 0)
        (self.tmp / "argv.run").unlink()
        planted = core / "orchestration/ansible/collections/ansible_collections/x/y.py"
        planted.parent.mkdir(parents=True)
        planted.write_text("x")
        self.refused("converge-base", because="changes of its own")

    def test_an_edited_configuration_is_refused_too(self):
        self.git(self.tmp / "config", "init", "--quiet")
        self.commit(self.tmp / "config")
        self.assertEqual(self.run_command("converge-base")[0], 0)
        (self.tmp / "argv.run").unlink()
        (self.tmp / "config/extra").write_text("x")
        self.refused("converge-base", because="the configuration's checkout")

    def test_a_missing_or_open_key_is_refused(self):
        (self.tmp / "key").chmod(0o640)
        self.refused("converge-base", because="only root can read")
        (self.tmp / "key").unlink()
        self.refused("converge-base", because="there is no key")

    def test_missing_pins_are_refused(self):
        (self.tmp / "config" / self.module.KNOWN_HOSTS).write_text("")
        self.refused("converge-base", because="pinned SSH host keys are missing or empty")

    def test_a_missing_image_is_refused_and_prepare_builds_it(self):
        self.podman(self.tmp / "bin/podman", "exit 0", image='[ "$2" = exists ] && exit 1; echo localhost/playbook-runner:old')
        self.refused("converge-base", because="isn't built")
        code, out, _ = self.run_command("--prepare")
        self.assertEqual(code, 0)
        self.assertIn("built localhost/playbook-runner:", out)
        self.assertIn("image rm localhost/playbook-runner:old", self.calls())

    def test_the_image_changes_with_its_recipe_and_its_versions(self):
        before = self.module.image()
        (self.tmp / "core" / self.module.VERSIONS).write_text("other\n")
        self.assertNotEqual(before, self.module.image())

    ENTRY = "  - name: https://example.net/x.git\n    type: git\n    version: " + "a" * 40 + "\n"

    def test_a_collection_comes_at_a_full_commit_or_the_image_isnt_built(self):
        listed = self.tmp / "config" / self.module.COLLECTIONS
        plain, ours = self.module.image(), "# Why.\n---\ncollections:\n" + self.ENTRY
        others = {
            "a branch": ours.replace("a" * 40, "main"), "a short commit": ours.replace("a" * 40, "d616066"), "no version": ours[:ours.rindex("    version")],
            "nothing": "", "no entry": "collections:\n", "an empty list": "collections: []\n",
            "a second entry on one line": ours + "  - {name: https://example.net/y.git, type: git, version: main}\n",
            "a branch in the address": ours + "  - name: https://example.net/y.git,main\n    type: git\n    version: " + "b" * 40 + "\n",
            "a plain address": ours + "  - https://example.net/y.git,main\n", "a source only": ours + "  - source: https://example.net/y.git\n",
            "quoted keys": ours + '  - "name": https://example.net/y.git\n    "type": git\n    "version": main\n',
            "the version twice": ours + "    version: main\n", "another key": ours + "    signatures: []\n", "another type": ours.replace("type: git", "type: galaxy"),
            "a second list": ours + "roles:\n" + self.ENTRY, "a second document": ours + "---\n" + ours, "a tab": ours.replace("    type", "\ttype"),
            "a hidden line end": ours + "  # x\u2028  - https://example.net/y.git,main\n", "a carriage return": ours + "  # x\r  - https://example.net/y.git,main\n",
            "an alias": ours.replace("a" * 40, "*a"), "a commit in quotation marks": ours.replace("a" * 40, f"'{'a' * 40}'"),
        }
        for name, text in others.items():
            with self.subTest(name):
                listed.write_text(text, newline="")
                self.refused("converge-base", because="each entry must be|control character")
                self.assertEqual(self.run_command("--prepare")[0], 64)
        listed.write_text(ours.replace("a" * 40, "a" * 40 + "  # v1") + "\n  # and another\n" + self.ENTRY)
        first = self.module.image()
        listed.write_text(ours.replace("a" * 40, "b" * 40))
        self.assertEqual(len({plain, first, self.module.image()}), 3)
        self.podman(self.tmp / "bin/podman", "exit 0", image='[ "$2" = exists ] && exit 1; exit 0')
        self.assertEqual(self.run_command("--prepare")[0], 0)
        self.assertIn(f"--volume={listed}:/tmp/collections.yaml:ro", (self.tmp / "argv.build").read_text())

    def test_what_a_power_cut_left_is_removed(self):
        for state in ("exited", "created", "stopped"):
            self.podman(self.tmp / "bin/podman", "exit 0", container=f'[ "$2" = inspect ] && echo {state}; exit 0')
            self.assertEqual(self.run_command("converge-base")[0], 0, state)
            self.assertIn("container rm playbook-runner", self.calls())
            (self.tmp / "calls").unlink()

    def test_a_container_that_still_runs_is_never_removed(self):
        """Its command was killed, so nobody holds the lock."""
        for state in ("running", "paused", "removing", "anything new"):
            self.podman(self.tmp / "bin/podman", "exit 0", container=f'[ "$2" = inspect ] && echo {state}; exit 0')
            self.refused("converge-base", because="of an earlier run is still there")
            self.assertEqual(self.run_command("--hold")[0], 64)
            self.assertFalse((self.tmp / "converging").exists())
        self.assertFalse([call for call in self.calls() if call.startswith("container rm")])

    def test_no_run_starts_between_hold_and_release(self):
        self.assertEqual(self.run_command("--hold")[0], 0)
        self.refused("converge-base", because="a converge of this host is going on, or one broke off")
        self.assertEqual(self.run_command("--prepare")[0], 0)  # the converge itself
        self.assertEqual(self.run_command("--hold")[0], 0)     # the next converge, after one that broke off
        self.assertEqual(self.run_command("--release")[0], 0)
        self.assertEqual(self.run_command("converge-base")[0], 0)

    def test_a_converge_waits_for_no_run(self):
        with open(self.tmp / "lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.run_command("--hold")[0], 64)

    def test_the_role_holds_before_it_changes_a_checkout_and_releases_last(self):
        tasks = yaml.safe_load((COMMAND.parents[1] / "tasks/checkouts.yml").read_text())
        first = next(task["block"][0] for task in tasks if "block" in task)
        self.assertEqual([task["ansible.builtin.command"]["argv"][1] for task in (first, tasks[-1])], ["--hold", "--release"])

    def test_a_rebuild_takes_the_images_place_only_when_it_is_built(self):
        name = self.module.image()
        code, out, _ = self.run_command("--rebuild")
        self.assertEqual(code, 0, out)
        calls = self.calls()
        built = next(call for call in calls if call.startswith("build "))
        self.assertIn("--pull=always --no-cache --tag localhost/playbook-runner:rebuild", built)
        self.assertLess(calls.index(built), calls.index(f"image tag localhost/playbook-runner:rebuild {name}"))
        (self.tmp / "calls").unlink()
        self.podman(self.tmp / "bin/podman", "exit 0", build="exit 1")
        code, _, err = self.run_command("--rebuild")
        self.assertEqual(code, 1)
        self.assertIn(f"{name} stays as it is", err)
        self.assertFalse([call for call in self.calls() if call.startswith(("image tag", "image rm", "image prune"))])

    def test_a_rebuild_never_changes_the_image_under_a_run(self):
        self.podman(self.tmp / "bin/podman", "exit 0", build=f"touch {self.tmp}/converging")
        code, _, err = self.run_command("--rebuild")
        self.assertEqual(code, 64)
        self.assertIn("built but not taken into use", err)
        self.assertFalse([call for call in self.calls() if call.startswith("image tag")])

    def test_a_converge_leaves_a_waiting_rebuild_its_image(self):
        with open(self.tmp / "rebuild-lock", "w") as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            self.podman(self.tmp / "bin/podman", "exit 0", image='[ "$2" = exists ] && exit 1; echo localhost/playbook-runner:rebuild; echo localhost/playbook-runner:old')
            self.assertEqual(self.run_command("--prepare")[0], 0)
        self.assertIn("image rm localhost/playbook-runner:old", self.calls())
        self.assertFalse([call for call in self.calls() if call.endswith("rm localhost/playbook-runner:rebuild") or call.startswith("image prune")])

    def test_a_rebuild_ends_well_when_a_converge_has_built_another_image(self):
        # The converge comes during the build, and the rebuild's own image is already gone.
        versions = self.tmp / "core" / self.module.VERSIONS
        self.podman(self.tmp / "bin/podman", "exit 0", build=f"echo other > {versions}", image='[ "$2" = rm ] && exit 1; exit 0')
        code, out, err = self.run_command("--rebuild")
        self.assertEqual(code, 0, err)
        self.assertIn("isn't used", out)

    def test_a_rebuild_doesnt_take_an_error_for_a_run(self):
        self.podman(self.tmp / "bin/podman", "exit 0", image='[ "$2" = tag ] && { echo no space >&2; exit 125; }; exit 0')
        with mock.patch.object(self.module, "REBUILD_WAITS", 60):
            started = time.monotonic()
            code, _, err = self.run_command("--rebuild")
        self.assertEqual(code, 64)
        self.assertIn("no space", err)
        self.assertLess(time.monotonic() - started, 5)

    def test_a_rebuild_that_starts_during_a_run_waits(self):
        with open(self.tmp / "lock", "w") as lock, mock.patch.multiple(self.module, REBUILD_WAITS=20, REBUILD_LOOKS=0.2):
            fcntl.flock(lock, fcntl.LOCK_EX)
            free = threading.Timer(1, fcntl.flock, (lock, fcntl.LOCK_UN))
            free.start()
            self.assertEqual(self.run_command("--rebuild")[0], 0)
            free.join()

    def test_a_run_waits_for_the_seconds_that_a_rebuild_holds_the_lock(self):
        with open(self.tmp / "rebuild-lock", "w") as other, open(self.tmp / "lock", "w") as lock:
            fcntl.flock(other, fcntl.LOCK_EX)
            fcntl.flock(lock, fcntl.LOCK_EX)
            free = threading.Timer(1, fcntl.flock, (lock, fcntl.LOCK_UN))
            free.start()
            self.assertEqual(self.run_command("converge-base")[0], 0)
            free.join()

    def test_a_run_says_when_the_rebuild_has_failed_for_long(self):
        for days, warned in ((13, False), (15, True)):
            made = int(time.time()) - days * 86400 - 60
            self.podman(self.tmp / "bin/podman", "exit 0", image=f'[ "$2" = inspect ] && echo {made}; exit 0')
            code, out, _ = self.run_command("converge-base")
            self.assertEqual((code, f"the image is {days} days old" in out), (0, warned))

    def test_one_run_at_a_time(self):
        with open(self.tmp / "lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.refused("converge-base", because="another run is going on")

    def test_a_host_that_was_never_converged_says_so(self):
        with mock.patch.object(self.module, "LOCK", self.tmp / "nothing/lock"):
            self.refused("converge-base", because="converge this host first")

    def test_only_root_runs_it(self):
        with mock.patch.object(self.module.os, "geteuid", return_value=1000):
            self.refused("converge-base", because="sudo")

    def test_a_signal_reaches_the_container(self):
        # exec: the signal goes to podman itself, which passes it on.
        self.podman(self.tmp / "bin/podman", "exec python3 -c 'import signal, sys, time; "
                    "signal.signal(signal.SIGTERM, lambda *_: sys.exit(7)); print(1, flush=True); time.sleep(30)'")

        def stop():
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                logs = list((self.tmp / "logs").iterdir())
                if logs and "\n1\n" in logs[0].read_text():
                    os.kill(os.getpid(), signal.SIGTERM)
                    return
                time.sleep(0.05)
        thread = threading.Thread(target=stop)
        thread.start()
        code, _, _ = self.run_command("converge-base")
        thread.join()
        self.assertEqual(code, 7)
