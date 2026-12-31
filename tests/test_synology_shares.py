# check-fast: slow (166 s)
"""make storage-shares: the module synology_shares against a stand-in for DSM's `synowebapi`, with invented shares."""

import ast
import contextlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tokenize
import unittest
import unittest.mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
ANSIBLE = ROOT / "orchestration/ansible"
MODULE = ANSIBLE / "plugins/modules/synology_shares.py"
sys.path.insert(0, str(ROOT / "scripts"))
import checkout_paths  # noqa: E402
import storage_config  # noqa: E402

spec = importlib.util.spec_from_file_location("synology_shares_module", MODULE)
shares = importlib.util.module_from_spec(spec)
spec.loader.exec_module(shares)
exports = storage_config.exports  # the role's filters

SYS = {"kerberos": False, "kerberos_integrity": False, "kerberos_privacy": False, "sys": True}
OPTIONS = "no_wdelay,{},insecure_locks,sec={},anonuid=1025,anongid=100"
# It keeps what DSM would, in state.json, and writes the export table anew from its rules after each change, as DSM does.
WEBAPI = '''#!/usr/bin/env python3
import json, os, pathlib, subprocess, sys
here = pathlib.Path({folder!r})
state = json.loads((here / "state.json").read_text())
call = dict(word.split("=", 1) for word in sys.argv[2:])
print("[Line 255] Exec WebAPI", file=sys.stderr)
with open(here / "calls", "a") as file:
    file.write(call["api"].rsplit(".", 1)[-1] + " " + call["method"] + "\\n")

def say(data=None, code=None):
    print(json.dumps({{"error": {{"code": code}}, "httpd_restart": False, "success": False}} if code else {{"data": data, "httpd_restart": False, "success": True}}))
    (here / "state.json").write_text(json.dumps(state))
    sys.exit(1 if code else 0)

def table():
    lines = []
    for name, rules in state["rules"].items():
        words = [r["client"] + "(" + ",".join(["rw" if r["privilege"] == "rw" else "ro", "async" if r["async"] else "sync", "no_wdelay",
                 "no_root_squash" if r["root_squash"] == "root" else "root_squash", "insecure_locks",
                 "sec=" + ":".join(word for key, word in (("sys", "sys"), ("kerberos_integrity", "krb5i")) if r["security_flavor"][key]),
                 "anonuid=" + ("1024" if r["root_squash"] == "admin" else "1025"), "anongid=100"]) + ")" for r in rules]
        if words:
            lines.append(state["shares"][name]["vol_path"] + "/" + name + "\\t" + "\\t".join(words))
    (here / "exports").write_text("\\n" + "\\n".join(lines) + "\\n")

broken = state["broken"].get(call["api"].rsplit(".", 1)[-1] + " " + call["method"])
if broken == "garbage":
    print("Segmentation fault"); sys.exit(0)
if broken == "list":
    say([1])
if isinstance(broken, int):
    say(code=broken)
if call["method"] == "list":
    say({{"shares": list(state["shares"].values()), "total": 1}})
if call["method"] == "load":
    say({{"rule": state["rules"].get(call["share_name"], [])}})
if broken == "nothing":
    say({{}})
if call["method"] == "create":
    info = json.loads(call["shareinfo"])
    btrfs = " btrfs " in [line for line in (here / "mounts").read_text().splitlines() if info["vol_path"] + " " in line][0]
    state["shares"][info["name"]] = {{"name": info["name"], "vol_path": info["vol_path"], "enable_recycle_bin": info["enable_recycle_bin"], "hidden": False,
        "enable_share_cow": info["enable_share_cow"] if btrfs else None, "quota_value": info.get("share_quota", 0) if btrfs else None}}
    state["rules"][info["name"]] = []
    os.mkdir(info["vol_path"] + "/" + info["name"], 0o755)
elif call["method"] == "save":
    state["rules"][call["share_name"]] = json.loads(call["rule"])
what = str(broken or "").split("+")
if "others" in what:
    state["rules"]["vms"][0]["root_squash"] = "guest"
if "settings" in what:
    state["shares"]["vms"]["enable_recycle_bin"] = True
if "restart" in what:
    (here / "proc/77/stat").write_text("77 (nfsd) S 2" + " 0" * 17 + " 9000 0\\n")
if "later" in what:
    subprocess.Popen(["sh", "-c", f"sleep 0.4; echo '77 (nfsd) S 2{{' 0' * 17}} 9000 0' > {{here}}/proc/77/stat"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
if "off" in what:
    (here / "proc/77/stat").write_text("77 (sh) S 2" + " 0" * 17 + " 9000 0\\n")
if "silent" in what:
    state["broken"]["Share list"] = "garbage"
table()
if "killed" in what:  # with the run that asked
    (here / "state.json").write_text(json.dumps(state))
    os.kill(os.getppid(), 9)
    os._exit(0)  # it has written its state, and the test may read that at any moment from now on
say(code=2370) if "fail" in what else say({{}})
'''


def rule(client, access="rw", squash="root", **more):
    return {"async": False, "client": client, "crossmnt": False, "insecure": False, "privilege": access, "root_squash": squash, "security_flavor": {**SYS, **more}}


class Case(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.fast, self.old = str(self.folder / "volume2"), str(self.folder / "volume1")
        for name in ("volume1/temp", "volume2/vms", "proc/77", "proc/12", "proc/self"):
            (self.folder / name).mkdir(parents=True)
        (self.folder / "mounts").write_text(f"/dev/vg1/volume_1 {self.old} ext4 rw 0 0\n/dev/vg1/volume_2 {self.fast} btrfs rw 0 0\n")
        (self.folder / "VERSION").write_text('majorversion="7"\nproductversion="7.4.1"\n')
        (self.folder / "proc/77/stat").write_text("77 (nfsd) S 2" + " 0" * 17 + " 4321 0\n")
        (self.folder / "proc/12/stat").write_text("12 (a (odd) name) S 2" + " 0" * 17 + " 1 0\n")
        (self.folder / "proc/sys/kernel/random").mkdir(parents=True)
        (self.folder / "proc/sys/kernel/random/boot_id").write_text("this-start\n")
        (self.folder / "synowebapi").write_text(WEBAPI.format(folder=str(self.folder)))
        (self.folder / "synowebapi").chmod(0o755)
        self.places = {"webapi": str(self.folder / "synowebapi"), "exports": str(self.folder / "exports"), "mounts": str(self.folder / "mounts"),
                       "version": str(self.folder / "VERSION"), "proc": str(self.folder / "proc"),
                       "keep": str(self.folder / "keep/before.json"), "settle": 0}
        self.state = {"broken": {}, "shares": {
            "vms": {"name": "vms", "vol_path": self.fast, "quota_value": 0, "enable_share_cow": True, "enable_recycle_bin": False},
            "temp": {"name": "temp", "vol_path": self.old, "quota_value": None, "enable_share_cow": None, "enable_recycle_bin": False}},
            "rules": {"vms": [rule("node01.lab.example.net"), rule("bastion01.lab.example.net", kerberos_integrity=True)], "temp": [rule("192.0.2.0/24", squash="guest")]}}
        (self.folder / "exports").write_text(
            f"\n{self.fast}/vms\tnode01.lab.example.net(rw,sync,{OPTIONS.format('no_root_squash', 'sys')})\tbastion01.lab.example.net(rw,sync,{OPTIONS.format('no_root_squash', 'sys:krb5i')})\n"
            f"{self.old}/temp\t192.0.2.0/24(rw,sync,{OPTIONS.format('root_squash', 'sys')})\n")
        self.keep()
        self.pods = {"name": "pods_01", "volume": self.fast, "checksums": True, "mode": "1777", "nfs": [{"client": "192.0.2.80/29", "access": "rw", "root_is": "guest"}]}
        self.scratch = {**self.pods, "name": "scratch_01", "quota_gb": 1, "checksums": False}

    def keep(self):
        (self.folder / "state.json").write_text(json.dumps(self.state))

    def broken(self, **steps):
        """From now on DSM does something else in these steps."""
        self.state = {**self.now(), "broken": {step.replace("_", " "): what for step, what in steps.items()}}
        self.keep()

    def now(self):
        return json.loads((self.folder / "state.json").read_text())

    def calls(self):
        """What it asked DSM to change."""
        path = self.folder / "calls"
        return [line for line in path.read_text().splitlines() if line.split()[1] not in ("list", "load")] if path.exists() else []

    def run_it(self, *wanted, only=(), check=False, versions=("7.4",), follow=()):
        return shares.run(shares.Nas(**self.places), list(wanted), list(only), list(versions), check, list(follow))

    def refused(self, *wanted, **options):
        with self.assertRaises(shares.Refused) as caught:
            self.run_it(*wanted, **options)
        return str(caught.exception)


class MakeTests(Case):
    def test_a_preview_names_everything_and_changes_nothing(self):
        before = self.now()
        changed, said, nfs = self.run_it(self.pods, self.scratch, check=True)
        self.assertTrue(changed)
        self.assertIn("DSM may restart its NFS server when it saves rules", nfs)  # also for a share's first ones
        self.assertEqual(self.run_it({**self.pods, "nfs": []}, check=True)[2], "")
        self.assertEqual([re.sub(r"\d+ GB free", "N GB free", line).replace(str(self.folder), "") for line in said], [
            "would make the share pods_01 on /volume2, which has N GB free, with no quota, checksums and no recycle bin",
            "would give /volume2/pods_01 the mode 1777",
            "would open pods_01 by NFS: 192.0.2.80/29 reads and writes, its root is guest",
            "would make the share scratch_01 on /volume2, which has N GB free, with a quota of 1 GB, no checksums and no recycle bin",
            "would give /volume2/scratch_01 the mode 1777",
            "would open scratch_01 by NFS: 192.0.2.80/29 reads and writes, its root is guest"])
        self.assertEqual((self.calls(), self.now()), ([], before))

    def test_it_makes_one_then_the_other_and_a_second_run_changes_nothing(self):
        lines = (self.folder / "exports").read_text().splitlines()
        changed, said, nfs = self.run_it(self.pods, self.scratch, only=["scratch_01"])
        self.assertEqual((changed, len(said), nfs), (True, 3, "The NFS server was not restarted."))
        self.assertFalse((self.folder / "keep/before.json").exists())
        state = self.now()
        self.assertEqual(state["shares"]["scratch_01"], {"name": "scratch_01", "vol_path": self.fast, "quota_value": 1024, "enable_share_cow": False, "enable_recycle_bin": False, "hidden": False})
        self.assertEqual(state["rules"]["scratch_01"], [rule("192.0.2.80/29", squash="guest")])
        self.assertNotIn("pods_01", state["shares"])
        self.assertEqual(os.stat(f"{self.fast}/scratch_01").st_mode & 0o7777, 0o1777)
        self.assertEqual(self.calls(), ["Share create", "SharePrivilege save"])
        self.assertTrue(set(lines) <= set((self.folder / "exports").read_text().splitlines()))
        self.assertEqual(len(self.run_it(self.pods, self.scratch)[1]), 3)
        self.assertEqual(self.run_it(self.pods, self.scratch), (False, [], ""))
        self.assertEqual(len(self.calls()), 4)
        # What the services have put there since doesn't matter.
        Path(self.fast, "scratch_01", "cache").mkdir()
        self.assertEqual(self.run_it(self.pods, self.scratch), (False, [], ""))

    def test_it_goes_on_after_a_run_that_broke_off(self):
        for broken in ({"SharePrivilege save": 2370}, {"SharePrivilege save": "nothing"}, {"SharePrivilege save": "garbage"}):
            with self.subTest(broken=broken):
                self.setUp()
                self.state["broken"] = broken
                self.keep()
                said = self.refused(self.scratch)
                self.assertIn("did make the share scratch_01", said)
                self.assertIn("Another run goes on from here", said)
                self.state = {**self.now(), "broken": {}}
                self.keep()
                os.chmod(f"{self.fast}/scratch_01", 0o755)  # as if it had ended before the mode
                self.assertEqual([line.split()[1] for line in self.run_it(self.scratch)[1]], ["give", "open"])
                self.assertEqual(self.run_it(self.scratch), (False, [], ""))

    def test_the_way_from_nothing_is_never_opened_before_its_mode(self):
        said = self.run_it(self.scratch, check=True)[1]
        self.assertLess([i for i, line in enumerate(said) if "mode" in line], [i for i, line in enumerate(said) if "by NFS" in line])

    def test_it_says_what_became_of_nfs(self):
        for what, settle, why in (("restart", 0, "DSM restarted its NFS server"), ("later", 5, "DSM restarted its NFS server"), ("", 1, "was not restarted within 1 seconds")):
            with self.subTest(what=what):
                self.setUp()
                self.places["settle"] = settle
                self.broken(SharePrivilege_save=what)
                self.assertIn(why, self.run_it(self.scratch)[2])


class LastLookTests(Case):
    def test_after_a_failed_step_too_and_with_what_became_of_nfs(self):
        for what in ("others+restart+fail", "others+restart"):
            with self.subTest(what=what):
                self.setUp()
                self.broken(SharePrivilege_save=what)
                said = self.refused(self.scratch)
                self.assertIn("the rules of vms have changed: node01.lab.example.net was (reads and writes, root keeps its rights, sys) and is (reads and writes, root is guest, sys)", said)
                self.assertIn("DSM restarted its NFS server", said)
                # What was there before the first change isn't forgotten: the next run says it again, and changes nothing.
                self.broken()
                calls = self.calls()
                for check in (True, False):
                    said = self.refused(self.scratch, check=check)
                    self.assertRegex(said, r"An earlier run of 20\d\d-\d\d-\d\d \d\d:\d\d broke off")
                    self.assertIn("Otherwise than before it: the rules of vms have changed: node01.lab.example.net was (", said)
                    self.assertLess(said.index("Put it right in DSM and run this again"), said.index("delete that file on the NAS"))
                self.assertEqual(self.calls(), calls)
                # Put right by hand, the rule is the last one in DSM's list. That is no change, and the file goes by itself.
                rules = self.state["rules"]["vms"]
                rules.append({**rules.pop(0), "root_squash": "root"})
                self.keep()
                lines = (self.folder / "exports").read_text().splitlines()
                words = [line.replace(",root_squash", ",no_root_squash").split("\t") if "/vms" in line else [line] for line in lines]
                (self.folder / "exports").write_text("\n".join("\t".join([line[0], *reversed(line[1:])]) for line in words) + "\n")
                self.assertIn("broke off, and all other shares are as before it. DSM restarted its NFS server", self.run_it(self.scratch, check=True)[2])
                self.assertTrue((self.folder / "keep/before.json").exists())
                self.run_it(self.scratch)
                self.assertFalse((self.folder / "keep/before.json").exists())

    def test_nfs_that_is_off_is_no_good_end(self):
        self.broken(SharePrivilege_save="off")
        said = self.refused(self.scratch)
        self.assertIn("found all other shares as before, but NFS isn't. Turn it on in DSM", said)
        self.assertIn("NFS is off, and its clients have no storage", said)
        self.assertTrue((self.folder / "keep/before.json").exists())
        self.assertIn("NFS is off", self.refused(self.scratch))
        (self.folder / "proc/77/stat").write_text("77 (nfsd) S 2" + " 0" * 17 + " 9999 0\n")
        self.assertIn("DSM restarted its NFS server", self.run_it(self.scratch)[2])
        self.assertFalse((self.folder / "keep/before.json").exists())
        # Where it was off before, that is said, and no error.
        (self.folder / "proc/77/stat").write_text("77 (sh) S 2" + " 0" * 17 + " 9999 0\n")
        self.assertIn("It was off before, too", self.run_it(self.pods)[2])

    def test_another_start_of_the_nas_and_not_a_clock(self):
        self.assertEqual(shares.about_nfs(["one", 5], ["two", 5], 0), "The NAS itself was restarted since the first change")
        self.assertNotIn("btime", MODULE.read_text())

    def test_a_file_from_before_that_is_not_whole(self):
        self.broken(SharePrivilege_save="others")
        self.refused(self.scratch)
        path = self.folder / "keep/before.json"
        good = json.loads(path.read_text())
        calls = self.calls()
        wrong = ["", '{"shares": {', "null", "{}", "[]", "[1]", '"a text"', "7", *(json.dumps({key: value for key, value in good.items() if key != gone}) for gone in good),
                 *(json.dumps({**good, **change}) for change in ({"shares": {}, "rules": {}}, {"rules": {}}, {"rules": {**good["rules"], "vms": [{}]}}, {"rules": {**good["rules"], "vms": None}},
                                                                 {"lines": {"/x": None}}, {"touching": None}, {"nfs": 5}, {"nfs": []}, {"shares": {**good["shares"], "vms": 1}}))]
        for text in wrong + [None]:
            with self.subTest(text=text):
                if text is None:
                    path.unlink()
                    path.mkdir()
                else:
                    path.write_text(text)
                for check in (True, False):
                    said = self.refused(self.scratch, check=check)
                    self.assertIn("can't be read. Check by hand in DSM: the NFS rules of every other share, first of the one with the VMs' disks; that NFS is on; and that the VMs run", said)
                self.assertTrue(path.exists())
        self.assertEqual(self.calls(), calls)

    def test_a_run_that_was_killed(self):
        for step, what, why in (("SharePrivilege_save", "others+killed", "the rules of vms have changed"), ("Share_create", "settings+killed", "the settings of vms have changed"),
                                ("Share_create", "killed", ""), ("SharePrivilege_save", "killed", "")):
            with self.subTest(step=step, what=what):
                self.setUp()
                self.broken(**{step: what})
                pid = os.fork()
                if not pid:  # the stand-in kills the process that asks it
                    with contextlib.suppress(BaseException):
                        self.run_it(self.scratch)
                    os._exit(1)
                self.assertEqual(os.WTERMSIG(os.waitpid(pid, 0)[1]), 9)
                self.broken()
                if why:
                    said = self.refused(self.scratch)
                    self.assertIn(why, said)
                    self.assertIn(f"{self.folder}/keep/before.json, which remembers it", said)
                    (self.folder / "keep/before.json").unlink()  # a person has looked
                self.run_it(self.scratch)
                self.assertFalse((self.folder / "keep/before.json").exists())
                self.assertEqual(self.run_it(self.scratch), (False, [], ""))

    def test_described_shares_that_were_there_are_looked_at_too(self):
        vms = {"name": "vms", "volume": self.fast, "checksums": True, "mode": "0755", "nfs": [
            {"client": "node01.lab.example.net", "access": "rw", "root_is": "root"}]}
        self.state["rules"]["vms"].pop()
        (self.folder / "exports").write_text((self.folder / "exports").read_text().replace("\tbastion01", "\n#"))
        os.chmod(f"{self.fast}/vms", 0o755)
        self.keep()
        self.broken(SharePrivilege_save="others")
        self.assertIn("the rules of vms have changed", self.refused(vms, self.scratch))

    def test_what_it_made_is_compared_with_its_description_at_the_end(self):
        real = shares.do

        def do(nas, what, share):
            real(nas, what, share)
            if what == "rules":  # DSM thinks again
                state = self.now()
                state["shares"]["scratch_01"]["quota_value"] = 5120
                (self.folder / "state.json").write_text(json.dumps(state))
        with unittest.mock.patch.object(shares, "do", do):
            self.assertIn("scratch_01 has a quota of 5 GB, and not 1 GB", self.refused(self.scratch))

    def test_dsm_does_not_answer_the_last_look(self):
        self.broken(SharePrivilege_save="silent")
        said = self.refused(self.scratch)
        for words in ("The last look got no answer", "scratch_01 is made and open to its clients", "Check by hand in DSM: the NFS rules of every other share", "The NFS server was not restarted"):
            self.assertIn(words, said)
        self.assertTrue((self.folder / "keep/before.json").exists())
        self.assertEqual((self.folder / "keep/before.json").stat().st_mode & 0o777, 0o600)

    def test_a_python_error_in_a_step_is_no_way_past_the_last_look(self):
        def do(*_):
            raise KeyError("something")
        with unittest.mock.patch.object(shares, "do", do):
            said = self.refused(self.scratch)
        self.assertIn("KeyError: 'something'. Done: nothing. The last look found all other shares as before", said)


class FollowTests(Case):
    """The pod layout's shares: their rules are kept as the Podman hosts say."""

    def setUp(self):
        super().setUp()
        self.run_it(self.pods, self.for_hosts(81, 82), follow=["scratch_01"])
        self.others = {name: rules for name, rules in self.now()["rules"].items() if name != "scratch_01"}
        (self.folder / "calls").unlink()

    def for_hosts(self, *numbers, **more):
        return {**self.scratch, "nfs": [{"client": f"192.0.2.{number}", "access": "rw", "root_is": "guest", **more} for number in numbers]}

    def keeps(self, *numbers, **options):
        return self.run_it(self.pods, self.for_hosts(*numbers), follow=["scratch_01"], **options)

    def clients(self):
        return [rule["client"] for rule in self.now()["rules"]["scratch_01"]]

    def test_a_host_more_and_one_that_is_gone(self):
        Path(self.fast, "scratch_01", "cache").mkdir()  # in use
        before = self.now()
        changed, said, nfs = self.keeps(82, 83, check=True)
        self.assertEqual((changed, said), (True, ["would change who may use scratch_01 by NFS: add 192.0.2.83 reads and writes, its root is guest; "
                                                  "take out 192.0.2.81, which loses what it still has mounted there"]))
        self.assertIn("DSM may restart its NFS server when it saves rules", nfs)
        self.assertEqual((self.now(), self.calls()), (before, []))
        changed, said, nfs = self.keeps(82, 83)
        self.assertEqual((changed, len(said), nfs), (True, 1, "The NFS server was not restarted."))
        self.assertEqual((self.clients(), self.calls()), (["192.0.2.82", "192.0.2.83"], ["SharePrivilege save"]))
        self.assertEqual({name: rules for name, rules in self.now()["rules"].items() if name != "scratch_01"}, self.others)
        self.assertEqual(self.keeps(83, 82), (False, [], ""))
        self.assertEqual(len(self.calls()), 1)

    def test_a_rule_with_other_rights_is_set_right(self):
        self.state = self.now()
        self.state["rules"]["scratch_01"][0]["root_squash"] = "root"
        self.keep()
        (self.folder / "exports").write_text((self.folder / "exports").read_text().replace("192.0.2.81(rw,sync,no_wdelay,root_squash", "192.0.2.81(rw,sync,no_wdelay,no_root_squash"))
        self.assertEqual(self.keeps(81, 82, check=True)[1], ["would change who may use scratch_01 by NFS: set 192.0.2.81 right, which has (reads and writes, root keeps its rights, sys): "
                                                             "192.0.2.81 reads and writes, its root is guest"])
        self.keeps(81, 82)
        self.assertEqual({rule["root_squash"] for rule in self.now()["rules"]["scratch_01"]}, {"guest"})

    def test_never_everybody_and_never_another_share(self):
        self.assertIn("which isn't described", self.refused(self.pods, self.for_hosts(), follow=["scratch_01"]))
        self.assertIn("so nothing is added here", self.refused(self.pods, self.for_hosts(81, 82, 83)))
        more = {**self.pods, "nfs": [*self.pods["nfs"], {"client": "app01", "access": "rw", "root_is": "guest"}]}
        self.assertIn("pods_01: it has no rule for app01. It has others", self.refused(more, self.for_hosts(81), follow=["scratch_01"]))
        self.assertEqual(self.calls(), [])

    def test_what_changes_beside_it_or_meanwhile(self):
        self.broken(SharePrivilege_save="others")
        self.assertIn("the rules of vms have changed", self.refused(self.pods, self.for_hosts(81), follow=["scratch_01"]))
        self.setUp()
        real = shares.do

        def do(nas, what, share):
            state = self.now()
            state["rules"]["scratch_01"].append(rule("192.0.2.99", squash="guest"))
            (self.folder / "state.json").write_text(json.dumps(state))
            real(nas, what, share)
        with unittest.mock.patch.object(shares, "do", do):
            self.assertIn("the rules of scratch_01 have changed meanwhile, so nothing is saved over them", self.refused(self.pods, self.for_hosts(81), follow=["scratch_01"]))
        self.assertEqual(self.calls(), [])

    def test_the_list_changed_after_a_run_that_was_killed(self):
        self.broken(SharePrivilege_save="killed")
        pid = os.fork()
        if not pid:
            with contextlib.suppress(BaseException):
                self.keeps(81)
            os._exit(1)
        os.waitpid(pid, 0)
        self.broken()
        said = self.refused(self.pods, self.for_hosts(82, 83), follow=["scratch_01"])
        self.assertIn("If podman_hosts has changed since that run, go back to the list that it had, run this, and change the list after that: scratch_01 may have", said)
        self.assertLess(said.index("go back to the list"), said.index("delete that file"))
        self.keeps(81)  # as it says
        self.keeps(82, 83)
        self.assertEqual(self.clients(), ["192.0.2.82", "192.0.2.83"])

    def test_a_run_that_broke_off_goes_on(self):
        for what in ("nothing", 2370, "garbage"):  # nothing was saved
            with self.subTest(what=what):
                self.setUp()
                self.broken(SharePrivilege_save=what)
                self.assertIn("Another run goes on from here", self.refused(self.pods, self.for_hosts(81), follow=["scratch_01"]))
                self.assertEqual(self.clients(), ["192.0.2.81", "192.0.2.82"])
                self.broken()
                self.keeps(81)
                self.assertEqual((self.clients(), self.keeps(81)), (["192.0.2.81"], (False, [], "")))
        for ends in ("before", "after"):  # killed on either side of the save
            with self.subTest(ends=ends):
                self.setUp()
                pid = os.fork()
                if not pid:
                    with contextlib.suppress(BaseException):
                        if ends == "after":
                            self.broken(SharePrivilege_save="killed")
                        else:
                            shares.do = lambda *_: os._exit(9)
                        self.keeps(81)
                    os._exit(1)
                os.waitpid(pid, 0)
                self.assertTrue((self.folder / "keep/before.json").exists())
                self.broken()
                self.keeps(81)
                self.assertFalse((self.folder / "keep/before.json").exists())
                self.assertEqual((self.clients(), self.keeps(81)), (["192.0.2.81"], (False, [], "")))


class PodmanHostTests(unittest.TestCase):
    """Who may use the pod layout's shares follows from podman_hosts."""

    named = {"pods": {"server": "nas01", "export": "/volume1/pods_01"}, "scratch": {"server": "nas01", "export": "/volume1/other"}}
    hosts = [{"name": "app02", "storage_address": "198.18.2.100"}, {"name": "app01", "storage_address": "198.18.2.81"}]
    given = [{"name": "pods_01", "volume": "/volume1", "mode": "1777"}, {"name": "media", "volume": "/volume1", "mode": "0755", "nfs": [{"client": "old01", "access": "rw", "root_is": "root"}]}]

    def test_each_of_them_and_nobody_else(self):
        found = exports.with_podman_hosts(self.given, self.named, self.hosts, ["app02", "app01"])
        self.assertEqual(found[0]["nfs"], [{"client": f"198.18.2.{number}", "access": "rw", "root_is": "guest"} for number in (81, 100)])
        self.assertEqual((found[1], shares.share_errors(found)), (self.given[1], []))
        self.assertEqual(exports.pod_shares(self.given, self.named), ["pods_01"])
        self.assertEqual(exports.with_podman_hosts(self.given, {}, [], []), self.given)  # none of them is described

    def test_what_is_refused(self):
        both = ["app01", "app02"]
        for given, group, why in ((self.given, [*both, "app09"], "app09 is in podman_hosts and has no storage_address"), (self.given, [], "pods_01 would be open to nobody"),
                                  ([{**self.given[0], "nfs": []}], both, "Take nfs out of its entry"),
                                  (self.given, ["app01"], "app02 is described in hosts/podman/hosts.yaml and isn't in podman_hosts of the inventory, so pods_01 would be closed to it")):
            with self.subTest(why=why), self.assertRaisesRegex(ValueError, why):
                exports.with_podman_hosts(given, self.named, self.hosts, group)
        with self.assertRaisesRegex(ValueError, "app01 is in podman_hosts and has no storage_address"):
            exports.with_podman_hosts(self.given, self.named, [{"name": "app01", "address": "192.0.2.3"}], ["app01"])

    def test_an_export_that_is_written_in_another_way(self):
        for export in ("/volume1/pods_01/", "/volume1//pods_01", "/volume1/Pods_01", "/Volume1/pods_01"):
            with self.subTest(export=export):
                self.assertEqual(exports.pod_share_problems(self.given, {"pods": {"server": "nas01", "export": export}}, self.hosts, ["app01", "app02"]),
                                 [f"podman_pod_shares: the export of pods is {export}, and the described share is /volume1/pods_01. Write it in the same way"])
        self.assertEqual(exports.pod_share_problems(self.given, {"pods": {"server": "nas01", "export": "/volume1/by-hand"}}, [], []), [])


class RefusalTests(Case):
    def test_nothing_is_made_when_one_thing_is_wrong(self):
        quota = 10 ** 9
        Path(self.fast, "lost").mkdir()
        for wanted, why in (({"volume": self.old}, "is ext4, and DSM has quotas and checksums only on Btrfs"), ({"volume": f"{self.folder}/volume9"}, "there is no volume"),
                            ({"quota_gb": quota}, "less than its quota of"), ({"name": "lost"}, "is there, and is no share"),
                            ({"name": "VMS"}, "DSM takes for the same name as VMS")):
            with self.subTest(wanted=wanted):
                self.assertIn(why, self.refused(self.pods, {**self.scratch, **wanted}))
                self.assertIn("nothing was changed, because", self.refused(self.pods, {**self.scratch, **wanted}))
        self.assertEqual(self.calls(), [])

    def test_two_quotas_together_have_to_fit(self):
        free = shares.os.statvfs(self.fast)
        most = free.f_bavail * free.f_frsize // 2 ** 30
        if most < 4:
            self.skipTest("no room here")
        self.assertIn("less than its quota", self.refused({**self.scratch, "quota_gb": most - 1}, {**self.scratch, "name": "more", "quota_gb": 2}))

    def test_a_share_that_is_there_is_only_compared(self):
        vms = {"name": "vms", "volume": self.fast, "checksums": True, "mode": "0755", "nfs": [
            {"client": "node01.lab.example.net", "access": "rw", "root_is": "root"}]}
        os.chmod(f"{self.fast}/vms", 0o755)
        Path(self.fast, "vms", "disk").write_text("a disk")
        self.assertIn("it has a rule for bastion01.lab.example.net, which isn't described", self.refused(vms))
        self.state["rules"]["vms"].pop()
        (self.folder / "exports").write_text((self.folder / "exports").read_text().replace("\tbastion01", "\n#"))
        self.keep()
        self.assertEqual(self.run_it(vms), (False, [], ""))
        for change, why in (({"volume": self.old}, "is on"), ({"quota_gb": 5}, "has no quota, and not 5 GB"), ({"checksums": False}, "is with checksums, and is described without"),
                            ({"recycle_bin": True}, "is without a recycle bin, and is described with"), ({"mode": "1777"}, "has the mode 0755, and not 1777, and isn't empty"),
                            ({"nfs": [{**vms["nfs"][0], "root_is": "guest"}]}, "its rule for node01.lab.example.net isn't as described"),
                            ({"nfs": [{**vms["nfs"][0], "access": "ro"}]}, "isn't as described"),
                            ({"nfs": vms["nfs"] + [{"client": "app01", "access": "rw", "root_is": "guest"}]}, "it has no rule for app01. It has others, so nothing is added here")):
            with self.subTest(change=change):
                self.assertIn(why, self.refused({**vms, **change}))
        self.assertEqual(self.calls(), [])

    def test_the_table_in_use_has_to_say_the_same_as_dsm(self):
        table = (self.folder / "exports").read_text()
        for text, why in ((table.replace("192.0.2.0/24(rw", "192.0.2.0/24(ro"), "says something else about temp"), (table.replace(",no_root_squash", ",root_squash", 1), "something else about vms"),
                          (table + f"{self.old}/by-hand\tapp01(rw,sync,sec=sys)\n", "/by-hand, which no share of DSM is"), (table.split("\n")[1] + "\n", "something else about temp"),
                          (table.replace("sys:krb5i", "sys"), "something else about vms"), (table + "/x app01(rw\n", "a line in a form that isn't known here")):
            with self.subTest(why=why, text=text):
                (self.folder / "exports").write_text(text)
                self.assertIn(why, self.refused(self.scratch))
        self.assertEqual(self.calls(), [])

    def test_another_version_or_answer_of_dsm(self):
        self.assertIn("DSM is 7.4.1 here, and this was tried with 7.3", self.refused(self.scratch, versions=("7.3",)))
        self.assertIn("this was tried with 7.40", self.refused(self.scratch, versions=("7.40",)))
        for broken, why in (({"Share list": "garbage"}, "DSM's answer to list of all shares has a form"), ({"Share list": "list"}, "DSM's answer to list of all shares has a form"), ({"SharePrivilege load": 2370}, "it can't read the rules of that share (error 2370)"),
                            ({"Share list": 119}, "without a reason that is known here (error 119)")):
            with self.subTest(broken=broken):
                self.state["broken"] = broken
                self.keep()
                self.assertIn(why, self.refused(self.scratch))
        self.state["broken"], self.state["rules"]["vms"][0]["root_squash"] = {}, "something-new"
        self.keep()
        self.assertIn("in a form that isn't known here, so it can't be compared", self.refused(self.scratch))
        del self.state["rules"]["vms"][0]["privilege"]
        self.keep()
        self.assertIn("DSM's rules of vms have a form", self.refused(self.scratch))
        self.assertEqual(self.calls(), [])

    def test_a_success_that_is_none_and_a_change_of_another_share(self):
        self.state["broken"] = {"Share create": "nothing"}
        self.keep()
        self.assertIn("DSM says that it made scratch_01, but scratch_01 isn't there", self.refused(self.scratch))
        self.state["broken"] = {"SharePrivilege save": "others"}
        self.keep()
        said = self.refused(self.scratch)
        self.assertIn("the rules of vms have changed", said)

    def test_only_a_described_share(self):
        self.assertIn("no share nobody is described", self.refused(self.scratch, only=["nobody"]))


class DescriptionTests(Case):
    def test_each_mistake_in_a_description(self):
        self.assertEqual(shares.share_errors([self.pods, self.scratch]), [])
        for change, why in (({"name": "a b"}, "its name is there once"), ({"name": "homes"}, "its name"), ({"name": "PODS_01"}, "is there once"), ({"volume": "volume1"}, "volume is"),
                            ({"volume": "/volume1/../x"}, "volume is"), ({"quota_gb": "300"}, "a whole number"), ({"quota_gb": True}, "a whole number"), ({"checksums": "yes"}, "true or false"),
                            ({"mode": 1777}, "four digits in quotes"), ({"mode": "777"}, "four digits"), ({"size": 1}, "unknown size"), ({"nfs": {}}, "a list of rules"),
                            ({"nfs": [{"client": "*", "access": "rw", "root_is": "guest"}]}, "a rule has client"), ({"nfs": [{"client": "app01", "access": "rw"}]}, "a rule has client"),
                            ({"nfs": [{"client": "app01", "access": "all", "root_is": "guest"}]}, "access is rw or ro"),
                            ({"nfs": [{"client": "app01", "access": "rw", "root_is": "guest"}] * 2}, "a client has two rules")):
            with self.subTest(change=change):
                self.assertIn(why, "; ".join(shares.share_errors([self.pods, {**self.scratch, **change}])))
        self.assertEqual(shares.share_errors({}), ["synology_shares is a list of shares"])

    def test_config_check_reads_it(self):
        config = self.folder / "config"
        shutil.copytree(ROOT / "tests/config", config)
        path = config / storage_config.STORAGE
        path.parent.mkdir(parents=True, exist_ok=True)
        for data, why in (({}, None), ({"synology_shares": [self.pods]}, None), ({"synology_shares": [{**self.pods, "mode": "9"}]}, "four digits"),
                          ({"synology_shares": [self.pods], "synology_nfs_exports": [{"path": f"{self.fast}/pods_01", "clients": ["x"]}]}, "describe it once"),
                          *(({"synology_shares": [self.pods], "synology_nfs_exports": [{"path": f"{self.fast}{other}", "clients": ["x"]}]}, "describe it once") for other in ("/pods_01/", "//pods_01", "/PODS_01")),
                          ({"synology_nfs_exports": [{"path": f"{self.fast}/{name}", "clients": ["x"]} for name in ("vms", "/VMs/")]}, "is listed twice, also as"),
                          ({"synology_nfs_exports": [{"path": f"{self.fast}/vms", "access": "write", "clients": ["x"]}]}, "synology_nfs_exports, "),
                          ({"synology_nfs_exports": [{"path": f"{self.fast}/vms", "clients": ["x"]}] * 2}, "is listed twice")):
            with self.subTest(data=data):
                path.write_text(yaml.safe_dump(data))
                found = storage_config.validate(checkout_paths.tree(ROOT, config))
                self.assertIn(why, "; ".join(found)) if why else self.assertEqual(found, [])

    def test_the_two_shares_of_the_pod_layout(self):
        config = self.folder / "config"
        shutil.copytree(ROOT / "tests/config", config)
        (config / storage_config.STORAGE).parent.mkdir(parents=True, exist_ok=True)
        services = config / storage_config.PODMAN
        given = yaml.safe_load(services.read_text())
        services.write_text(yaml.safe_dump({**given, "podman_pod_shares": {"pods": {"server": "nas01", "export": f"{self.fast}/pods_01"},
                                                                           "scratch": {"server": "nas01", "export": f"{self.fast}/scratch_01", "max_gb": 300}}}))
        hosts = config / storage_config.HOSTS
        hosts.write_text(yaml.safe_dump({"podman_hosts": [{"name": "app01", "address": "203.0.113.42", "storage_address": "198.18.2.81"}]}))
        pods, scratch = ({key: value for key, value in share.items() if key != "nfs"} for share in (self.pods, {**self.scratch, "quota_gb": 300}))

        def found(*wanted):
            (config / storage_config.STORAGE).write_text(yaml.safe_dump({"synology_shares": list(wanted)}))
            return "; ".join(storage_config.validate(checkout_paths.tree(ROOT, config)))

        self.assertEqual(found(pods, scratch), "")
        without = {key: value for key, value in scratch.items() if key != "quota_gb"}
        self.assertEqual(found(pods, {**without, "no_quota": "the volume is ext4"}), "")
        self.assertIn("it has quota_gb, or no_quota with the reason", found(without))
        self.assertIn("its quota is 200 GB, and max_gb in metadata/config/private/podman/services.yaml is 300", found({**scratch, "quota_gb": 200}))
        self.assertIn("share pods_01: podman_pod_shares names it, so its clients follow from the Podman hosts. Take nfs out of its entry", found(self.pods, scratch))
        # Another share may have what these two may not.
        self.assertEqual(found({**self.pods, "name": "media", "nfs": [{"client": "old01", "access": "rw", "root_is": "root", "confirms_early": True}]}), "")
        hosts.write_text(yaml.safe_dump({"podman_hosts": [{"name": "app01", "address": "203.0.113.42"}]}))
        self.assertIn("app01 is in podman_hosts and has no storage_address in hosts/podman/hosts.yaml, by which it may use pods_01 and scratch_01", found(pods, scratch))
        self.assertEqual(found({**self.pods, "name": "media"}), "")
        hosts.write_text(yaml.safe_dump({"podman_hosts": [{"name": "app01", "storage_address": "198.18.2.81"}, {"name": "app02", "storage_address": "198.18.2.82"}]}))
        self.assertIn("app02 is described in hosts/podman/hosts.yaml and isn't in podman_hosts of the inventory", found(pods, scratch))

    def test_no_quota_only_where_the_volume_has_none(self):
        without = {key: value for key, value in self.scratch.items() if key != "quota_gb"}
        said = self.refused({**without, "no_quota": "the volume is ext4"})
        self.assertIn("is btrfs and can have a quota, so give quota_gb in place of no_quota", said)
        self.assertEqual(self.calls(), [])
        self.assertEqual(len(self.run_it({**without, "no_quota": "the volume is ext4", "volume": self.old})[1]), 3)
        self.assertEqual(self.run_it({**without, "no_quota": "the volume is ext4", "volume": self.old}), (False, [], ""))
        for wrong in ({"no_quota": True}, {"no_quota": " "}, {"no_quota": "ext4", "quota_gb": 5}):
            self.assertIn("no_quota is the reason", "; ".join(shares.share_errors([{**without, **wrong}])))

    def test_it_is_python_3_9(self):
        """The newest that Synology has a package for. The parser doesn't see a quote used twice in an f-string, which 3.12 allows."""
        ast.parse(MODULE.read_text(), feature_version=(3, 9))
        inside = []
        with MODULE.open("rb") as file:
            for token in tokenize.tokenize(file.readline):
                kind = tokenize.tok_name[token.type]
                if kind in ("FSTRING_START", "STRING"):
                    self.assertNotIn(token.string[-1], inside, token.line)
                    self.assertFalse(inside and "\\" in token.string, token.line)
                if kind == "FSTRING_START":
                    inside.append(token.string[-1])
                elif kind == "FSTRING_END":
                    inside.pop()


@unittest.skipUnless(shutil.which("ansible-playbook"), "needs Ansible")
class PlaybookTests(Case):
    def play(self, share, *options, playbook="make-storage-shares.yml", podman=None, group=None):
        config = self.folder / "config"
        path = config / storage_config.STORAGE
        path.parent.mkdir(parents=True, exist_ok=True)
        (config / "grumpylab-config.yaml").write_text("example: false\n")
        path.write_text(yaml.safe_dump({"synology_shares": [self.pods, self.scratch]}))
        groups = {}
        if podman:  # {host: its address at the storage}: the shares of the pod layout follow from them
            mine = [{key: value for key, value in share_.items() if key != "nfs"} for share_ in (self.pods, self.scratch)]
            path.write_text(yaml.safe_dump({"synology_shares": mine, "synology_nfs_exports": [{"path": f"{self.fast}/vms", "clients": ["node01.lab.example.net", "bastion01.lab.example.net"]},
                                                                                             {"path": f"{self.old}/temp", "clients": ["192.0.2.0/24"]}]}))
            for name, data in ((storage_config.PODMAN, {"podman_pod_shares": {"pods": {"server": "nas01", "export": f"{self.fast}/pods_01"}, "scratch": {"server": "nas01", "export": f"{self.fast}/scratch_01"}}}),
                               (storage_config.HOSTS, {"podman_hosts": [{"name": host, "storage_address": address} for host, address in podman.items()]})):
                (config / name).parent.mkdir(parents=True, exist_ok=True)
                (config / name).write_text(yaml.safe_dump(data))
            groups = {"podman_hosts": {"hosts": dict.fromkeys(group or podman)}}
        sudo = self.folder / "sudo"
        sudo.write_text('#!/bin/sh\nwhile [ "$1" != /bin/sh ]; do shift; done\nexec "$@"\n')
        sudo.chmod(0o755)
        host = {"ansible_connection": "local", "ansible_become_exe": str(sudo), "ansible_python_interpreter": sys.executable}
        (self.folder / "inventory.yml").write_text(yaml.safe_dump({"all": {"children": {"synology": {"hosts": {"nas01": host}}, **groups}}}))
        extra = {"synology_share": share, "synology_places": self.places, "synology_exports_file": self.places["exports"]}
        run = subprocess.run(["ansible-playbook", "-i", str(self.folder / "inventory.yml"), "-e", json.dumps(extra), *options, str(ANSIBLE / "playbooks" / playbook)],
                             cwd=ANSIBLE, capture_output=True, text=True, check=False,
                             env={**os.environ, "ANSIBLE_CONFIG": str(ANSIBLE / "ansible.cfg"), "GRUMPYLAB_CONFIG_DIR": str(config), "ANSIBLE_NOCOLOR": "1", "ANSIBLE_STDOUT_CALLBACK": "default"})
        return run.returncode, " ".join((run.stdout + run.stderr).split())

    def test_the_preview_the_run_and_the_second_run(self):
        code, said = self.play("scratch_01", "--check")
        self.assertEqual(code, 0, said)
        self.assertIn("would make the share scratch_01", said)
        self.assertNotIn("pods_01", said)
        self.assertEqual(self.calls(), [])
        code, said = self.play("scratch_01")
        self.assertEqual(code, 0, said)
        self.assertIn("The NFS server was not restarted.", said)
        code, said = self.play("scratch_01")
        self.assertIn("Every share is there as described. Nothing was changed.", said)
        self.assertNotEqual(self.play("")[0], 0)

    def test_the_pod_layouts_shares_follow_the_podman_hosts(self):
        one, two = {"app01": "198.18.2.81"}, {"app01": "198.18.2.81", "app02": "198.18.2.82"}
        code, said = self.play("all", podman=one)
        self.assertEqual(code, 0, said)
        self.assertEqual({name: [rule["client"] for rule in self.now()["rules"][name]] for name in ("pods_01", "scratch_01")}, {"pods_01": ["198.18.2.81"], "scratch_01": ["198.18.2.81"]})
        code, said = self.play("all", podman=one, playbook="configure-synology.yml")
        self.assertEqual(code, 0, said)
        code, said = self.play("all", podman=two, playbook="configure-synology.yml")
        self.assertNotEqual(code, 0)
        self.assertIn("scratch_01: 198.18.2.82 is in the configuration, but not allowed on the storage host", said)
        code, said = self.play("all", "--check", "--limit", "nas01", podman=two)  # a limit hides no Podman host
        self.assertEqual(code, 0, said)
        self.assertIn("would change who may use scratch_01 by NFS: add 198.18.2.82 reads and writes", said)
        self.assertIn("DSM may restart its NFS server", said)
        self.assertEqual(self.play("all", podman=two)[0], 0)
        self.assertEqual(self.play("all", podman=two, playbook="configure-synology.yml")[0], 0)
        self.assertIn("Every share is there as described", self.play("all", podman=two)[1])
        code, said = self.play("all", podman=two, group=["app01"])  # a slip in the inventory
        self.assertNotEqual(code, 0)
        self.assertIn("app02 is described in hosts/podman/hosts.yaml and isn't in podman_hosts", said)
        self.assertEqual(len(self.now()["rules"]["scratch_01"]), 2)
        self.assertEqual(self.play("all", podman=one)[0], 0)
        self.assertEqual(self.now()["rules"]["scratch_01"], [rule("198.18.2.81", squash="guest")])

    def test_the_target_needs_a_name_and_the_right_core(self):
        makefile = (ROOT / "Makefile").read_text()
        self.assertRegex(makefile, r"(?m)^storage-shares: ansible-keys-prepare\n\t@\[\[ \"\$\(SHARE\)\" =~ ")
        checked = re.search(r"^override CORE_CHECKED_TARGETS := ((?:.*\\\n)*.*)", makefile, re.M)[1]
        self.assertIn(" storage-shares ", checked)


if __name__ == "__main__":
    unittest.main()
