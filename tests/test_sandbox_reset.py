"""sandbox reset looks for other sessions' guests, and proxmox-converge names one node (core#436)."""

import datetime as dt
import importlib.util
from importlib.machinery import SourceFileLoader
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
_loader = SourceFileLoader("sandbox_command", str(ROOT / "scripts/sandbox"))
sandbox = importlib.util.module_from_spec(importlib.util.spec_from_loader("sandbox_command", _loader))
_loader.exec_module(sandbox)

LATER = dt.datetime(2030, 1, 2, 3, 4, tzinfo=dt.timezone.utc)


def guest(name, owner):
    return SimpleNamespace(name=name, owner=owner, expires=LATER)


class ResetTests(unittest.TestCase):
    def check(self, guests=(), status="running", broken=False, fails=None):
        def active():
            if fails:
                raise fails
            return list(guests)
        sandbox.check_reset(SimpleNamespace(status=lambda: {"status": status}), lambda: SimpleNamespace(active=active), "mine", broken)

    def test_an_empty_host_or_only_own_guests_may_be_reset(self):
        self.check()
        self.check([guest("sbx-a", "mine")])

    def test_another_sessions_guest_stops_it(self):
        with self.assertRaisesRegex(sandbox.SandboxError, "sbx-b of other, until 2030-01-02 03:04Z") as caught:
            self.check([guest("sbx-a", "mine"), guest("sbx-b", "other")])
        self.assertNotIn("sbx-a", str(caught.exception))
        with self.assertRaisesRegex(sandbox.SandboxError, "an unknown session"):
            self.check([guest("sbx-c", None)])

    def test_a_host_that_cant_be_asked_stops_it_too(self):
        for problem in (OSError("no route"), RuntimeError("HTTP 500"), sandbox.SandboxError("no token")):
            with self.assertRaisesRegex(sandbox.SandboxError, "add --host-broken"):
                self.check(fails=problem)
            self.check(fails=problem, broken=True)

    def test_no_guest_runs_on_a_host_that_is_off(self):
        self.check(status="stopped", fails=OSError("off"))

    def test_the_command_looks_before_it_rolls_back(self):
        text = (ROOT / "scripts/sandbox").read_text()
        self.assertLess(text.index("                check_reset("), text.index("                reset_host("))
        self.assertTrue(sandbox.parse_args(["reset", "--host-broken"]).host_broken)
        self.assertFalse(sandbox.parse_args(["reset"]).host_broken)


class ProxmoxConvergeTests(unittest.TestCase):
    def test_it_names_one_node(self):
        recipe = (ROOT / "Makefile").read_text().split("\nproxmox-converge:\n")[1]
        check = recipe.splitlines()[0].strip().removeprefix("@")
        self.assertIn("exit 1", check)
        for limit, wanted in (("", 1), ("node01,node02", 1), ("proxmox:!node01", 1), ("node01", 0)):
            done = subprocess.run(["bash", "-c", check.replace("$(PROXMOX_LIMIT)", limit).replace("$$", "$")], capture_output=True, text=True,
                                  env={"PATH": os.environ["PATH"]})
            self.assertEqual(done.returncode, wanted, limit)


if __name__ == "__main__":
    unittest.main()
