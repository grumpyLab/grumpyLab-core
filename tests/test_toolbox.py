"""scripts/toolbox runs in the caller's checkout, worktrees included, through a fake podman."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import yaml


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import checkout_paths  # noqa: E402


COMPOSE = ROOT / "services/containers/bootstrap/podman-compose/compose.yaml"
DEVCONTAINER = ROOT / ".devcontainer/devcontainer.json"


def env_file_names():
    """The names .env may hold: .env.example's keys and the Makefile's names, and its per-node prefixes."""
    keys = {line.split("=", 1)[0].strip() for line in (ROOT / ".env.example").read_text().splitlines()
            if "=" in line and not line.lstrip().startswith("#")}
    makefile = (ROOT / "Makefile").read_text().replace("\\\n", " ")
    prefixes = set()
    for line in makefile.splitlines():
        name, _, value = line.partition(":=")
        if name.strip() in ("OPERATOR_ENV_VARS", "OPERATOR_ENV_PER_NODE"):
            for word in value.split():
                if word.endswith("%"):
                    prefixes.add(word[:-1])
                elif re.fullmatch(r"[A-Z][A-Z0-9_]*", word):
                    keys.add(word)
    return keys, tuple(sorted(prefixes))


def env_file_leaks(compose_text, devcontainer_text, keys, prefixes):
    """Every way the container definitions could take a value from .env."""
    def named(name):
        return name in keys or name.startswith(prefixes)

    leaks = []
    for service, body in (yaml.safe_load(compose_text)["services"] or {}).items():
        if "env_file" in body:
            leaks.append(f"{service}: env_file")
        environment = body.get("environment") or {}
        names = environment if isinstance(environment, dict) else [item.split("=", 1)[0] for item in environment]
        leaks += [f"{service}: sets {name}" for name in names if named(name)]
    # podman compose fills ${NAME} and $NAME from the caller's environment, which can hold all of .env.
    leaks += [f"compose reads {name}" for name in re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", compose_text) if named(name)]
    devcontainer = json.loads(devcontainer_text)
    for flag in devcontainer.get("runArgs") or []:
        if flag in ("--env-file", "-e", "--env") or flag.startswith(("--env-file=", "--env=", "-e=")):
            leaks.append(f"devcontainer runArgs {flag}")
    if "envFile" in devcontainer:
        leaks.append("devcontainer envFile")
    for part in ("containerEnv", "remoteEnv"):
        leaks += [f"devcontainer {part} sets {name}" for name in devcontainer.get(part) or {} if named(name)]
    leaks += [f"devcontainer reads {name}" for name in re.findall(r"\$\{(?:localEnv|env):([A-Za-z_][A-Za-z0-9_]*)",
                                                                 devcontainer_text) if named(name)]
    return leaks
MOUNT_DEST = "/workspace/grumpyLab"

FAKE_PODMAN = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$FAKE_PODMAN_LOG"
case "$1 $2" in
  "inspect --format")
    case "$3" in
      *State.Running*) echo true ;;
      *.Image*) echo image-id ;;
      *agent-secrets-root*) printf '%s\\n' "${FAKE_AGENT_MOUNT:-}" ;;
      */workspace/config*) printf '%s\\n' "${FAKE_CONFIG_SOURCE:-}" ;;
      *.Mounts*) printf '%s\\n' "$FAKE_MOUNT_SOURCE" ;;
    esac ;;
  "image inspect") echo image-id ;;
esac
exit 0
"""


def podman_calls(log):
    """The calls other than inspect, without the mounts' host paths and the way a check is started, which have tests of their own."""
    return [re.sub(r"-e GRUMPYLAB_HOST_PATHS=\S+ |python3 scripts/whole_tree.py \S+ ", "", line) for line in log.read_text().splitlines()
            if not line.startswith(("inspect ", "image inspect "))]


class ToolboxPathMappingTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        self.main = self.tmp / "grumpyLab"
        self.worktree = self.main / ".claude" / "worktrees" / "stream"
        for checkout in (self.main, self.worktree):
            (checkout / "scripts").mkdir(parents=True)
            shutil.copy2(ROOT / "scripts" / "toolbox", checkout / "scripts" / "toolbox")
        (self.main / ".git" / "worktrees" / "stream").mkdir(parents=True)
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "podman").write_text(FAKE_PODMAN)
        (bin_dir / "podman").chmod(0o755)
        self.log = self.tmp / "podman.log"
        self.path = f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}"

    def resolved_main(self):
        return str(self.main.resolve())

    def run_toolbox(self, checkout, mount_source, **environment):
        """Run checkout's toolbox, returning its podman calls other than inspect."""
        self.log.write_text("")
        result = subprocess.run(
            [str(checkout / "scripts" / "toolbox"), "make", "check"],
            cwd=checkout,
            env={
                "PATH": self.path,
                "FAKE_PODMAN_LOG": str(self.log),
                "FAKE_MOUNT_SOURCE": mount_source,
                # No agent host here unless a test makes one.
                "GRUMPYLAB_AGENT_SECRETS_ROOT": str(self.tmp / "agent-secrets-root"),
                # On a Mac the real uname says Darwin; the clock has its own tests.
                "GRUMPYLAB_TOOLBOX_SKIP_CLOCK": "1",
                **environment,
            },
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )
        return result, podman_calls(self.log)

    def test_main_checkout_runs_at_mount_root(self):
        result, calls = self.run_toolbox(self.main, str(self.main))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [f"exec -i -w {MOUNT_DEST} grumpylab-bootstrap-toolbox make check"])

    def test_bitwarden_settings_are_forwarded_by_name_only(self):
        result, calls = self.run_toolbox(self.main, str(self.main), BWS_ACCESS_TOKEN="made-up-token",
                                         BWS_PROJECT_ID="made-up-main", BWS_PROJECT_ID_AGENTS="made-up-agents",
                                         SANDBOX_BWS_PROJECT_ID="made-up-sandbox")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [f"exec -i -w {MOUNT_DEST} -e BWS_ACCESS_TOKEN -e BWS_PROJECT_ID "
                                 "-e BWS_PROJECT_ID_AGENTS grumpylab-bootstrap-toolbox make check"])

    def test_unknown_mount_keeps_mount_root(self):
        result, calls = self.run_toolbox(self.worktree, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [f"exec -i -w {MOUNT_DEST} grumpylab-bootstrap-toolbox make check"])

    def test_worktree_runs_in_worktree_and_links_host_gitdir(self):
        (self.worktree / ".git").write_text(
            f"gitdir: {self.resolved_main()}/.git/worktrees/stream\n")
        result, calls = self.run_toolbox(self.worktree, str(self.main))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(calls), 2, calls)
        self.assertTrue(calls[0].startswith("exec grumpylab-bootstrap-toolbox sh -c "), calls[0])
        self.assertTrue(calls[0].endswith(f" sh {self.resolved_main()} {MOUNT_DEST}"), calls[0])
        self.assertEqual(
            calls[1],
            f"exec -i -w {MOUNT_DEST}/.claude/worktrees/stream grumpylab-bootstrap-toolbox make check")

    def test_worktree_of_another_repo_is_not_linked(self):
        (self.worktree / ".git").write_text("gitdir: /elsewhere/.git/worktrees/stream\n")
        result, calls = self.run_toolbox(self.worktree, str(self.main))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            calls,
            [f"exec -i -w {MOUNT_DEST}/.claude/worktrees/stream grumpylab-bootstrap-toolbox make check"])

    def test_checkout_outside_mount_fails(self):
        other = self.tmp / "other"
        other.mkdir()
        result, calls = self.run_toolbox(self.worktree, str(other))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("outside the toolbox mount", result.stderr)
        self.assertEqual(calls, [])

    def test_an_agent_host_toolbox_without_the_secrets_mount_is_flagged(self):
        root = self.tmp / "agent-secrets-root"
        root.mkdir()
        result, calls = self.run_toolbox(self.main, str(self.main))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("does not see the fetched secrets", result.stderr)
        self.assertIn("make bootstrap-recreate", result.stderr)
        self.assertEqual(len(calls), 1)

        result, _ = self.run_toolbox(self.main, str(self.main), FAKE_AGENT_MOUNT=str(root))
        self.assertNotIn("fetched secrets", result.stderr)

    def test_no_agent_host_no_warning(self):
        result, _ = self.run_toolbox(self.main, str(self.main))
        self.assertNotIn("fetched secrets", result.stderr)



class ToolboxConfigurationMountTests(unittest.TestCase):
    """The second mount: a configuration tree beside the core, at /workspace/config."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name).resolve()
        self.core = self.tmp / "grumpyLab-core"
        self.core_wt = self.core / ".claude" / "worktrees" / "stream"
        self.config = self.tmp / "grumpyLab-config-private"
        self.config_wt = self.config / ".claude" / "worktrees" / "facts"
        for checkout in (self.core, self.core_wt):
            (checkout / "scripts").mkdir(parents=True)
            shutil.copy2(ROOT / "scripts" / "toolbox", checkout / "scripts" / "toolbox")
        (self.core / ".git" / "worktrees" / "stream").mkdir(parents=True)
        (self.core_wt / ".git").write_text(f"gitdir: {self.core}/.git/worktrees/stream\n")
        (self.config / ".git" / "worktrees" / "facts").mkdir(parents=True)
        self.config_wt.mkdir(parents=True)
        (self.config_wt / ".git").write_text(f"gitdir: {self.config}/.git/worktrees/facts\n")
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "podman").write_text(FAKE_PODMAN)
        (bin_dir / "podman").chmod(0o755)
        self.log = self.tmp / "podman.log"
        self.path = f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}"

    def run_toolbox(self, checkout, config=None, config_source=None, mount_source=None):
        self.log.write_text("")
        environment = {
            "PATH": self.path,
            "FAKE_PODMAN_LOG": str(self.log),
            "FAKE_MOUNT_SOURCE": str(mount_source or self.core),
            "FAKE_CONFIG_SOURCE": str(config_source or ""),
            "GRUMPYLAB_AGENT_SECRETS_ROOT": str(self.tmp / "agent-secrets-root"),
            "GRUMPYLAB_TOOLBOX_SKIP_CLOCK": "1",  # as above: the real uname may say Darwin
        }
        if config is not None:
            environment["GRUMPYLAB_CONFIG_DIR"] = str(config)
        result = subprocess.run([str(checkout / "scripts" / "toolbox"), "make", "check"], cwd=checkout,
                                env=environment, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                check=False)
        return result, podman_calls(self.log)

    def test_a_message_in_the_container_names_the_hosts_paths(self):
        """From the toolbox's call to the message of a refused change (scripts/checkout_paths.py)."""
        for checkout, config, config_source in ((self.core, self.config, self.config), (self.core_wt, self.config_wt, self.config),
                                                (self.core_wt, None, None)):
            with self.subTest(checkout=checkout.name, config=config):
                self.run_toolbox(checkout, config=config, config_source=config_source)
                call = self.log.read_text().splitlines()[-1]
                paths = re.search(r"-e GRUMPYLAB_HOST_PATHS=(\S+)", call)[1]
                inside = Path(re.search(r"-w (\S+)", call)[1])
                with mock.patch.dict(os.environ, {"GRUMPYLAB_HOST_PATHS": paths}), \
                        mock.patch.object(checkout_paths, "core_state", return_value=("2" * 40, True)) as state:
                    (self.tmp / "core.ref").write_text("1" * 40)
                    found = checkout_paths.core_commit_problem(self.tmp, inside, None)
                    self.assertIn(f"git -C {checkout} checkout --detach {'1' * 40}", found)
                    state.return_value = ("2" * 40, False)
                    self.assertIn(f"git -C {checkout} status", checkout_paths.core_commit_problem(self.tmp, inside, None))
                    self.assertNotIn(MOUNT_DEST, found)
                    if config:
                        there = Path(re.search(r"-e GRUMPYLAB_CONFIG_DIR=(\S+)", call)[1])
                        self.assertEqual(checkout_paths.on_host(there), str(config))

    def test_without_a_configuration_nothing_changes(self):
        # Every session uses this container: unset, the call is the one from before the second mount,
        # with or without that mount.
        for config_source in (None, self.core, self.config):
            with self.subTest(config_source=config_source):
                result, calls = self.run_toolbox(self.core, config_source=config_source)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(calls, [f"exec -i -w {MOUNT_DEST} grumpylab-bootstrap-toolbox make check"])
                self.assertEqual(result.stderr, "")

    def test_the_configuration_in_the_core_checkout_stays_there(self):
        # The default second mount is the core checkout itself: the configuration is translated to the first.
        result, calls = self.run_toolbox(self.core, config=self.core, config_source=self.core)
        self.assertEqual(calls, [f"exec -i -w {MOUNT_DEST} -e GRUMPYLAB_CONFIG_DIR={MOUNT_DEST} "
                                 "grumpylab-bootstrap-toolbox make check"])

    def test_all_four_combinations_pick_the_right_trees(self):
        cases = [
            (self.core, self.config, MOUNT_DEST, "/workspace/config"),
            (self.core, self.config_wt, MOUNT_DEST, "/workspace/config/.claude/worktrees/facts"),
            (self.core_wt, self.config, f"{MOUNT_DEST}/.claude/worktrees/stream", "/workspace/config"),
            (self.core_wt, self.config_wt, f"{MOUNT_DEST}/.claude/worktrees/stream",
             "/workspace/config/.claude/worktrees/facts"),
        ]
        for checkout, config, workdir, config_dir in cases:
            with self.subTest(checkout=checkout.name, config=config.name):
                result, calls = self.run_toolbox(checkout, config=config, config_source=self.config)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(calls[-1], f"exec -i -w {workdir} -e GRUMPYLAB_CONFIG_DIR={config_dir} "
                                            "grumpylab-bootstrap-toolbox make check")
                links = [call for call in calls[:-1] if call.startswith("exec grumpylab-bootstrap-toolbox sh -c ")]
                expected = ([f" sh {self.core} {MOUNT_DEST}"] if checkout == self.core_wt else []) + \
                           ([f" sh {self.config} /workspace/config"] if config == self.config_wt else [])
                self.assertEqual([next(e for e in expected if c.endswith(e)) for c in links], expected)

    def test_a_third_folder_is_refused_with_what_to_do(self):
        third = self.tmp / "elsewhere"
        third.mkdir()
        for config_source in (self.config, None):  # with the second mount, and a toolbox from before it
            with self.subTest(config_source=config_source):
                result, calls = self.run_toolbox(self.core, config=third, config_source=config_source)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("outside the toolbox mounts", result.stderr)
                self.assertIn("scripts/toolbox-up recreate", result.stderr)
                self.assertIn("make bootstrap-recreate", result.stderr)
                self.assertEqual(calls, [])

    def test_a_relative_or_missing_configuration_is_refused(self):
        for config, message in (("grumpyLab-config-private", "absolute path"), (self.tmp / "missing", "not a folder")):
            with self.subTest(config=config):
                result, calls = self.run_toolbox(self.core, config=config, config_source=self.config)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertEqual(calls, [])

    def test_compose_mounts_the_configuration_with_the_checkout_as_default(self):
        compose = (ROOT / "services/containers/bootstrap/podman-compose/compose.yaml").read_text()
        self.assertIn("- ${GRUMPYLAB_CONFIG_HOST_DIR:-../../../../}:/workspace/config", compose)
        self.assertIn("- ../../../../:/workspace/grumpyLab", compose)

    def test_the_container_definitions_take_nothing_from_the_env_file(self):
        """No .env value reaches the container's configuration (docs/specifications/technical-specification.md)."""
        keys, prefixes = env_file_names()
        self.assertIn("CLOUDFLARE_TOKEN", keys)              # the example is read
        self.assertIn("PROXMOX_API_URL_", prefixes)          # and the per-node names
        self.assertEqual(env_file_leaks(COMPOSE.read_text(), DEVCONTAINER.read_text(), keys, prefixes), [])

    def test_each_way_a_value_could_get_in_is_found(self):
        keys, prefixes = env_file_names()
        compose = COMPOSE.read_text()
        devcontainer = DEVCONTAINER.read_text()
        service = "    environment:\n"
        leaks = {
            "env_file": compose.replace(service, "    env_file: ../../../../.env\n" + service, 1),
            "a key as a name": compose.replace(service, service + "      CLOUDFLARE_TOKEN: x\n", 1),
            "a key in list form": re.sub(r"(    environment:\n)(?:      \S.*\n)+",
                                         r"\1      - PYTHONUNBUFFERED=1\n      - CLOUDFLARE_TOKEN=x\n", compose, count=1),
            "interpolation": compose.replace(service, service + "      DNS_AUTH: ${CLOUDFLARE_TOKEN}\n", 1),
            "bare interpolation": compose.replace(service, service + "      DNS_AUTH: $CLOUDFLARE_TOKEN\n", 1),
            "a per-node key": compose.replace(service, service + "      URL: ${PROXMOX_API_URL_node1}\n", 1),
        }
        for name, text in leaks.items():
            with self.subTest(name=name):
                self.assertNotEqual(text, compose)
                self.assertTrue(env_file_leaks(text, devcontainer, keys, prefixes))
        head = '"service": "toolbox",'
        for name, extra in {
                "runArgs --env-file": '"runArgs": ["--env-file", "../.env"],',
                "runArgs -e": '"runArgs": ["-e", "X=1"],',
                "runArgs --env=": '"runArgs": ["--env=X=1"],',
                "envFile": '"envFile": "../.env",',
                "containerEnv key": '"containerEnv": {"CLOUDFLARE_TOKEN": "x"},',
                "containerEnv localEnv": '"containerEnv": {"DNS_AUTH": "${localEnv:CLOUDFLARE_TOKEN}"},',
                "remoteEnv localEnv": '"remoteEnv": {"URL": "${localEnv:PROXMOX_API_URL_node1}"},'}.items():
            with self.subTest(name=name):
                text = devcontainer.replace(head, head + "\n  " + extra, 1)
                self.assertNotEqual(text, devcontainer)
                self.assertTrue(env_file_leaks(compose, text, keys, prefixes))

# The VM's clock, as an offset from the Mac's in a file; a step sets it to 0 when it works.
CLOCK_PODMAN = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$FAKE_PODMAN_LOG"
case "$1 $2" in
  "inspect --format")
    case "$3" in
      *State.Running*) echo true ;;
      *.Image*) echo image-id ;;
      *.Mounts*) printf '%s\\n' "$FAKE_MOUNT_SOURCE" ;;
    esac ;;
  "image inspect") echo image-id ;;
  "machine ssh")
    # chrony answers OK whether or not it steps; date fails only when the VM refuses it.
    case "$*" in
      *chronyc*) [[ "${FAKE_STEP:-}" == chrony ]] && echo 0 > "$FAKE_VM_OFFSET"; exit 0 ;;
      *"sudo date -u -s @"[0-9]*) [[ "${FAKE_STEP:-}" == date ]] && echo 0 > "$FAKE_VM_OFFSET"; [[ "${FAKE_STEP:-}" != refused ]] ;;
      *) exit 1 ;;
    esac ;;
  *)
    if [[ "$*" == *" date +%s" ]]; then echo $(( $(date +%s) - $(cat "$FAKE_VM_OFFSET") )); fi ;;
esac
"""


class ToolboxImageCertbotTests(unittest.TestCase):
    """certbot and its Cloudflare plugin are in the image, pinned, and the build checks them."""

    BUILD = ROOT / "services/containers/bootstrap/podman-compose"

    def test_certbot_and_its_plugin_are_pinned_exactly(self):
        lines = [line.split("#", 1)[0].strip() for line in (self.BUILD / "requirements.txt").read_text().splitlines()]
        pins = dict(line.split("==", 1) for line in lines if "==" in line)
        for package in ("certbot", "certbot-dns-cloudflare", "cloudflare"):
            with self.subTest(package=package):
                self.assertRegex(pins.get(package, ""), r"^[0-9]+[.][0-9]+[.][0-9]+$")
        # The plugin is released with certbot, at the same version.
        self.assertEqual(pins["certbot"], pins["certbot-dns-cloudflare"])
        # Each package appears once, and only with ==.
        named = [line for line in lines if re.split(r"[<>=!~ ;\[]", line, maxsplit=1)[0]
                 in ("certbot", "certbot-dns-cloudflare", "cloudflare")]
        self.assertEqual(len(named), 3)
        self.assertTrue(all(re.match(r"^[a-z-]+==[0-9.]+$", line) for line in named), named)

    def test_dig_is_in_the_image_and_the_build_runs_it(self):
        containerfile = (self.BUILD / "Containerfile").read_text().replace("\\\n", " ")
        install = next(line for line in containerfile.splitlines() if "apt-get install" in line)
        self.assertRegex(install, r"\sbind9-dnsutils\s.*&& dig -v")

    def test_the_ldap_tools_are_in_the_image_and_the_build_runs_one(self):
        containerfile = (self.BUILD / "Containerfile").read_text().replace("\\\n", " ")
        install = next(line for line in containerfile.splitlines() if "apt-get install" in line)
        self.assertRegex(install, r"\sldap-utils\s.*&& ldapsearch -VV")

    def test_gh_is_the_agent_hosts_release(self):
        containerfile = (self.BUILD / "Containerfile").read_text()
        defaults = yaml.safe_load((ROOT / "orchestration/ansible/roles/agent_host/defaults/main.yml").read_text())
        self.assertIn(f"ARG GH_VERSION={defaults['agent_host_gh_version']}\n", containerfile)
        for arch, checksum in defaults["agent_host_gh_sha256"].items():
            self.assertIn(f"{arch}) gh_sha256={checksum};", containerfile)

    def test_every_download_is_checked_against_a_hash_in_the_file(self):
        containerfile = (self.BUILD / "Containerfile").read_text().replace("\\\n", " ")
        downloads = 0
        for step in [line for line in containerfile.splitlines() if line.startswith("RUN") and "curl " in line and "https://" in line]:
            fetched = len(re.findall(r"\bcurl -", step))
            downloads += fetched
            self.assertEqual(step.count("| sha256sum -c -"), fetched, step[:90])
            # One hash for each download on both architectures, and a version they belong to.
            self.assertEqual(len(re.findall(r"_sha256=[0-9a-f]{64}\b", step)), 2 * fetched, step[:90])
            self.assertEqual(len(re.findall(r'test "\$[A-Z]+_VERSION" = ', step)), fetched, step[:90])
        self.assertEqual(downloads, 6)  # terraform, argocd, gitleaks, bws, gh, kustomize
        self.assertNotIn("SHA256SUMS", containerfile)
        self.assertNotIn("checksums.txt", containerfile)

    def test_the_build_fails_without_the_plugin(self):
        containerfile = (self.BUILD / "Containerfile").read_text().replace("\\\n", " ")
        install = next(line for line in containerfile.splitlines() if "bootstrap-requirements.txt" in line and "pip install" in line)
        self.assertIn("certbot --version", install)
        self.assertIn("grep -qx '\\* dns-cloudflare'", install)


class ToolboxClockTests(unittest.TestCase):
    """On macOS the toolbox steps the Podman VM's clock before it runs (grumpyLab-core#133)."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        self.checkout = self.tmp / "grumpyLab"
        (self.checkout / "scripts").mkdir(parents=True)
        shutil.copy2(ROOT / "scripts" / "toolbox", self.checkout / "scripts" / "toolbox")
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        (self.bin / "podman").write_text(CLOCK_PODMAN)
        (self.bin / "podman").chmod(0o755)
        self.log, self.offset = self.tmp / "podman.log", self.tmp / "offset"

    def run_toolbox(self, system="Darwin", vm_behind=0, **environment):
        (self.bin / "uname").write_text(f"#!/bin/sh\necho {system}\n")
        (self.bin / "uname").chmod(0o755)
        self.offset.write_text(f"{vm_behind}\n")
        self.log.write_text("")
        result = subprocess.run(
            [str(self.checkout / "scripts" / "toolbox"), "make", "check"], cwd=self.checkout,
            env={"PATH": f"{self.bin}:{os.environ.get('PATH', '/usr/bin:/bin')}", "FAKE_PODMAN_LOG": str(self.log),
                 "FAKE_MOUNT_SOURCE": str(self.checkout), "FAKE_VM_OFFSET": str(self.offset),
                 "GRUMPYLAB_AGENT_SECRETS_ROOT": str(self.tmp / "none"), **environment},
            stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)
        return result, podman_calls(self.log)

    def test_a_vm_clock_in_time_is_left_alone(self):
        result, calls = self.run_toolbox(vm_behind=2)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("machine ssh sudo chronyc -a makestep", calls)
        self.assertEqual(calls[-1], "exec -i -w /workspace/grumpyLab grumpylab-bootstrap-toolbox make check")

    def test_a_slow_vm_clock_is_stepped_first_and_said(self):
        result, calls = self.run_toolbox(vm_behind=600, FAKE_STEP="chrony")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("machine ssh sudo chronyc -a makestep", calls)
        self.assertFalse(any("date -u -s" in call for call in calls))
        self.assertEqual(calls[-1], "exec -i -w /workspace/grumpyLab grumpylab-bootstrap-toolbox make check")
        self.assertRegex(result.stderr, r"clock was 60[0-9] s off the Mac's; stepped it \(podman machine ssh sudo chronyc")

    def test_when_chrony_changes_nothing_the_clock_is_set_from_the_macs(self):
        # On the Mac, chrony without a source answered OK and left the VM 888 s behind.
        result, calls = self.run_toolbox(vm_behind=888, FAKE_STEP="date")
        self.assertEqual(result.returncode, 0, result.stderr)
        chrony = calls.index("machine ssh sudo chronyc -a makestep")
        dated = [i for i, call in enumerate(calls) if call.startswith("machine ssh sudo date -u -s @")]
        self.assertEqual(len(dated), 1, calls)
        self.assertLess(chrony, dated[0])
        epoch = int(calls[dated[0]].rsplit("@", 1)[1])
        self.assertLess(abs(epoch - time.time()), 60)  # the Mac's own time, not the VM's
        self.assertEqual(calls[-1], "exec -i -w /workspace/grumpyLab grumpylab-bootstrap-toolbox make check")
        self.assertIn("chrony changed nothing; set it from the Mac's", result.stderr)

    def test_a_clock_that_cannot_be_set_stops_the_run(self):
        for step in ("", "refused"):  # date runs but the clock stays off; or the VM refuses it
            with self.subTest(step=step):
                result, calls = self.run_toolbox(vm_behind=600, FAKE_STEP=step)
                self.assertEqual(result.returncode, 1)
                self.assertIn('could not be set; run: podman machine ssh "sudo date -u -s @$(date -u +%s)"',
                              result.stderr)
                self.assertFalse(any(call.endswith("make check") for call in calls))

    def test_the_check_can_be_skipped(self):
        result, calls = self.run_toolbox(vm_behind=600, GRUMPYLAB_TOOLBOX_SKIP_CLOCK="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["exec -i -w /workspace/grumpyLab grumpylab-bootstrap-toolbox make check"])

    def test_linux_has_no_vm_and_no_check(self):
        result, calls = self.run_toolbox(system="Linux", vm_behind=600)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["exec -i -w /workspace/grumpyLab grumpylab-bootstrap-toolbox make check"])


if __name__ == "__main__":
    unittest.main()
