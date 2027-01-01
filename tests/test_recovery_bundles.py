"""recovery-bundles: bundles of the configuration, the core and the collection, and their check."""

import contextlib
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import io
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
_loader = SourceFileLoader("recovery_bundles", str(ROOT / "scripts/recovery-bundles"))
rb = module_from_spec(spec_from_loader("recovery_bundles", _loader))
_loader.exec_module(rb)

ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.org",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.org", "GIT_CONFIG_GLOBAL": os.devnull}


def run(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, env=ENV, check=True, capture_output=True, text=True).stdout.strip()


def repo(path: Path, files: dict[str, str]) -> str:
    path.mkdir(parents=True)
    run("init", "--quiet", "-b", "main", cwd=path)
    for name, text in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text)
    run("add", ".", cwd=path)
    run("commit", "--quiet", "-m", "first", cwd=path)
    return run("rev-parse", "HEAD", cwd=path)


class RecoveryBundlesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        patcher = mock.patch.dict(os.environ, {k: v for k, v in ENV.items() if k.startswith("GIT_")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.collection = self.tmp / "src" / rb.COLLECTION
        repo(self.collection, {"galaxy.yml": "name: cert_get_put\n"})
        self.core = self.tmp / "src/core"
        self.core_ref = repo(self.core, {rb.CORE_REQUIREMENTS: (
            f"collections:\n  - name: file://{self.collection}\n    type: git\n    version: main\n")})
        (self.core / "later").write_text("after core.ref\n")
        run("add", ".", cwd=self.core)
        run("commit", "--quiet", "-m", "later", cwd=self.core)
        self.config = self.tmp / "src/config"
        repo(self.config, {rb.CORE_REF: self.core_ref + "\n", "hosts.yaml": "lab facts\n"})
        self.out = self.tmp / "offline/bundles"

    def create(self):
        return rb.create(self.core, self.config, self.out, ref="HEAD")

    def test_bundles_are_made_and_whole(self):
        lines = self.create()
        self.assertEqual(lines[0], f"core.ref {self.core_ref}")
        self.assertEqual(sorted(p.name for p in self.out.iterdir()),
                         sorted(["MANIFEST", "SHA256SUMS", "config.bundle", "core.bundle", f"{rb.COLLECTION}.bundle"]))
        for path in self.out.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o600, path.name)
        self.assertEqual(self.out.stat().st_mode & 0o777, 0o700)
        self.assertEqual(rb.check(self.out), [])
        # A clone of a bundle checks out main, with the files.
        clone = self.tmp / "restored"
        run("clone", "--quiet", str(self.out / "config.bundle"), str(clone), cwd=self.tmp)
        self.assertEqual(run("branch", "--show-current", cwd=clone), "main")
        self.assertEqual((clone / rb.CORE_REF).read_text().strip(), self.core_ref)
        # The checkouts gained no ref.
        self.assertEqual(run("for-each-ref", "--format=%(refname)", cwd=self.core), "refs/heads/main")

    def test_a_changed_bundle_is_found(self):
        self.create()
        with (self.out / "core.bundle").open("ab") as handle:
            handle.write(b"x")
        self.assertIn("core.bundle: checksum differs from SHA256SUMS", rb.check(self.out))

    def test_a_core_without_core_ref_is_refused(self):
        (self.config / rb.CORE_REF).write_text("0" * 40 + "\n")
        run("commit", "--quiet", "-am", "a core.ref the core lacks", cwd=self.config)
        with self.assertRaisesRegex(rb.BundleError, "core.ref|0000000"):
            self.create()

    def test_the_folder_must_be_outside_every_checkout_or_ignored_and_empty(self):
        with self.assertRaisesRegex(rb.BundleError, "inside the checkout .* not ignored"):
            rb.create(self.core, self.config, self.config / "bundles", ref="HEAD")
        (self.core / ".gitignore").write_text("/recovery-bundles/\n")
        rb.create(self.core, self.config, self.core / "recovery-bundles", ref="HEAD")
        self.assertEqual(rb.check(self.core / "recovery-bundles"), [])
        self.out.mkdir(parents=True)
        (self.out / "old").write_text("x")
        with self.assertRaisesRegex(rb.BundleError, "not empty"):
            self.create()

    def test_a_folder_that_stays_in_the_container_is_refused(self):
        marker, host = self.tmp / "containerenv", {Path("/"), self.core.resolve(), self.config.resolve()}
        marker.write_text("")
        inside, outside = self.tmp / "elsewhere/bundles", self.core / "recovery-bundles"
        with mock.patch.object(rb.os.path, "ismount", lambda path: Path(path) in host):
            for folder, stays in ((inside, True), (outside, False), (self.config / "bundles", False)):
                with self.subTest(folder):
                    self.assertIs(rb.stays_in_container(folder, self.core, self.config, (str(marker),)), stays)
                    # On the host itself every folder is the host's.
                    self.assertFalse(rb.stays_in_container(folder, self.core, self.config, (str(self.tmp / "no"),)))
            # A checkout that is itself only in the container is no way out.
            host.remove(self.core.resolve())
            self.assertTrue(rb.stays_in_container(outside, self.core, self.config, (str(marker),)))

    def test_the_command_refuses_it_before_it_writes_anything(self):
        said = io.StringIO()
        with mock.patch.object(rb, "stays_in_container", lambda *_: True), contextlib.redirect_stderr(said):
            for command in ("create", "check"):
                self.assertEqual(rb.main([command, str(self.out)]), 1)
        self.assertIn("where the host never sees it", said.getvalue())
        self.assertFalse(self.out.exists())

    def test_the_configuration_s_pin_wins(self):
        pinned = run("rev-parse", "HEAD", cwd=self.collection)
        run("commit", "--quiet", "--allow-empty", "-m", "newer", cwd=self.collection)
        path = self.config / rb.REQUIREMENTS
        path.parent.mkdir(parents=True)
        path.write_text(f"collections:\n  - name: file://{self.collection}\n    type: git\n    version: {pinned}\n")
        self.assertNotIn(f"{rb.COLLECTION} main {pinned}", "\n".join(self.create()), "an uncommitted pin counts")
        shutil.rmtree(self.out)
        run("add", rb.REQUIREMENTS, cwd=self.config)
        run("commit", "--quiet", "-m", "pin", cwd=self.config)
        lines = self.create()
        self.assertIn(f"{rb.COLLECTION} main {pinned} {run('show', '--no-patch', '--format=%cI', pinned, cwd=self.collection)}", lines)
        self.assertEqual(rb.check(self.out), [])

    def test_a_bundle_behind_its_remote_is_said(self):
        clone = self.tmp / "clone"
        run("clone", "--quiet", str(self.core), str(clone), cwd=self.tmp)
        self.assertIn("the remote's main is the same", rb.compared("core", clone))
        run("commit", "--quiet", "--allow-empty", "-m", "newer", cwd=self.core)
        self.assertIn(f"WARNING, the remote's main is {run('rev-parse', 'HEAD', cwd=self.core)}", rb.compared("core", clone))
        run("remote", "set-url", "origin", str(self.tmp / "gone"), cwd=clone)
        self.assertIn("NOT compared", rb.compared("core", clone))


if __name__ == "__main__":
    unittest.main()
