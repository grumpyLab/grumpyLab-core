import importlib.machinery
import importlib.util
import contextlib
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from proxmox_config import Config  # noqa: E402
from sandbox_converge import ConvergeError, plan_converge  # noqa: E402
from sandbox_exec import interpreter, plan_exec, plan_pull, plan_push, run_guest  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
# The tests' own invented configuration (tests/config), never this installation's.
CONFIG = ROOT / "tests/config"
loader = importlib.machinery.SourceFileLoader("sandbox_cli", str(ROOT / "scripts/sandbox"))
spec = importlib.util.spec_from_loader("sandbox_cli", loader)
sandbox_cli = importlib.util.module_from_spec(spec)
loader.exec_module(sandbox_cli)

SSH_CONFIG = """Host sbx-web
  HostName 10.200.0.101
  User agent
  ProxyCommand ssh -W %h:%p somewhere-else
  ForwardAgent yes
  LocalForward 8080 127.0.0.1:80

Host sbx-escaped
  HostName 192.0.2.21

Host sbx-gateway
  HostName 10.200.0.1

Host sbx-named
  HostName hv01

Host hv01
  HostName 10.10.0.102

Host sbx-far
  HostName 198.18.0.2
  ProxyJump sbx-web

Host sbx-astray
  HostName 198.18.0.3
  ProxyJump hv01
"""


import configuration  # noqa: E402  (the configuration the tests are given)

# The targets here reach live systems: run them on a live copy, with fakes only.
_LIVE = contextlib.ExitStack()


def setUpModule():
    configuration.live_copy(_LIVE, fakes={"ssh": configuration.ssh_print_only()})


def tearDownModule():
    _LIVE.close()


class Result:
    def __init__(self, returncode):
        self.returncode = returncode


class SandboxExecTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        (self.root / "grumpylab-config.yaml").write_text("example: false\n")  # a real configuration tree
        self.config = Config(ROOT, CONFIG)
        inner = self.config.sandbox["inner"]
        ssh_config = self.root / inner["ssh_config"]
        ssh_config.parent.mkdir(parents=True)
        ssh_config.write_text(SSH_CONFIG)
        (self.root / "check.sh").write_text("echo hello\n")

    def plan(self, guest="sbx-web", command="uptime", script=None):
        return plan_exec(self.config, guest, command, script, root=self.root)

    def options(self, argv):
        return dict(argv[i + 1].split("=", 1) for i, arg in enumerate(argv) if arg == "-o")

    # Refusals ----------------------------------------------------------------

    def test_refuses_anything_but_a_sandbox_guest(self):
        for guest in ("hv01", "gate01", "agent-rw@sbx-web", "sbx-", "sbx-a b", "sbx-missing", "-oProxyCommand=x",
                      "sbx-web -J gate01", "sbx-*"):
            for plan in (lambda: self.plan(guest=guest),
                         lambda: plan_push(self.config, guest, "check.sh", "/tmp/x", root=self.root),
                         lambda: plan_pull(self.config, guest, "/etc/hosts", root=self.root)):
                with self.subTest(guest=guest), self.assertRaises(ConvergeError):
                    plan()

    def test_refuses_an_address_outside_the_guest_subnet(self):
        for guest in ("sbx-escaped", "sbx-gateway", "sbx-named"):
            with self.subTest(guest=guest), self.assertRaisesRegex(ConvergeError, "outside the sandbox NAT subnet"):
                self.plan(guest=guest)

    def test_refuses_a_command_that_looks_like_an_option(self):
        for command in ("-oProxyCommand=evil", "-L 8080:hv01:8006", "  -J gate01 uptime", "", "  "):
            with self.subTest(command=command), self.assertRaises(ConvergeError):
                self.plan(command=command)

    def test_the_command_line_takes_no_ssh_options(self):
        for argv in (["exec", "sbx-web", "-o", "ProxyCommand=x", "--", "uptime"], ["exec", "sbx-web", "-A", "--", "id"],
                     ["exec", "sbx-web", "uptime"], ["copy", "sbx-web", "push", "-J", "gate01", "a", "b"]):
            with self.subTest(argv=argv), self.assertRaises(SystemExit), open(os.devnull, "w") as quiet:
                stderr, sys.stderr = sys.stderr, quiet
                try:
                    sandbox_cli.parse_args(sandbox_cli.split_command(argv, {})[0])
                finally:
                    sys.stderr = stderr

    def test_refuses_local_files_that_must_not_reach_a_guest(self):
        outside = self.root.parent / "outside"
        (self.root / "link").symlink_to("/etc/hosts")
        for name in (".env", ".ENV", "sub/.env.local", "secrets/README.md", ".git/config", "x/secrets/runtime/agent-rw.key",
                     "tf/terraform.tfvars", "tf/a.tfstate", "tf/a.tfstate.backup", "tf/private.tfplan", "agent-rw.key",
                     "../outside", str(outside), "/etc/hosts", "link", ".", "missing.sh"):
            path = self.root / name
            if path.is_relative_to(self.root) and ".." not in name and name not in (".", "link", "missing.sh"):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("x")
            with self.subTest(name=name):
                with self.assertRaises(ConvergeError):
                    self.plan(script=name)
                with self.assertRaises(ConvergeError):
                    plan_push(self.config, "sbx-web", name, "/tmp/x", root=self.root)

    # The ssh command ---------------------------------------------------------

    def test_every_connection_setting_comes_from_the_repository(self):
        argv = self.plan(command="uptime").argv
        self.assertEqual(argv[:4], ["ssh", "-F", "/dev/null", "-T"])
        self.assertEqual(argv[-3:], ["--", "sbx-web", "uptime"])
        options = self.options(argv)
        self.assertEqual(options["HostName"], "10.200.0.101")
        self.assertEqual(options["User"], self.config.sandbox["inner"]["guest"]["user"])
        # From the repository configuration, not the generated file.
        self.assertTrue(options["ProxyCommand"].endswith(f"-W %h:%p agent-rw@{self.config.sandbox_host_address()}"))
        self.assertNotIn("somewhere-else", " ".join(argv))
        self.assertIn("sandbox_known_hosts", options["UserKnownHostsFile"])
        for name, value in {"StrictHostKeyChecking": "yes", "GlobalKnownHostsFile": "/dev/null", "ForwardAgent": "no",
                            "ClearAllForwardings": "yes", "PermitLocalCommand": "no", "BatchMode": "yes"}.items():
            self.assertEqual(options[name], value)

    def test_a_guest_on_the_isolated_network_is_reached_through_another_guest_only(self):
        options = self.options(self.plan(guest="sbx-far").argv)
        self.assertEqual(options["HostName"], "198.18.0.2")
        first = shlex.split(options["ProxyCommand"])
        self.assertEqual(first[-4:], ["-W", "%h:%p", "--", "sbx-web"])
        inner = self.options(first)
        self.assertEqual((inner["HostName"], inner["StrictHostKeyChecking"]), ("10.200.0.101", "yes"))
        self.assertIn("-W %%h:%%p ", inner["ProxyCommand"])  # for the inner ssh to fill in
        with self.assertRaisesRegex(ConvergeError, "only sbx-"):
            self.plan(guest="sbx-astray")
        with self.assertRaisesRegex(ConvergeError, "on the isolated test network alone"):
            plan_converge(self.config, "sbx-far", "converge-base.yml", root=self.root)

    @unittest.skipUnless(shutil.which("ssh"), "no ssh")
    def test_ssh_reads_nothing_from_the_command_as_an_option(self):
        # `ssh -G` prints the settings it would use, without connecting.
        argv = self.plan().argv
        for text in ("-oProxyCommand=evil", "-A", "-L8080:hv01:8006"):
            result = subprocess.run(argv[:1] + ["-G"] + argv[1:-1] + [text], capture_output=True, text=True, check=True,
                                    env={**os.environ, "GRUMPYLAB_SECRETS_DIR": "/nonexistent"})
            settings = dict(line.split(" ", 1) for line in result.stdout.splitlines() if " " in line)
            self.assertEqual(settings["hostname"], "10.200.0.101")
            self.assertIn("agent_ssh_config", settings["proxycommand"])
            self.assertEqual(settings["forwardagent"], "no")
            self.assertNotIn("localforward", settings)

    # Running -----------------------------------------------------------------

    def test_returns_the_guests_exit_code_and_gives_no_input(self):
        seen = {}

        def runner(argv, **kwargs):
            seen.update(kwargs)
            return Result(37)

        self.assertEqual(run_guest(self.plan(), runner, root=self.root, environ={}), 37)
        self.assertEqual(seen["stdin"], subprocess.DEVNULL)
        self.assertEqual(seen["env"]["GRUMPYLAB_ROOT"], str(self.root))

        def slow(argv, **kwargs):
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

        self.assertEqual(run_guest(self.plan(), slow, root=self.root, environ={}), 124)

    def test_script_runs_from_a_file_with_its_own_interpreter(self):
        (self.root / "probe.py").write_text("#!/usr/bin/env python3\nimport sys\nprint(sys.argv[1:])\nsys.exit(4)\n")
        self.assertEqual(interpreter(self.root / "probe.py"), "/usr/bin/env python3")
        self.assertEqual(interpreter(self.root / "check.sh"), "bash")
        plan = self.plan(command="'a b' c", script="probe.py")
        # Run what the guest's shell would be given, here.
        with plan.stdin.open() as script:
            result = subprocess.run(["bash", "-c", plan.argv[-1]], stdin=script, capture_output=True, text=True)
        self.assertEqual((result.stdout, result.returncode), ("['a b', 'c']\n", 4))

    def test_copy(self):
        push = plan_push(self.config, "sbx-web", "check.sh", "/tmp/a b;id", root=self.root)
        self.assertEqual(push.argv[-1], "cat > '/tmp/a b;id'")
        self.assertEqual(push.stdin, self.root / "check.sh")

        def runner(code):
            def run(argv, stdout, **kwargs):
                stdout.write(b"data")
                return Result(code)
            return run

        pull = plan_pull(self.config, "sbx-web", "/etc/os-release", root=self.root)
        target = self.root / ".sandbox/sbx-web/os-release"
        self.assertEqual(run_guest(pull, runner(1), root=self.root, environ={}), 1)
        self.assertEqual(list(target.parent.iterdir()), [])
        self.assertEqual(run_guest(pull, runner(0), root=self.root, environ={}), 0)
        self.assertEqual(target.read_bytes(), b"data")
        for remote in ("", "/etc/", "/etc/..", "a\nb"):
            with self.subTest(remote=remote), self.assertRaises(ConvergeError):
                plan_pull(self.config, "sbx-web", remote, root=self.root)

    def test_pull_never_writes_through_a_link(self):
        (self.root / "elsewhere").mkdir()
        (self.root / ".sandbox").symlink_to(self.root / "elsewhere")
        with self.assertRaises(ConvergeError):
            plan_pull(self.config, "sbx-web", "/etc/hosts", root=self.root)

    # Arguments ---------------------------------------------------------------

    def test_arguments_from_the_environment_stay_literal(self):
        split = sandbox_cli.split_command
        raw = "sbx-web --timeout 5 -- sudo grep -c 'a  b' /etc/x | head; echo $HOME -- done"
        self.assertEqual(split(["args-from-env", "exec"], {"SANDBOX_ARGV": raw}),
                         (["exec", "sbx-web", "--timeout", "5"],
                          "sudo grep -c 'a  b' /etc/x | head; echo $HOME -- done "))
        self.assertEqual(split(["args-from-env", "up"], {"SANDBOX_ARGV": "web --ttl 2"}),
                         (["up", "web", "--ttl", "2"], ""))
        self.assertEqual(split(["exec", "sbx-web", "--", "ls", "-l"], {}), (["exec", "sbx-web"], "ls -l"))

    def test_only_exec_splits_off_a_command(self):
        split = sandbox_cli.split_command
        raw = """sbx-web converge-dns-server.yml --check -e infra_vm=infra01 -e '{"a": "b -- c; $(d)"}'"""
        argv, command = split(["args-from-env", "converge"], {"SANDBOX_ARGV": raw})
        self.assertEqual(argv, ["converge", "sbx-web", "converge-dns-server.yml", "--check",
                                "-e", "infra_vm=infra01", "-e", '{"a": "b -- c; $(d)"}'])
        self.assertEqual(command, "")
        args = sandbox_cli.parse_args(argv)
        self.assertEqual(args.extra_vars, ["infra_vm=infra01", '{"a": "b -- c; $(d)"}'])
        self.assertTrue(args.check)

    def run_target(self, target, raw):
        """Run a Make target with a stand-in for Python that shows what it got."""
        with tempfile.TemporaryDirectory() as directory:
            cwd = Path(directory).resolve()
            shutil.copyfile(ROOT / "Makefile.venv", cwd / "Makefile.venv")
            python = cwd / "python"
            python.write_text("#!/bin/sh\nprintf '%s|%s' \"$*\" \"$SANDBOX_ARGV\"\n")
            python.chmod(0o755)
            result = subprocess.run(
                ["make", "--no-print-directory", "-f", str(ROOT / "Makefile"), target, "GRUMPYLAB_TOOLBOX=1",
                 "VENV_READY=1", "-o", "venv", f"PYTHON={python}", f"SANDBOX_ARGS={raw}"],
                cwd=cwd, capture_output=True, text=True, check=False,
                env=configuration.child_env(AGENT_RW_SSH_PUBLIC_KEY="ssh-ed25519 test"))
            self.assertFalse((cwd / "made").exists() or (cwd / "ran").exists(), target)
            return result

    def test_make_expands_nothing_in_the_arguments(self):
        raw = "sbx-web -- echo $HOME $(shell touch made) `touch ran` \"q\" | x; touch ran && y"
        for command in ("list", "gc", "ssh-config", "reset", "host-key", "baseline", "create", "extend",
                        "destroy", "converge", "up", "down", "exec", "copy"):
            with self.subTest(command=command):
                result = self.run_target(f"sandbox-{command}", raw)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, f"scripts/sandbox args-from-env {command}|{raw}")

    def test_targets_that_need_arguments_say_so(self):
        for command in ("create", "extend", "destroy", "converge"):
            with self.subTest(command=command):
                result = self.run_target(f"sandbox-{command}", "")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"Usage: make sandbox-{command} SANDBOX_ARGS=", result.stderr)
                self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
