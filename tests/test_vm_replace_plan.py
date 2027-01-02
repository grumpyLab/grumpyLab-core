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
        self.root, self.plans, self.asked, self.fails, self.seen = Path(root), [first, second], [], fails, []

    def plan(self, path, *more):
        self.asked.append(more)
        self.seen.append((Path(path).name, (self.root / "private.tfplan").exists()))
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
            self.assertEqual(self.terraform.seen, [("private.unchecked.tfplan", False)] * 2)  # nothing lies where an apply looks
            self.assertEqual([path.name for path in self.root.iterdir()], ["private.tfplan"])
            self.assertNotIn("own notes", said)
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

    def test_after_an_apply_that_broke_off_the_first_plan_is_kept(self):
        missing, tainted = change(APP, "create"), {**change(APP, "delete", "create", name="app01"), "action_reason": "replace_because_tainted"}
        missing["change"]["after"] = {"name": "app01", "note": SECRET}
        other = change(DB, "update", name="db01")
        for mine, words in ((missing, f"has no VM of this name, as after an apply that broke off once the old one was deleted.\nThe saved plan creates {APP} and changes nothing else"),
                            (tainted, f"marked this VM as tainted, as after an apply that broke off while it was made.\n\nThe saved plan replaces {APP} and changes nothing else")):
            code, said = self.run_it(first=[mine, *CALM[1:]])
            self.assertEqual((code, self.terraform.asked, self.saved.exists()), (0, [()], True), said)
            self.assertIn(words, said)
            code, said = self.run_it(first=[mine, other])
            self.assertEqual((code, self.saved.exists()), (1, False))
            self.assertIn(f"touches more than this VM: {DB}: update", said)
        code, said = self.run_it(first=[REPLACED[0], *CALM[1:]])  # replaced for another reason: a change that somebody has to see
        self.assertEqual((code, self.saved.exists()), (1, False))
        self.assertIn(f"something else is pending; apply or take it back first: {APP}: create and delete", said)

    def test_a_wrong_name_or_an_addition_asks_terraform_nothing(self):
        for name in ("", "app01 db01", "*", "app01;x", "-replace=x", "App01", "app01.lab.example.net", "../x"):
            code, said = self.run_it(name=name)
            self.assertEqual((code, self.terraform.asked, self.saved.exists()), (1, [], False), name)
            self.assertIn("no plan to apply: REPLACE_VM is the name of one VM", said)
        code, said = self.run_it(environment={"TF_CLI_ARGS_plan": "-target=x"})
        self.assertEqual((code, self.terraform.asked, self.saved.exists()), (1, [], False))
        self.assertIn("TF_CLI_ARGS_plan is set", said)

    def test_a_run_that_is_killed_leaves_no_unchecked_plan_where_an_apply_looks(self):
        """After each plan and each look, and just before the checked one gets its place."""
        for step in range(1, 7):
            self.saved.write_text("an earlier plan")
            (self.root / "private.unchecked.tfplan").write_text("of an earlier run that was killed")
            count, child = [0], os.fork()

            def counted(real):
                def work(*given, **more):
                    count[0] += 1
                    if count[0] == step:
                        os._exit(9)
                    return real(*given, **more)
                return work
            if not child:
                terraform = Fake(self.root, {"resource_changes": CALM}, {"resource_changes": REPLACED})
                terraform.read, real = counted(terraform.read), terraform.plan
                terraform.plan = lambda *given: (real(*given), counted(lambda: None)())
                with open(os.devnull, "w") as nowhere, contextlib.redirect_stdout(nowhere), mock.patch.object(VR.os, "replace", counted(os.replace)):
                    VR.main(["private.tfplan"], {"REPLACE_VM": "app01"}, terraform)
                os._exit(0)
            ended = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
            self.assertEqual((ended, self.saved.exists()), (9, False) if step < 6 else (0, True), step)
        self.assertEqual([path.name for path in self.root.iterdir()], ["private.tfplan"])

    def test_an_import_goes_along_with_nothing(self):
        """Terraform calls it "no-op"."""
        imported = change("module.x.y", "no-op", name="x", kind="y")
        imported["change"]["importing"] = {"id": "an-invented-id"}
        code, said = self.run_it(second=[*REPLACED, imported])
        self.assertEqual((code, self.saved.exists()), (1, False))
        self.assertIn("touches more than this VM: module.x.y: import", said)
        code, said = self.run_it(first=[*CALM, imported])
        self.assertIn("something else is pending; apply or take it back first: module.x.y: import", said)
        mine = change(APP, "delete", "create", name="app01")
        mine["change"]["importing"] = {"id": "x"}
        self.assertIn("doesn't replace", self.run_it(second=[mine, *CALM[1:]])[1])

    def test_what_is_only_a_record_is_named(self):
        moved = {**CALM[1], "previous_address": "module.old.vm"}
        code, said = self.run_it(second=[REPLACED[0], moved], output_changes={"addresses": {"actions": ["update"], "after": SECRET}, "same": {"actions": ["no-op"]}})
        self.assertEqual(code, 0, said)
        self.assertIn(f"Only in Terraform's own notes, the plan also changes: {DB} was module.old.vm; the output addresses.", said)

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
                             (["REPLACE_VM="], "python scripts/vm_replace_plan.py private.tfplan"), (["REPLACE_VM=  "], "python scripts/vm_replace_plan.py private.tfplan")):
            done = subprocess.run(["make", "-n", "-f", "-", "tf-plan-private", *more], input=makefile, capture_output=True, text=True, check=True,
                                  env={key: value for key, value in os.environ.items() if key not in ("REPLACE_VM", "MAKEFLAGS", "MAKELEVEL")})
            self.assertEqual(done.stdout.strip(), wanted)


if __name__ == "__main__":
    unittest.main()
