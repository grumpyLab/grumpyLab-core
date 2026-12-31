# check-fast: slow (over 20 s in make check; make check-fast leaves it out)
import base64
import contextlib
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
import configuration  # noqa: E402  (the configuration the tests are given)

# The targets here reach live systems: run them on a live copy, with fakes only.
_LIVE = contextlib.ExitStack()


def setUpModule():
    configuration.live_copy(_LIVE)


def tearDownModule():
    _LIVE.close()


def _make_version() -> str:
    words = subprocess.run(["make", "--version"], capture_output=True, text=True, check=False).stdout.split()
    return words[2] if len(words) > 2 else ""


# make 3.81 (macOS) has no `private` target variables, so no target can declare
# there; what needs a secret runs only in the toolbox.
PER_TARGET = _make_version() not in ("3.80", "3.81")
filters = unittest.skipUnless(PER_TARGET, "make 3.81 has no per-target variables")


def declare(line: str) -> str:
    """A test.mk declaration that make 3.81 skips, as the Makefile's own are."""
    return f"ifeq ($(filter 3.80 3.81,$(MAKE_VERSION)),)\n{line}\nendif\n"


class MakeEnvironmentTests(unittest.TestCase):
    def run_make(self, env_file, inherited, expected, expected_bws=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copyfile(ROOT / "Makefile.venv", root / "Makefile.venv")
            (root / ".env").write_text(env_file)
            (root / "test.mk").write_text(
                # Every case has both values, so nothing is fetched and the tests need no Bitwarden.
                declare("verify-env: private export GRUMPYLAB_SECRETS = CLOUDFLARE_EMAIL CLOUDFLARE_TOKEN BWS_ACCESS_TOKEN")
                + "verify-env:\n"
                '\t@test "$${CLOUDFLARE_TOKEN}" = "$${EXPECTED_TOKEN}"\n'
                '\t@test "$${CLOUDFLARE_EMAIL}" = "$${EXPECTED_EMAIL}"\n'
                '\t@test "$${BWS_ACCESS_TOKEN-unset}" = "$${EXPECTED_BWS}"\n'
                '\t@test "$${CUSTOM_SERVICE_TOKEN-unset}" = "$${EXPECTED_CUSTOM}"\n'
            )
            environment = {
                **configuration.child_env(),
                "TMPDIR": os.environ.get("TMPDIR", str(root)),
                "EXPECTED_EMAIL": expected[0],
                "EXPECTED_TOKEN": expected[1],
                "EXPECTED_BWS": expected_bws or inherited.get("BWS_ACCESS_TOKEN", "unset"),
                "EXPECTED_CUSTOM": inherited.get("CUSTOM_SERVICE_TOKEN", "unset"),
                **inherited,
            }
            return subprocess.run(
                ["make", "--no-print-directory", "-f", str(ROOT / "Makefile"), "-f", "test.mk", "verify-env"],
                cwd=root,
                env=environment,
                capture_output=True,
                check=False,
            )

    def test_inherited_values_override_empty_and_placeholder_file_values(self):
        result = self.run_make(
            "CLOUDFLARE_EMAIL=\nCLOUDFLARE_TOKEN=replace-me\n",
            {"CLOUDFLARE_EMAIL": "direct-email", "CLOUDFLARE_TOKEN": "direct-$value"},
            ("direct-email", "direct-$value"),
        )
        self.assertEqual(result.returncode, 0)

    def test_file_values_are_exported_if_environment_is_empty(self):
        result = self.run_make(
            "CLOUDFLARE_EMAIL=file-email\nCLOUDFLARE_TOKEN=file-token\n",
            {"CLOUDFLARE_EMAIL": "", "CLOUDFLARE_TOKEN": ""},
            ("file-email", "file-token"),
        )
        self.assertEqual(result.returncode, 0)

    def test_agents_project_setting_comes_from_the_file_or_the_environment(self):
        for inherited, expected in (("", "from-file"), ("replace-with-project-id", "from-file"),
                                    ("direct-$value", "direct-$value")):
            with self.subTest(inherited=inherited), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                shutil.copyfile(ROOT / "Makefile.venv", root / "Makefile.venv")
                (root / ".env").write_text("BWS_PROJECT_ID_AGENTS=from-file\n")
                (root / "test.mk").write_text(
                    'verify-env:\n\t@test "$${BWS_PROJECT_ID_AGENTS}" = "$${EXPECTED}"\n')
                result = subprocess.run(
                    ["make", "--no-print-directory", "-f", str(ROOT / "Makefile"), "-f", "test.mk", "verify-env"],
                    cwd=root,
                    env={**configuration.child_env(),
                         "TMPDIR": os.environ.get("TMPDIR", str(root)),
                         "BWS_PROJECT_ID_AGENTS": inherited, "EXPECTED": expected},
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr.decode())

    def test_literal_quoted_and_dollar_values_survive_make(self):
        result = self.run_make(
            "CLOUDFLARE_EMAIL='email with spaces'\n"
            "CLOUDFLARE_TOKEN='file-$(touch SHOULD_NOT_EXIST)-$value'\n",
            {},
            ("email with spaces", "file-$(touch SHOULD_NOT_EXIST)-$value"),
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode())

    def test_injected_dollars_and_quotes_are_literal(self):
        result = self.run_make(
            "CLOUDFLARE_EMAIL=file\nCLOUDFLARE_TOKEN=replace-me\n",
            {"CLOUDFLARE_EMAIL": "direct email", "CLOUDFLARE_TOKEN": "direct-$(bad)-$value"},
            ("direct email", "direct-$(bad)-$value"),
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode())

    def test_injected_custom_service_value_remains_literal(self):
        result = self.run_make(
            "CLOUDFLARE_EMAIL=local\nCLOUDFLARE_TOKEN=local\n",
            {"CUSTOM_SERVICE_TOKEN": "direct-$(bad)-$value"},
            ("local", "local"),
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode())

    def test_file_may_supply_machine_access_token_but_runtime_wins(self):
        # An accepted risk (docs/specifications/access-specification.md#secrets-manager-integration): .env may hold BWS_ACCESS_TOKEN.
        content = "CLOUDFLARE_EMAIL=local\nCLOUDFLARE_TOKEN=local\nBWS_ACCESS_TOKEN=file-token\n"
        result = self.run_make(content, {}, ("local", "local"), expected_bws="file-token")
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        result = self.run_make(content, {"BWS_ACCESS_TOKEN": "runtime-token"}, ("local", "local"))
        self.assertEqual(result.returncode, 0, result.stderr.decode())

    def run_recipe(self, env_file, names, declared="", arguments=(), **inherited):
        """Print each name's value in one recipe line of the repository's Makefile, "unset" if absent."""
        recipe = "printf '%s|'" + "".join(f' "$${{{name}-unset}}"' for name in names)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copyfile(ROOT / "Makefile.venv", root / "Makefile.venv")
            (root / ".env").write_text(env_file)
            declaration = declare(f"show: private export GRUMPYLAB_SECRETS = {declared}") if declared else ""
            (root / "test.mk").write_text(declaration + f"show:\n\t@{recipe}\n")
            result = subprocess.run(
                ["make", "--no-print-directory", "-f", str(ROOT / "Makefile"), "-f", "test.mk", "show", *arguments],
                cwd=root, env={**configuration.child_env(), "TMPDIR": os.environ.get("TMPDIR", str(root)),
                               **inherited},
                capture_output=True, text=True, check=False)
        return result.returncode, result.stdout.split("|")[:-1], result.stderr

    @filters
    def test_an_undeclared_secret_stays_out_of_the_recipe(self):
        # grumpyLab-config-private#341: only settings and declared names leave the file.
        content = ("CLOUDFLARE_TOKEN=file-token\nBWS_ACCESS_TOKEN=file-bws\nSOMETHING_ELSE=file-other\n"
                   "TERRAFORM_TOKEN_SECRET_NODE01=file-tf\nOPNSENSE_API_URL=https://fw.example.net\n"
                   "PROXMOX_API_URL_NODE01=https://node01.example.net:8006\n")
        code, values, err = self.run_recipe(content, ["CLOUDFLARE_TOKEN", "BWS_ACCESS_TOKEN", "SOMETHING_ELSE",
                                                      "TERRAFORM_TOKEN_SECRET_NODE01", "OPNSENSE_API_URL",
                                                      "PROXMOX_API_URL_NODE01"])
        self.assertEqual(code, 0, err)
        self.assertEqual(values, ["unset", "unset", "unset", "unset", "https://fw.example.net",
                                  "https://node01.example.net:8006"])

    @filters
    def test_a_declared_prefix_and_the_token_reach_the_recipe(self):
        content = ("TERRAFORM_TOKEN_SECRET_NODE01=file-tf\nTERRAFORM_TOKEN_SECRET_NODE02=file-tf2\n"
                   "TEMPLATE_BUILDER_TOKEN_SECRET_NODE01=file-tb\nBWS_ACCESS_TOKEN=file-bws\n")
        code, values, err = self.run_recipe(
            content, ["TERRAFORM_TOKEN_SECRET_NODE01", "TERRAFORM_TOKEN_SECRET_NODE02",
                      "TEMPLATE_BUILDER_TOKEN_SECRET_NODE01", "BWS_ACCESS_TOKEN"],
            declared="TERRAFORM_TOKEN_SECRET_* BWS_ACCESS_TOKEN")
        self.assertEqual(code, 0, err)
        self.assertEqual(values, ["file-tf", "file-tf2", "unset", "file-bws"])

    def test_the_callers_own_environment_still_passes(self):
        code, values, err = self.run_recipe("CLOUDFLARE_TOKEN=file-token\n", ["CLOUDFLARE_TOKEN"],
                                            CLOUDFLARE_TOKEN="caller-token")
        self.assertEqual((code, values), (0, ["caller-token"]), err)

    def test_nothing_passes_the_whole_file(self):
        """There was a switch for macOS's own make, before such targets ran only in the toolbox (core#310)."""
        for how in ({"GRUMPYLAB_ENV_ALL": "1"}, {"arguments": ["GRUMPYLAB_ENV_ALL=1"]}, {}):
            with self.subTest(how=how):
                code, values, err = self.run_recipe("SOMETHING_ELSE=file-other\n", ["SOMETHING_ELSE"], **how)
                self.assertEqual((code, values), (0, ["unset"]), err)

    @filters
    def test_a_caller_cannot_widen_a_declaration(self):
        content = "TERRAFORM_TOKEN_SECRET_NODE01=file-tf\nTEMPLATE_BUILDER_TOKEN_SECRET_NODE01=file-tb\n"
        names = ["TERRAFORM_TOKEN_SECRET_NODE01", "TEMPLATE_BUILDER_TOKEN_SECRET_NODE01"]
        widen = "TERRAFORM_TOKEN_SECRET_* TEMPLATE_BUILDER_TOKEN_SECRET_*"
        for declared, expected in (("", ["unset", "unset"]), ("TERRAFORM_TOKEN_SECRET_*", ["file-tf", "unset"])):
            for how in ({"GRUMPYLAB_SECRETS": widen}, {"arguments": [f"GRUMPYLAB_SECRETS={widen}"]}):
                with self.subTest(declared=declared, how=how):
                    code, values, err = self.run_recipe(content, names, declared, **how)
                    self.assertEqual((code, values), (0, expected), err)

    def test_empty_key_paths_use_defaults_and_private_key_argument_is_current(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            shutil.copyfile(ROOT / "Makefile.venv", root / "Makefile.venv")
            # The keys and .env follow the configuration's checkout: this fake one is it.
            (root / "grumpylab-config.yaml").write_text("example: false\n")
            catalog = Path("metadata/config/shared/secrets-manager-catalog.yaml")
            (root / catalog).parent.mkdir(parents=True)
            shutil.copy(configuration.TEST_DATA / catalog, root / catalog)
            (root / ".env").write_text(
                "GRUMPYLAB_KEY_DIR=\nANSIBLE_PRIVATE_KEY_FILE=\n"
                "ANSIBLE_PUBLIC_KEY_FILE=\nTEMPLATE_SSHKEY=\n"
            )
            (root / "test.mk").write_text(
                "verify-key-paths:\n"
                '\t@test "$${ANSIBLE_PRIVATE_KEY_FILE}" = "$(WORKDIR)/secrets/runtime/ansible-automation.key"\n'
                '\t@test "$${TEMPLATE_SSHKEY}" = "$(WORKDIR)/secrets/runtime/ansible-automation.pub"\n'
            )
            result = subprocess.run(
                ["make", "--no-print-directory", "-f", str(ROOT / "Makefile"), "-f", "test.mk", "verify-key-paths"],
                cwd=root,
                env={**configuration.child_env(GRUMPYLAB_CONFIG_DIR=str(root)), **configuration.tested_core(root),
                     "TMPDIR": os.environ.get("TMPDIR", str(root))},
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0)


class PerNodeEnvironmentTests(unittest.TestCase):
    """Per-node names are kept by pattern: the caller's value wins over a make assignment for any node."""

    NAMES = ("PROXMOX_API_URL_NODE04", "AGENT_RO_TOKEN_ID_NODE04", "AGENT_RO_TOKEN_SECRET_NODE04",
             "HOST_KEY_READER_TOKEN_SECRET_NODE04", "SANDBOX_OPERATOR_TOKEN_SECRET_NODE04",
             "TEMPLATE_BUILDER_TOKEN_SECRET_NODE04", "TERRAFORM_TOKEN_SECRET_NODE04")

    def run_make(self, env_file, inherited, name, expected):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copyfile(ROOT / "Makefile.venv", root / "Makefile.venv")
            (root / ".env").write_text(env_file)
            (root / "test.mk").write_text(
                f"{name} = from-makefile\nexport {name}\n"
                f'verify-env:\n\t@test "$${{{name}-unset}}" = "$${{EXPECTED}}"\n')
            return subprocess.run(
                ["make", "--no-print-directory", "-f", str(ROOT / "Makefile"), "-f", "test.mk", "verify-env"],
                cwd=root,
                env={**configuration.child_env(),
                     "TMPDIR": os.environ.get("TMPDIR", str(root)),
                     "EXPECTED": expected, **inherited},
                capture_output=True,
                check=False,
            )

    def test_environment_wins_over_a_make_assignment_for_any_node(self):
        for name in self.NAMES:
            with self.subTest(name=name):
                result = self.run_make(f"{name}=file-value\n", {name: "direct-$(bad)-$value"},
                                       name, "direct-$(bad)-$value")
                self.assertEqual(result.returncode, 0, result.stderr.decode())

    def test_placeholder_or_empty_environment_is_not_kept(self):
        name = "TERRAFORM_TOKEN_SECRET_NODE04"
        for inherited in ("", "replace-me", "your-token-here"):
            with self.subTest(inherited=inherited):
                result = self.run_make("", {name: inherited}, name, "from-makefile")
                self.assertEqual(result.returncode, 0, result.stderr.decode())

    def test_the_makefile_names_no_node(self):
        makefile = (ROOT / "Makefile").read_text()
        operator_vars = makefile.split("OPERATOR_ENV_VARS :=", 1)[1].split("\n\n", 1)[0]
        self.assertNotRegex(operator_vars, r"_TOKEN_(ID|SECRET)_[A-Z]|PROXMOX_API_URL_[A-Z]")


class OldMakeTests(unittest.TestCase):
    """The make of macOS, 3.81, reads the Makefile too: for the targets that run on the host (core#585)."""

    @staticmethod
    def refused(text):
        """The target lines that give a variable with `private` and `:=`, for which make 3.81 says "multiple target patterns".

        It doesn't know `private`, so it takes the second colon for that of a static pattern."""
        lines = [line for line in re.sub(r"\\\n\s*", " ", text).splitlines() if not line.startswith(("\t", "#"))]
        # Up to the first =, which is the assignment's own.
        given = [(line, re.match(r"[^=]*?[^:=\s][^=:]*:(?![:=])([^=]*)=", line)) for line in lines]
        return [line for line, match in given if match and re.search(r"\bprivate\b", match[1]) and match[1].endswith(":")]

    def test_the_makefile_has_no_line_that_stops_it(self):
        for name in ("Makefile", "Makefile.venv"):
            self.assertEqual(self.refused((ROOT / name).read_text()), [], "give the value a variable of its own with :=, and name that one here with =")

    def test_what_a_target_alone_gets_is_skipped_there(self):
        """It works such a value out for every target while it reads the file, and one may ask for the key folder."""
        text = re.sub(r"\\\n\s*", " ", (ROOT / "Makefile").read_text())
        elsewhere = re.sub(r"^ifeq \(\$\(filter 3\.80 3\.81,\$\(MAKE_VERSION\)\),\)\n.*?^endif$", "", text, flags=re.M | re.S)
        self.assertNotEqual(elsewhere, text)
        self.assertEqual([line for line in elsewhere.splitlines() if re.match(r"[^\t#=]*:\s*(export\s+)?private\s", line)], [])

    def test_what_counts(self):
        for line in ("a b: private export X := 1", "a: export private X := 1", "a: private X ::= 1", "a:private X:=1", "$(LIST): private X := $(Y)", "a b: \\\n\tprivate export X := $(abspath $(X))"):
            self.assertEqual(len(self.refused(line + "\n")), 1, line)
        for line in ("a: private export X = 1", "a: private export X = $(Y:=.o)", "a: export X := 1", "private := 1", "PRIVATE_DIR := a", "private_x := $(a)", "a: b private\n\tX := 1", "# a: private X := 1"):
            self.assertEqual(self.refused(line + "\n"), [], line)

    @filters
    def test_the_agents_key_path_reaches_the_certificates_targets_alone(self):
        targets = [f"certificates-{name}" for name in ("get", "put", "put-files", "check", "bootstrap")]
        others = ["certificates-collection", "ansible-keys-prepare", "podman-converge"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copyfile(ROOT / "Makefile.venv", root / "Makefile.venv")
            # Recipes that only say what they get, in place of the real ones.
            (root / "say.mk").write_text(f"{' '.join(targets + others)}:\n\t@echo \"$@ $${{AGENT_RW_SSH_PRIVATE_KEY_FILE-unset}}\"\n")
            result = subprocess.run(["make", "--no-print-directory", "-f", str(ROOT / "Makefile"), "-f", "say.mk", *targets, "podman-converge"],
                                    cwd=root, capture_output=True, text=True, check=False,
                                    # Invented, so that nothing is fetched.
                                    env={**configuration.child_env(), "TMPDIR": os.environ.get("TMPDIR", str(root)), "ANSIBLE_PRIVATE_KEY_B64": "eA==", "CERT_GET_PUT_DNS_TOKEN": "x"})
            self.assertEqual(result.returncode, 0, result.stderr)
            said = dict(line.split(" ", 1) for line in result.stdout.splitlines() if line.split(" ")[0] in targets + others)
            self.assertRegex(said[targets[0]], r"^/\S+/agent-rw\.key$")
            self.assertEqual({name: said[name] for name in targets}, dict.fromkeys(targets, said[targets[0]]))
            self.assertEqual({name: said[name] for name in others}, dict.fromkeys(others, "unset"))


class MakeTargetDefaultTests(unittest.TestCase):
    def make(self, *args):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copyfile(ROOT / "Makefile.venv", root / "Makefile.venv")
            return subprocess.run(
                ["make", "--no-print-directory", "-f", str(ROOT / "Makefile"), *args],
                cwd=root,
                env={**configuration.child_env(),
                     "TMPDIR": os.environ.get("TMPDIR", str(root))},
                capture_output=True,
                text=True,
                check=False,
            )

    def test_proxmox_access_bootstrap_needs_a_named_limit(self):
        result = self.make("proxmox-access-bootstrap")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Usage: make proxmox-access-bootstrap PROXMOX_ACCESS_LIMIT=NODE", result.stderr)
        self.assertNotIn("ansible-playbook", result.stdout + result.stderr)

    def test_proxmox_access_bootstrap_takes_the_named_limit(self):
        result = self.make("-n", "proxmox-access-bootstrap", "PROXMOX_ACCESS_LIMIT=node01")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--limit "node01"', result.stdout)

    def test_the_private_zone_import_target_is_gone(self):
        result = self.make("-n", "dns-import-private")
        self.assertNotEqual(result.returncode, 0)


class AutomationKeyTests(unittest.TestCase):
    """ansible-keys-prepare takes the key file or ANSIBLE_PRIVATE_KEY_B64, not the retired raw name."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.key = self.root / "secrets/runtime/ansible-automation.key"
        self.key.parent.mkdir(parents=True)
        # The keys follow the configuration's checkout: this fake one is it.
        (self.root / "grumpylab-config.yaml").write_text("example: false\n")
        catalog = Path("metadata/config/shared/secrets-manager-catalog.yaml")
        (self.root / catalog).parent.mkdir(parents=True)
        shutil.copy(configuration.TEST_DATA / catalog, self.root / catalog)

    def prepare(self, env_text, public="ANSIBLE_PUBLIC_KEY='ssh-ed25519 AAAA test'\n"):
        shutil.copyfile(ROOT / "Makefile.venv", self.root / "Makefile.venv")
        (self.root / ".env").write_text(env_text + public)
        return subprocess.run(
            ["make", "--no-print-directory", "-f", str(ROOT / "Makefile"), "ansible-keys-prepare"],
            cwd=self.root,
            env={**configuration.child_env(GRUMPYLAB_CONFIG_DIR=str(self.root)),
                 "HOME": "/nonexistent",
                 "TMPDIR": os.environ.get("TMPDIR", str(self.root))},
            capture_output=True,
            text=True,
            check=False,
        )

    def test_base64_key_is_written(self):
        material = "fake key line 1\nfake key line 2\n"
        result = self.prepare(f"ANSIBLE_PRIVATE_KEY_B64={base64.b64encode(material.encode()).decode()}\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.key.read_text(), material)
        self.assertEqual(self.key.stat().st_mode & 0o777, 0o600)

    def test_existing_key_file_is_kept(self):
        self.key.write_text("existing\n")
        result = self.prepare("ANSIBLE_PRIVATE_KEY=leftover\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.key.read_text(), "existing\n")

    def test_a_missing_public_half_is_derived(self):
        made = self.root / "made"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "x", "-f", str(made)], check=True)
        result = self.prepare(f"ANSIBLE_PRIVATE_KEY_B64={base64.b64encode(made.read_bytes()).decode()}\n", public="")
        self.assertEqual(result.returncode, 0, result.stderr)
        public = self.key.with_suffix(".pub")
        self.assertEqual(public.read_text().split()[:2], made.with_suffix(".pub").read_text().split()[:2])
        self.assertEqual(public.stat().st_mode & 0o777, 0o644)

    def test_a_public_half_that_cannot_be_derived_leaves_no_file(self):
        self.key.write_text("not a key\n")
        result = self.prepare("", public="")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("can't be derived", result.stderr)
        self.assertFalse(self.key.with_suffix(".pub").exists())

    def test_terraform_gets_the_public_half_without_a_step_by_hand(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        self.addCleanup(sys.path.remove, str(ROOT / "scripts"))
        from operator_env import recipe_environment

        def variable(file_values, caller=None, command=()):
            return recipe_environment(caller or {}, {"GRUMPYLAB_KEY_DIR": str(self.key.parent), **file_values},
                                      self.root, add_secrets=lambda *_: None, command=command).get("TF_VAR_ssh_public_key")

        self.assertIsNone(variable({}))
        self.key.with_suffix(".pub").write_text("ssh-ed25519 AAAA file\n")
        self.assertEqual(variable({}), "ssh-ed25519 AAAA file")
        # Every recipe line comes through here, make help's hundred too: only the command that needs it warns.
        for bad in (b"\xff\xfe\x00", b"not a key"):
            self.key.with_suffix(".pub").write_bytes(bad)
            for command, warnings in ((["-c", "echo help"], 0), (["-c", "python3 scripts/private-tf plan"], 1)):
                with contextlib.redirect_stderr(io.StringIO()) as warned:
                    self.assertIsNone(variable({}, command=command))
                self.assertEqual(warned.getvalue().count("is not a readable public key"), warnings)
        self.assertEqual(variable({"ANSIBLE_PUBLIC_KEY": "ssh-ed25519 AAAA env"}), "ssh-ed25519 AAAA env")
        self.assertEqual(variable({"TF_VAR_ssh_public_key": "ssh-ed25519 AAAA set"}), "ssh-ed25519 AAAA set")
        self.assertEqual(variable({}, {"TF_VAR_ssh_public_key": "ssh-ed25519 AAAA caller"}), "ssh-ed25519 AAAA caller")

    def test_the_private_key_is_never_open_to_others(self):
        _, body = (ROOT / "Makefile").read_text().split("\nansible-keys-prepare:\n", 1)
        self.assertLess(body.index("umask 077"), body.index("base64 --decode >"))

    def test_retired_raw_name_is_not_read(self):
        result = self.prepare("ANSIBLE_PRIVATE_KEY=leftover-value\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ANSIBLE_PRIVATE_KEY_B64", result.stderr)
        self.assertNotIn("leftover-value", result.stdout + result.stderr)
        self.assertFalse(self.key.exists())


class WorktreeEnvironmentTests(unittest.TestCase):
    """A worktree under .claude/worktrees loads the main checkout's .env unless it has its own."""

    def run_in(self, cwd, expected_token):
        shutil.copyfile(ROOT / "Makefile.venv", cwd / "Makefile.venv")
        (cwd / "test.mk").write_text(
            # A prefix: passed when there, never fetched, so the test needs no Bitwarden.
            declare("verify-env-file: private export GRUMPYLAB_SECRETS = INTERNAL_DNS_KEY_SECRET*")
            + "verify-env-file:\n"
            '\t@test "$${INTERNAL_DNS_KEY_SECRET-unset}" = "$${EXPECTED_TOKEN}"\n'
        )
        return subprocess.run(
            ["make", "--no-print-directory", "-f", str(ROOT / "Makefile"), "-f", "test.mk", "verify-env-file"],
            cwd=cwd,
            env={**configuration.child_env(GRUMPYLAB_CONFIG_DIR=str(self.main)), **self.core,
                 "TMPDIR": os.environ.get("TMPDIR", str(cwd)),
                 "EXPECTED_TOKEN": expected_token},
            capture_output=True,
            check=False,
        )

    def setUp(self):
        # Resolved: make's CURDIR and Path.cwd() resolve symlinks (macOS /var -> /private/var).
        self.main = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.main)
        (self.main / ".env").write_text("INTERNAL_DNS_KEY_SECRET=main-token\n")
        # The keys and .env follow the configuration's checkout: this fake one is it.
        (self.main / "grumpylab-config.yaml").write_text("example: false\n")
        self.core = configuration.tested_core(self.main)
        self.worktree = self.main / ".claude" / "worktrees" / "stream"
        self.worktree.mkdir(parents=True)
        # For the keys the variable names the worktree itself, where an empty folder is left over.
        (self.worktree / "grumpylab-config.yaml").write_text("example: false\n")
        configuration.tested_core(self.worktree)
        (self.worktree / "secrets/runtime").mkdir(parents=True)

    def test_worktree_without_env_uses_main_checkout_env(self):
        result = self.run_in(self.worktree, "main-token")
        self.assertEqual(result.returncode, 0, result.stderr.decode())

    def test_worktree_env_wins(self):
        (self.worktree / ".env").write_text("INTERNAL_DNS_KEY_SECRET=worktree-token\n")
        result = self.run_in(self.worktree, "worktree-token")
        self.assertEqual(result.returncode, 0, result.stderr.decode())

    def key_path(self, cwd):
        shutil.copyfile(ROOT / "Makefile.venv", cwd / "Makefile.venv")
        (cwd / "print.mk").write_text("print-key:\n\t@echo '$(AGENT_RW_SSH_PRIVATE_KEY_FILE)'\n")
        result = subprocess.run(
            ["make", "--no-print-directory", "-f", str(ROOT / "Makefile"), "-f", "print.mk", "print-key"],
            cwd=cwd,
            # No fetched set, so that an agent host's own set doesn't decide (tests/test_agent_secrets.py covers it).
            env={**configuration.child_env(GRUMPYLAB_CONFIG_DIR=str(cwd)), **self.core,
                 "TMPDIR": os.environ.get("TMPDIR", str(cwd)),
                 "GRUMPYLAB_AGENT_SECRETS": str(cwd / "no-fetched-set")},
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        return result.stdout.decode().strip()

    def test_worktree_without_secrets_uses_main_checkout_keys(self):
        self.assertEqual(self.key_path(self.worktree), f"{self.main}/secrets/runtime/agent-rw.key")

    def test_main_checkout_uses_its_own_key_folder(self):
        self.assertEqual(self.key_path(self.main), f"{self.main}/secrets/runtime/agent-rw.key")

    def automation_key(self, cwd):
        shutil.copyfile(ROOT / "Makefile.venv", cwd / "Makefile.venv")
        (cwd / "print.mk").write_text('print-automation-key:\n\t@echo "$${ANSIBLE_PRIVATE_KEY_FILE}"\n')
        result = subprocess.run(
            ["make", "--no-print-directory", "-f", str(ROOT / "Makefile"), "-f", "print.mk", "print-automation-key"],
            cwd=cwd,
            env={**configuration.child_env(GRUMPYLAB_CONFIG_DIR=str(cwd)), **self.core,
                 "TMPDIR": os.environ.get("TMPDIR", str(cwd))},
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        return result.stdout.decode().strip()

    def test_worktree_without_secrets_uses_main_checkout_automation_key(self):
        self.assertEqual(self.automation_key(self.worktree),
                         f"{self.main}/secrets/runtime/ansible-automation.key")

    def test_main_checkout_automation_key_is_its_own(self):
        self.assertEqual(self.automation_key(self.main), f"{self.main}/secrets/runtime/ansible-automation.key")

    def test_other_directories_do_not_fall_back(self):
        other = self.main / "elsewhere"
        other.mkdir()
        result = self.run_in(other, "unset")
        self.assertEqual(result.returncode, 0, result.stderr.decode())


if __name__ == "__main__":
    unittest.main()
