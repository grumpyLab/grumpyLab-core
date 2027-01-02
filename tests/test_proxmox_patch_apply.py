"""Installing a tested patch set on a node (scripts/proxmox-patch-apply, scripts/patch_sets.py)."""

import contextlib
import datetime as dt
import importlib.util
from importlib.machinery import SourceFileLoader
import io
import json
import os
from pathlib import Path
import pty
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import patch_sets  # noqa: E402

sys.dont_write_bytecode = True
_loader = SourceFileLoader("proxmox_patch_apply", str(ROOT / "scripts/proxmox-patch-apply"))
APPLY = importlib.util.module_from_spec(importlib.util.spec_from_loader("proxmox_patch_apply", _loader))
_loader.exec_module(APPLY)
NOW = dt.datetime(2026, 12, 30, 12, 0, tzinfo=dt.timezone.utc)


def record(day, result="passed", production_from=None, packages=None):
    entry = {"tested_on": "testbed01", "tested_at": f"2026-12-{day:02d}T12:00Z", "result": result}
    if result == "passed":
        start = dt.datetime(2026, 12, day, 12, 0) + dt.timedelta(days=7)
        entry["production_from"] = production_from or start.strftime(patch_sets.TIME)
        entry["packages"] = packages or {"pve-manager:all": f"9.3.{day}"}
    else:
        entry["failed_step"] = "update"
    return entry


def write_records(root, *entries):
    directory = root / patch_sets.DIRECTORY
    directory.mkdir(parents=True, exist_ok=True)
    for entry in entries:
        (directory / f"{entry['tested_at'][:10]}.yaml").write_text(yaml.safe_dump(entry))


class ChoiceTests(unittest.TestCase):
    def test_the_newest_passed_set_whose_time_has_come(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_records(root, record(5), record(12), record(19, "failed"), record(26))
            # 26 passed but waits until 2027-01-02; 19 failed; so 12 (from 19th) is the one.
            self.assertEqual(patch_sets.ready(root, NOW)["tested_at"], "2026-12-12T12:00Z")
            self.assertEqual(patch_sets.ready(root, dt.datetime(2026, 12, 18, tzinfo=dt.timezone.utc))["tested_at"],
                             "2026-12-05T12:00Z")
            self.assertIsNone(patch_sets.ready(root, dt.datetime(2026, 12, 11, tzinfo=dt.timezone.utc)))

    def test_an_urgent_set_counts_from_its_own_production_from(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_records(root, record(12), record(29, production_from="2026-12-30T12:00Z"))
            self.assertEqual(patch_sets.ready(root, NOW)["tested_at"], "2026-12-29T12:00Z")


class VersionTests(unittest.TestCase):
    CASES = [("1.0", "1.0", 0), ("1.0", "1.1", -1), ("1.0~rc1", "1.0", -1), ("1:0.9", "2.0", 1),
             ("2.30-1", "2.30-1+deb13u1", -1), ("6.14.8-2", "6.14.11-1", -1), ("1.0a", "1.0", 1),
             ("1.0", "1.0+b1", -1), ("9.0.10", "9.0.9", 1), ("1.2-3", "1.2-10", -1), ("1.0-1~bpo1", "1.0-1", -1),
             ("0:1.0", "1.0", 0), ("1.0.0", "1.0", 1), ("2.4.1-pve1", "2.4.1-1", 1)]

    def test_debian_ordering(self):
        for left, right, expected in self.CASES:
            with self.subTest(left=left, right=right):
                self.assertEqual(patch_sets.compare_versions(left, right), expected)
                self.assertEqual(patch_sets.compare_versions(right, left), -expected)

    @unittest.skipUnless(shutil.which("dpkg"), "dpkg is not installed here")
    def test_the_same_order_as_dpkg(self):
        parts = ["0", "1", "2", "10", "a", "b", "~", "+", ".", "~rc", "-1", "-2", "pve"]
        rng = random.Random(108)
        for _ in range(300):
            left, right = ("1" + "".join(rng.choice(parts) for _ in range(rng.randint(1, 4))) for _ in range(2))
            if left.count("-") > 1 or right.count("-") > 1 or left.endswith("-") or right.endswith("-"):
                continue
            with self.subTest(left=left, right=right):
                expected = 0 if subprocess.run(["dpkg", "--compare-versions", left, "eq", right]).returncode == 0 \
                    else (-1 if subprocess.run(["dpkg", "--compare-versions", left, "lt", right]).returncode == 0 else 1)
                self.assertEqual(patch_sets.compare_versions(left, right), expected)


class PlanTests(unittest.TestCase):
    TESTED = {"pve-manager:all": "9.0.2", "zfs:amd64": "2.4.1-pve1", "libc6:amd64": "2.41-12",
              "same:amd64": "1.0", "old:amd64": "1.0"}
    INSTALLED = {"pve-manager:all": "9.0.1", "zfs:amd64": "2.4.0-pve1", "libc6:amd64": "2.41-11",
                 "same:amd64": "1.0", "old:amd64": "2.0", "local-only:amd64": "3"}
    # madison: pve-manager offers the tested and a newer one; libc6 only a newer one.
    MADISON = ["pve-manager | 9.0.3 | http://pve trixie/pve-no-subscription amd64 Packages",
               "pve-manager | 9.0.2 | http://pve trixie/pve-no-subscription amd64 Packages",
               "zfs | 2.4.1-pve1 | http://pve trixie/pve-no-subscription amd64 Packages",
               "libc6 | 2.41-13 | http://deb.debian.org/debian trixie/main amd64 Packages",
               "pve-manager | 9.0.2 | http://pve trixie/pve-no-subscription amd64 Sources"]

    def test_only_tested_versions_and_never_newer(self):
        plan = patch_sets.plan(self.TESTED, self.INSTALLED, patch_sets.parse_madison(self.MADISON))
        self.assertEqual(plan["install"], {"pve-manager:all": "9.0.2", "zfs:amd64": "2.4.1-pve1"})
        self.assertEqual(plan["current"], ["same:amd64"])
        self.assertEqual(plan["waiting"], ["libc6:amd64"])
        self.assertEqual(plan["newer_on_node"], ["old:amd64"])
        self.assertEqual(plan["not_in_set"], ["local-only:amd64"])
        self.assertEqual(patch_sets.install_arguments(plan["install"]),
                         ["pve-manager:all=9.0.2", "zfs:amd64=2.4.1-pve1"])

    def test_madison_by_name_and_only_binary_indexes(self):
        self.assertEqual(patch_sets.parse_madison(self.MADISON),
                         {"pve-manager": ["9.0.3", "9.0.2"], "zfs": ["2.4.1-pve1"], "libc6": ["2.41-13"]})

    def test_anything_else_the_install_changed_is_reported(self):
        before = {"a:amd64": "1", "b:amd64": "1", "gone:amd64": "1"}
        after = {"a:amd64": "2", "b:amd64": "3", "dep:amd64": "5", "tested-dep:amd64": "1"}
        tested = {"a:amd64": "2", "b:amd64": "2", "tested-dep:amd64": "1"}
        self.assertEqual(patch_sets.not_as_tested(tested, before, after),
                         ["b:amd64: 1 -> 3, the set has 2", "dep:amd64: new -> 5, the set has none", "gone:amd64: removed"])


class CommandTests(unittest.TestCase):
    INSTALLED = ["ii  pve-manager:all 9.0.1", "ii  zfs:amd64 2.4.1-pve1"]
    MADISON = ["pve-manager | 9.0.2 | http://pve trixie/pve-no-subscription amd64 Packages"]

    def run_apply(self, *argv, records=None, read_ok=True, after=None, apply_rc=0, answer=True, confirm=None):
        calls, output, self.asked = [], [], []
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "grumpylab-config.yaml").write_text("example: false\n")
            write_records(root, *(records if records is not None else
                                  [record(12, packages={"pve-manager:all": "9.0.2", "zfs:amd64": "2.4.1-pve1"})]))

            def runner(command):
                calls.append(command)
                variables = json.loads(Path(command[command.index("-e") + 1][1:]).read_text())
                calls[-1] = (command, variables)
                if "read-proxmox-packages.yml" in command[3]:
                    if read_ok:
                        Path(variables["proxmox_patch_out"]).write_text(
                            json.dumps({"node": "node03", "installed": self.INSTALLED, "madison": self.MADISON}))
                    return 0 if read_ok else 2
                Path(variables["proxmox_patch_out"]).write_text(json.dumps(
                    {"node": "node03", "installed": after if after is not None else
                     ["ii  pve-manager:all 9.0.2", "ii  zfs:amd64 2.4.1-pve1"]}))
                return apply_rc

            def ask(node):
                self.asked.append(node)
                return answer

            with mock.patch.object(APPLY, "require_core_commit") as self.core_asked:  # its own tests: test_core_commit.py
                code = APPLY.main(list(argv), runner=runner, root=root, now=lambda: NOW, out=output.append, ask=confirm or ask)
        return code, calls, "\n".join(output)

    def test_only_an_installation_on_a_real_node_asks_for_the_tested_core(self):
        for argv, times in ((["node03"], 1), (["node03", "--check"], 0), (["--sandbox"], 0)):
            with self.subTest(argv=argv):
                self.run_apply(*argv)
                self.assertEqual(self.core_asked.call_count, times)

    def test_check_reads_and_installs_nothing(self):
        code, calls, output = self.run_apply("node03", "--check")
        self.assertEqual(code, 0)
        [(command, variables)] = calls
        self.assertIn("read-proxmox-packages.yml", command[3])
        self.assertEqual(command[command.index("--limit") + 1], "node03")
        self.assertIn("StrictHostKeyChecking=yes", command[command.index("--ssh-common-args") + 1])
        self.assertEqual(variables["proxmox_patch_names"], ["pve-manager", "zfs"])
        self.assertFalse(variables["proxmox_patch_sandbox"])
        self.assertIn("pve-manager:all = 9.0.2", output)
        self.assertIn("nothing was installed", output)

    def test_apply_installs_exactly_the_tested_versions(self):
        code, calls, output = self.run_apply("node03")
        self.assertEqual(code, 0, output)
        (_, _), (command, variables) = calls
        self.assertIn("apply-proxmox-patches.yml", command[3])
        self.assertEqual(variables["proxmox_patch_install"], ["pve-manager:all=9.0.2"])
        self.assertIn("Next: reboot node03", output)
        self.assertEqual(self.asked, ["node03"])

    def test_a_real_node_needs_its_name_at_the_terminal(self):
        code, calls, output = self.run_apply("node03", answer=False)
        self.assertEqual((code, len(calls)), (1, 1))
        self.assertIn("not confirmed at the terminal; nothing was installed", output)
        with mock.patch("builtins.open", side_effect=OSError("no terminal")):
            self.assertFalse(APPLY.confirm("node03"))
        # At a terminal of its own: the install, here a stand-in, is the second call, and only the exact name gets there.
        for typed, reached in (("node03", 2), ("", 1), ("node02", 1), ("node03 ", 1), ("NODE03", 1), ("y", 1)):
            with self.subTest(typed=typed):
                child, terminal = pty.fork()
                if not child:
                    try:
                        os._exit(len(self.run_apply("node03", confirm=APPLY.confirm)[1]))
                    finally:
                        os._exit(99)
                os.write(terminal, f"{typed}\n".encode())
                said = b""
                with contextlib.suppress(OSError):  # the end of a terminal
                    while part := os.read(terminal, 1000):
                        said += part
                os.close(terminal)
                self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]), reached)
                self.assertIn(b"install these versions on node03? Type its name", said)

    def test_only_the_sandbox_host_gets_the_sandboxs_login_and_key(self):
        name = "AGENT_RW_SSH_PRIVATE_KEY_FILE"
        for argv, node, login, key in ((["--sandbox"], None, "agent-rw", "/made-up/key"), (["node03"], "node03", None, None)):
            for _, variables in self.run_apply(*argv)[1]:
                self.assertEqual(variables.get("sandbox_connect_user"), login)
            with mock.patch.object(APPLY, "sandbox_key", return_value={name: "/made-up/key"}), mock.patch.dict(os.environ), \
                 mock.patch.object(APPLY.subprocess, "run") as started, contextlib.redirect_stdout(io.StringIO()):
                os.environ.pop(name, None)
                APPLY.run(APPLY.playbook("read-proxmox-packages.yml", node, Path("read.json"), Path("known_hosts")))
            env = started.call_args.kwargs["env"]
            self.assertEqual((env.get(name), env["ANSIBLE_CONFIG"]), (key, str(ROOT / "orchestration/ansible/ansible.cfg")))

    def test_check_and_the_sandbox_never_ask(self):
        self.run_apply("node03", "--check")
        self.assertEqual(self.asked, [])
        code, calls, _ = self.run_apply("--sandbox")
        self.assertEqual((code, len(calls), self.asked), (0, 2, []))

    def test_a_node_that_differs_afterwards_fails(self):
        code, _, output = self.run_apply("node03", after=["ii  pve-manager:all 9.0.3", "ii  zfs:amd64 2.4.1-pve1"])
        self.assertEqual(code, 1)
        self.assertIn("not as tested: pve-manager:all: 9.0.1 -> 9.0.3, the set has 9.0.2", output)
        self.assertIn("don't go on to the next node", output)

    def test_a_failed_install_fails_even_if_the_versions_match(self):
        code, _, _ = self.run_apply("node03", apply_rc=2)
        self.assertEqual(code, 1)

    def test_no_ready_set_or_no_read_touches_nothing(self):
        code, calls, output = self.run_apply("node03", records=[record(29)])
        self.assertEqual((code, calls), (1, []))
        self.assertIn("nothing to do", output)
        code, calls, output = self.run_apply("node03", read_ok=False)
        self.assertEqual((code, len(calls)), (1, 1))
        self.assertIn("nothing was installed", output)

    def test_the_sandbox_host_instead_of_a_node(self):
        code, calls, _ = self.run_apply("--sandbox", "--check")
        self.assertEqual(code, 0)
        [(command, variables)] = calls
        self.assertEqual((variables["proxmox_patch_sandbox"], variables["sandbox_connect_user"]), (True, "agent-rw"))
        self.assertNotIn("--limit", command)

    def test_one_node_or_the_sandbox(self):
        for argv in ((), ("node03", "--sandbox")):
            with self.subTest(argv=argv), self.assertRaises(SystemExit), \
                 contextlib.redirect_stderr(io.StringIO()):
                self.run_apply(*argv)

    def test_the_playbooks_patch_one_node_with_exact_versions(self):
        for name in ("read-proxmox-packages.yml", "apply-proxmox-patches.yml"):
            plays = yaml.safe_load((ROOT / APPLY.PLAYBOOKS / name).read_text())
            text = (ROOT / APPLY.PLAYBOOKS / name).read_text()
            self.assertIn("ansible_play_hosts_all | length == 1", text, name)
            self.assertNotIn("upgrade", text.replace("unattended", ""), name)
        apply = (ROOT / APPLY.PLAYBOOKS / "apply-proxmox-patches.yml").read_text()
        self.assertIn("'--no-remove'", apply)
        self.assertNotIn("'--allow-downgrades'", apply)
        self.assertTrue(plays[1]["hosts"].endswith("else 'proxmox' }}"))
