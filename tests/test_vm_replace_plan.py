"""make tf-plan-private REPLACE_VM=NAME: a plan that replaces one VM and nothing else, or none (scripts/vm_replace_plan.py)."""

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import vm_replace_plan as VR  # noqa: E402

APP = 'module.infra_vm_node01["app01"].proxmox_virtual_environment_vm.vm'
DB = "module.db01.proxmox_virtual_environment_vm.vm"
SECRET = "an-invented-value"


def change(address, *actions, name="", kind=VR.VM, **before):
    return {"address": address, "type": kind, "change": {"actions": list(actions), "before": {"name": name, "note": SECRET, **before} if name else None}}


CALM = [change(APP, "no-op", name="app01"), change(DB, "no-op", name="db01"), change("data.x.y", "read", kind="x")]
REPLACED = [change(APP, "delete", "create", name="app01"), *CALM[1:]]


class Fake:
    """Terraform with two prepared plans; a plan is a file, as the real one's."""

    def __init__(self, root, first, second=None, fails=()):
        self.root, self.plans, self.asked, self.fails = Path(root), [first, second], [], fails

    def plan(self, path, *more):
        self.asked.append(more)
        Path(path).write_text(json.dumps(self.plans[len(self.asked) - 1]))
        if len(self.asked) in self.fails:
            raise VR.Refused("Terraform made no plan; the reason is above")

    def read(self, path):
        return json.loads(Path(path).read_text())


class ReplaceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.saved = self.root / "private.tfplan"

    def run_it(self, first=None, second=None, name="app01", fails=(), environment=None, **more):
        self.saved.write_text("an earlier plan")
        self.terraform = Fake(self.root, {"resource_changes": CALM if first is None else first}, {"resource_changes": REPLACED if second is None else second, **more}, fails)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = VR.main(["private.tfplan"], {"REPLACE_VM": name, **(environment or {})}, self.terraform)
        self.assertNotIn(SECRET, out.getvalue())
        return code, out.getvalue()

    def test_one_vm_is_replaced_and_the_plan_is_kept(self):
        for actions in (("delete", "create"), ("create", "delete")):
            code, said = self.run_it(second=[change(APP, *actions, name="app01"), *CALM[1:]])
            self.assertEqual(code, 0, said)
            self.assertEqual(self.terraform.asked, [(), (f"-replace={APP}",)])
            self.assertIn(f"replaces {APP} and changes nothing else", said)
            self.assertEqual(json.loads(self.saved.read_text())["resource_changes"][0]["address"], APP)

    def test_a_plan_that_touches_more_is_refused_and_deleted(self):
        """The ticket's case: a second VM."""
        for more, words in ((change(DB, "update", name="db01"), f"{DB}: update"), (change(DB, "delete", "create", name="db01"), f"{DB}: create and delete"),
                            (change("module.new.x.y", "create", kind="x"), "module.new.x.y: create"), (change(DB, "forget", name="db01"), f"{DB}: forget")):
            with self.subTest(more=more):
                code, said = self.run_it(second=[REPLACED[0], more])
                self.assertEqual((code, self.saved.exists()), (1, False))
                self.assertIn(f"touches more than this VM: {words}", said)
        code, said = self.run_it(action_invocations=[{"address": "action.x.y"}])
        self.assertEqual((code, self.saved.exists()), (1, False))
        self.assertIn("action.x.y", said)

    def test_a_plan_that_does_not_replace_it_is_refused(self):
        for second in (CALM, [change(APP, "update", name="app01")], [change(APP, "delete", name="app01")], [], [REPLACED[0], REPLACED[0]]):
            code, said = self.run_it(second=second)
            self.assertEqual((code, self.saved.exists()), (1, False))
            self.assertIn("doesn't replace", said)

    def test_what_is_refused_before_the_second_plan(self):
        for first, name, words in ((CALM, "app02", "knows no VM called app02"), (CALM, "app0", "knows no VM called app0"),
                                   ([*CALM, change("module.b.vm", "no-op", name="app01")], "app01", "knows 2 VMs called app01"),
                                   ([change(APP, "no-op", name="app01", protection=True)], "app01", "is protected"),
                                   ([change(APP, "create")], "app01", "knows no VM"),
                                   ([CALM[0], change(DB, "update", name="db01")], "app01", f"something else is pending; apply or take it back first: {DB}: update"),
                                   ([change(APP, "update", name="app01")], "app01", "something else is pending")):
            with self.subTest(words=words):
                code, said = self.run_it(first=first, name=name)
                self.assertEqual((code, len(self.terraform.asked), self.saved.exists()), (1, 1, False))
                self.assertIn(words, said)

    def test_a_wrong_name_or_an_addition_asks_terraform_nothing(self):
        for name in ("", "app01 db01", "*", "app01;x", "-replace=x", "App01", "app01.lab.example.net", "../x"):
            code, said = self.run_it(name=name)
            self.assertEqual((code, self.terraform.asked, self.saved.read_text()), (1, [], "an earlier plan"), name)
            self.assertIn("the name of one VM", said)
        code, said = self.run_it(environment={"TF_CLI_ARGS_plan": "-target=x"})
        self.assertEqual((code, self.terraform.asked), (1, []))
        self.assertIn("TF_CLI_ARGS_plan is set", said)

    def test_only_a_plan_file_is_ever_deleted(self):
        other = self.root / "vms.tf"
        other.write_text("kept")
        out = io.StringIO()
        with contextlib.redirect_stderr(out):
            self.assertEqual(VR.main(["vms.tf"], {"REPLACE_VM": "app01"}, Fake(self.root, {})), 1)
        self.assertIn("ends in .tfplan", out.getvalue())
        self.assertEqual(other.read_text(), "kept")

    def test_a_plan_that_fails_or_cannot_be_read_leaves_none(self):
        for fails in ((1,), (2,)):
            code, _ = self.run_it(fails=fails)
            self.assertEqual((code, self.saved.exists()), (1, False))
        for wrong in ({}, {"resource_changes": None}, {"resource_changes": [{"address": "x"}]}, {"resource_changes": REPLACED, "errored": True}):
            with self.assertRaisesRegex(VR.Refused, "can't be read"):
                VR.check(wrong, APP)
        terraform = Fake(self.root, {"resource_changes": CALM}, {"resource_changes": REPLACED})
        with mock.patch.object(terraform, "read", side_effect=[{"resource_changes": CALM}, KeyboardInterrupt]), self.assertRaises(KeyboardInterrupt):
            VR.replace("app01", self.saved, terraform)
        self.assertFalse(self.saved.exists())


class CommandTests(unittest.TestCase):
    def test_the_real_commands(self):
        """A stand-in for terraform on PATH: how it is called, and that its words about a plan aren't repeated."""
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        program = folder / "terraform"
        program.write_text(f"#!/bin/sh\necho \"$@\" >> {folder}/asked\necho \"$TF_VAR_core_dir\" >> {folder}/core\necho '{SECRET}' >&2\n[ -e {folder}/plan.json ] && cat {folder}/plan.json\n")
        program.chmod(program.stat().st_mode | stat.S_IXUSR)
        terraform = VR.Terraform.__new__(VR.Terraform)
        terraform.root, terraform.environment = folder, {**os.environ, "PATH": f"{folder}:{os.environ['PATH']}", "TF_VAR_core_dir": "../core"}
        (folder / "plan.json").write_text('{"resource_changes": []}')
        with mock.patch.dict(os.environ, {"PATH": terraform.environment["PATH"]}):
            self.assertEqual(terraform.read("/x/a.tfplan"), {"resource_changes": []})
            self.assertEqual((folder / "asked").read_text(), f"-chdir={folder} show -json /x/a.tfplan\n")
            self.assertEqual((folder / "core").read_text(), "../core\n")
            for text in ("no json", "[]"):
                (folder / "plan.json").write_text(text)
                with self.assertRaises(VR.Refused) as refused:
                    terraform.read("/x/a.tfplan")
                self.assertNotIn(SECRET, str(refused.exception))
        with mock.patch.object(VR.subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
            terraform.plan("/x/a.tfplan", f"-replace={APP}")
            self.assertEqual(run.call_args.args[0], [sys.executable, str(ROOT / "scripts/private-tf"), "plan", f"-replace={APP}", "-out=/x/a.tfplan"])
            run.return_value.returncode = 1
            with self.assertRaises(VR.Refused):
                terraform.plan("/x/a.tfplan")

    def test_the_guard_rates_the_target_as_before(self):
        loader = importlib.machinery.SourceFileLoader("agent_guard_for_the_plan", str(ROOT / "scripts/agent-guard"))
        guard = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        with mock.patch.dict(sys.modules, {loader.name: guard}):
            loader.exec_module(guard)
            before, now = (guard.decide(f"scripts/toolbox make tf-plan-private{more}") for more in ("", " REPLACE_VM=app01"))
        self.assertEqual((before.permission, before.rule_id), ("ask", "make-live"))
        self.assertEqual(now, before)

    def test_make_calls_it_only_with_a_name(self):
        [recipe] = re.findall(r"(?m)^tf-plan-private: venv\n((?:\t[^\n]*\n)+)", (ROOT / "Makefile").read_text())
        makefile = f"PYTHON := python\nPRIVATE_TF_PLAN ?= private.tfplan\nvenv:\ntf-plan-private: venv\n{recipe}"
        for more, wanted in ((["REPLACE_VM=app01"], "python scripts/vm_replace_plan.py private.tfplan"), ([], "python scripts/private-tf plan -out=private.tfplan"),
                             (["REPLACE_VM="], "python scripts/private-tf plan -out=private.tfplan")):
            done = subprocess.run(["make", "-n", "-f", "-", "tf-plan-private", *more], input=makefile, capture_output=True, text=True, check=True,
                                  env={key: value for key, value in os.environ.items() if key not in ("REPLACE_VM", "MAKEFLAGS", "MAKELEVEL")})
            self.assertEqual(done.stdout.strip(), wanted)


if __name__ == "__main__":
    unittest.main()
