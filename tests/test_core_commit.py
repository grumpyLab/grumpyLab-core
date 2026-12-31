"""A change of a live system needs the core that the configuration was tested with (scripts/checkout_paths.py, Makefile)."""

import contextlib
import io
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import configuration

ROOT = configuration.ROOT
sys.path.insert(0, str(ROOT / "scripts"))
import checkout_paths  # noqa: E402

MAKEFILE = (ROOT / "Makefile").read_text()


def git(folder, *words):
    return subprocess.run(["git", "-C", str(folder), "-c", "user.name=a", "-c", "user.email=a@example.org", *words],
                          check=True, capture_output=True, text=True).stdout.strip()


class CommitTests(unittest.TestCase):
    """The question itself, with a core and a configuration of their own."""

    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.core, self.config = folder / "core", folder / "config"
        self.config.mkdir()
        self.core.mkdir()
        git(self.core, "init", "-q", "-b", "main")
        self.tested = self.commit("one")
        (self.config / "core.ref").write_text(self.tested + "\n")

    def commit(self, text):
        (self.core / "file").write_text(text)
        git(self.core, "add", "file")
        git(self.core, "commit", "-qm", text)
        return git(self.core, "rev-parse", "HEAD")

    def problem(self, named=None):
        return checkout_paths.core_commit_problem(self.config, self.core, named)

    def test_the_tested_commit(self):
        self.assertIsNone(self.problem())
        self.assertIsNone(self.problem(""))

    def test_another_commit_names_both_and_the_way_on(self):
        newer = self.commit("two")
        found = self.problem()
        for text in (newer, self.tested, f"git -C {self.core} checkout --detach {self.tested}", f"CORE_COMMIT={newer}"):
            self.assertIn(text, found)
        # The tested commit may be one that this checkout hasn't fetched yet.
        self.assertLess(found.index(f"git -C {self.core} fetch origin\n"), found.index("checkout --detach"))

    def test_in_the_toolbox_the_commands_name_the_hosts_paths(self):
        newer, outside = self.commit("two"), f"/Users/some one/{self.core.name}"
        with mock.patch.dict(os.environ, {"GRUMPYLAB_HOST_PATHS": f"/elsewhere=/x:{self.core.parent}=/Users/some one"}):
            self.assertIn(f"git -C '{outside}' checkout --detach {self.tested}", self.problem())
            (self.core / "new").write_text("x")
            self.assertIn(f"git -C '{outside}' status", self.problem(newer))
            (self.config / "core.ref").unlink()
            self.assertIn(f"/Users/some one/{self.config.name}/core.ref doesn't hold", self.problem())
        for nothing in ("", "/elsewhere=/x", f"{self.core}-other=/x"):
            with mock.patch.dict(os.environ, {"GRUMPYLAB_HOST_PATHS": nothing}):
                self.assertEqual(checkout_paths.on_host(self.core), str(self.core))

    def test_only_the_commit_that_is_there_can_be_named(self):
        newer = self.commit("two")
        self.assertIsNone(self.problem(newer))
        for wrong in (self.tested, newer[:12], "main", "1"):
            self.assertIn(f"CORE_COMMIT names {wrong}, but the core is at {newer}", self.problem(wrong))

    def test_changes_are_at_no_commit_whatever_is_named(self):
        for change in ("file", "new-role"):
            with self.subTest(change):
                (self.core / change).write_text("changed")
                for named in (None, self.tested):
                    self.assertIn("changed or new files", self.problem(named))
                git(self.core, "stash", "-qu")

    def test_what_git_ignores_is_no_change(self):
        (self.core / ".git/info/exclude").write_text("ignored\n")
        (self.core / "ignored").write_text("x")
        self.assertIsNone(self.problem())

    def test_a_configuration_that_names_no_commit(self):
        for text in ("", "main\n", self.tested[:12]):
            (self.config / "core.ref").write_text(text)
            self.assertIn("doesn't hold the full commit", self.problem())
        (self.config / "core.ref").unlink()
        self.assertIn("doesn't hold the full commit", self.problem())

    def test_one_checkout_that_holds_both(self):
        self.assertIsNone(checkout_paths.core_commit_problem(self.core, self.core, None))

    def test_a_core_whose_commit_cannot_be_read(self):
        inside = self.core / "inside"
        inside.mkdir()
        for folder in (self.config, inside):
            with self.assertRaisesRegex(checkout_paths.CoreError, "commit can't be read"):
                checkout_paths.core_state(folder)

    def test_a_preview_is_warned_and_goes_on(self):
        err = io.StringIO()
        with mock.patch.object(checkout_paths, "require_core_commit", side_effect=checkout_paths.CoreError("why")):
            with contextlib.redirect_stderr(err):
                checkout_paths.core_commit("preview", str(self.config), "")
            with self.assertRaisesRegex(checkout_paths.CoreError, "nothing was changed: why"):
                checkout_paths.core_commit("change", str(self.config), "")
        self.assertIn("WARNING: this only previews and goes on", err.getvalue())


def listed(name):
    return set(re.findall(r"(?<![\w(-])[a-z][a-z0-9-]+", re.search(rf"^override {name} := ((?:.*\\\n)*.*)", MAKEFILE, re.M)[1]))


def recipes():
    """Each target's own lines."""
    found = {}
    for names, lines in re.findall(r"^([a-z][a-z0-9 -]*?)\s*:(?!=)[^\n]*\n((?:(?:\t|@|#).*\n|.*\\\n)*)", MAKEFILE, re.M):
        for name in names.split():
            found[name] = found.get(name, "") + "".join(line + "\n" for line in lines.split("\n") if line.startswith("\t"))
    return found


class ListTests(unittest.TestCase):
    """The Makefile's lists say what the recipes do."""

    FREE, PLAN, CHECKED = listed("CORE_FREE_TARGETS"), listed("CORE_PLAN_TARGETS"), listed("CORE_CHECKED_TARGETS")
    # A playbook that a free target runs only reads, by its name; this one is the exception, with the reason.
    READS = {"converge-sandbox-host.yml": "the sandbox is where a branch is tried"}

    def test_every_listed_target_is_there_and_in_one_list(self):
        names = set(recipes())
        for one in (self.FREE - {"filter-out", "agent-access-sudo-grant", "agent-access-sudo-revoke"}, self.PLAN, self.CHECKED):
            self.assertEqual(one - names, set())
        self.assertEqual(self.FREE & (self.PLAN | self.CHECKED) | self.PLAN & self.CHECKED, set())

    def test_a_free_target_runs_no_playbook_that_changes_something(self):
        # This one hands its playbooks to sandbox-converge only, by name (test_identity_bring_up.py).
        for name in sorted(self.FREE - {"sandbox-identity-bring-up"}):
            for playbook in re.findall(r"([\w-]+\.yml)", recipes().get(name, "")):
                with self.subTest(target=name, playbook=playbook):
                    self.assertTrue(playbook.startswith(("validate-", "certificates-check")) or playbook in self.READS)

    def test_a_target_that_can_preview_is_one_whose_recipe_does(self):
        found = {name for name, lines in recipes().items() if "ANSIBLE_CHECK" in lines} - self.FREE - {"help"}
        # These start other targets or a script, which take the setting themselves.
        self.assertEqual(self.CHECKED - found, {"foundation-converge", "certificates-bootstrap"} & (self.CHECKED - found))
        self.assertEqual(found - self.CHECKED - self.PLAN, set())

    def test_a_plan_only_plans(self):
        for name in self.PLAN:
            self.assertRegex(recipes()[name], r"\bplan\b|--dry-run|--check", name)


class LimitTests(unittest.TestCase):
    def test_a_limit_that_nothing_would_read_stops_make(self):
        """An old name, LIMIT for a target that takes none, and a service that nobody knows."""
        configuration.live_copy(self)
        old = re.search(r"^OLD_LIMITS := \$\(addsuffix _LIMIT,([A-Z_ ]+)\) FIREWALL_HOST$", MAKEFILE, re.M)[1].split()
        cases = [([target, f"{name}=app01"], f"{name} is called LIMIT now") for name in [*(f"{one}_LIMIT" for one in old), "FIREWALL_HOST"] for target in ("validate", "check")]
        for words, said in [*cases, (["watcher-converge", "LIMIT=app01"], "watcher-converge takes no LIMIT"), *(([*words], "one of: agent-host dns identity ") for words in (["validate"], ["validate", "SERVICE=x"], ["validate", "SERVICE=%"]))]:
            done = subprocess.run(["make", *words], cwd=ROOT, capture_output=True, text=True, check=False)
            self.assertNotEqual(done.returncode, 0, words)
            self.assertIn(said, done.stderr, words)


class MakeTests(unittest.TestCase):
    """Make itself, up to the point where a recipe would start."""

    def setUp(self):
        self.config = configuration.live_copy(self)
        if configuration.OWN:
            self.skipTest("one checkout holds both, so they can't differ")
        self.head = checkout_paths.core_state(ROOT)[0]

    def make(self, *words, ref=None):
        if ref:
            (self.config / "core.ref").write_text(ref + "\n")
        return subprocess.run(["make", "-n", *words], cwd=ROOT, capture_output=True, text=True, env=configuration.child_env())

    def test_a_change_at_another_commit_does_not_start(self):
        for words in (["base-converge", "LIMIT=infra01"], ["dns-apply"], ["podman-converge"], ["podman-deploy", "ANSIBLE_CHECK=1"], ["bws-push"],
                      ["agent-access-sudo-grant"], ["template-build", "TEMPLATE_TARGET=node01"], ["help", "dns-apply"], ["validate", "SERVICE=dns", "dns-apply"],
                      ["sandbox-host-apply"], ["template-build", "TEMPLATE_TARGET=sandbox", "TEMPLATE_ARGS=--force --target node01"],
                      ["template-build", "TEMPLATE_TARGET=sandbox", "TEMPLATE_ARGS=--targ=node01"],
                      ["template-refresh", "TEMPLATE_TARGET=sandbox", "TEMPLATE_ARGS=--all-targets"], ["template-build", "TEMPLATE_TARGET=sandbox node01"]):
            with self.subTest(words=words):
                result = self.make(*words, ref="1" * 40)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("nothing was changed", result.stderr)
                self.assertIn(self.head, result.stderr)

    def test_the_tested_or_the_named_commit_starts(self):
        self.assertEqual(self.make("dns-apply", ref=self.head).returncode, 0)
        self.assertEqual(self.make("dns-apply", f"CORE_COMMIT={self.head}", ref="1" * 40).returncode, 0)
        self.assertNotEqual(self.make("dns-apply", "CORE_COMMIT=" + "2" * 40, ref="1" * 40).returncode, 0)

    def test_reads_previews_and_the_sandbox_go_on(self):
        for words, warned in ((["validate", "SERVICE=dns"], False), (["sandbox-converge"], False), (["template-build", "TEMPLATE_TARGET=sandbox"], False),
                              (["template-build", "TEMPLATE_TARGET=sandbox", "TEMPLATE_ARGS=--force"], False),
                              (["pve-read"], False), (["dns-plan"], True), (["base-converge", "LIMIT=infra01", "ANSIBLE_CHECK=1"], True),
                              (["podman-converge", "ANSIBLE_CHECK=1"], True)):
            with self.subTest(words=words):
                result = self.make(*words, ref="1" * 40)
                self.assertEqual(result.returncode, 0, result.stderr[-600:])
                self.assertEqual("WARNING: this only previews" in result.stderr, warned)


class ScriptTests(unittest.TestCase):
    def test_the_dns_wrapper_asks_by_what_it_passes_on(self):
        config = configuration.live_copy(self)
        if configuration.OWN:
            self.skipTest("one checkout holds both, so they can't differ")
        (config / "core.ref").write_text("1" * 40 + "\n")
        file = str(config / "services/dns/config.yaml")
        for words, asked in ((["apply"], True), (["force", file], True), (["plan", file, "--doit"], True), (["sync", "--do"], True),
                             (["plan"], False), (["plan", file, "--debug"], False), (["validate"], False)):
            with self.subTest(words=words):
                # Without the question it goes on to octoDNS or the DNS primary, which are stubs that fail here.
                result = subprocess.run(["bash", str(ROOT / "scripts/octodns"), "--operator-env-loaded", *words], cwd=ROOT,
                                        capture_output=True, text=True, env={**configuration.child_env(), "GRUMPYLAB_TOOLBOX": "1"})
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual("nothing was changed: the core is at" in result.stderr, asked, result.stderr[-600:])

    def test_what_changes_a_system_without_make_asks_too(self):
        for name in ("octodns", "proxmox-patch-apply", "push-secrets-manager.py"):
            self.assertRegex((ROOT / "scripts" / name).read_text(), r"require_core_commit|core-commit change", name)

    def test_the_toolbox_passes_the_named_commit_on(self):
        self.assertRegex((ROOT / "scripts/toolbox").read_text(), r"(?m)^FORWARD_VARS=\(.*\bCORE_COMMIT\b")


if __name__ == "__main__":
    unittest.main()
