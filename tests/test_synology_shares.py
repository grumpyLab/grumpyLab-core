"""make storage-shares: the module synology_shares against a stand-in for DSM's `synowebapi`, with invented shares."""

import ast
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

SYS = {"kerberos": False, "kerberos_integrity": False, "kerberos_privacy": False, "sys": True}
OPTIONS = "no_wdelay,{},insecure_locks,sec={},anonuid=1025,anongid=100"
# It keeps what DSM would, in state.json, and writes the export table anew from its rules after each change, as DSM does.
WEBAPI = '''#!/usr/bin/env python3
import json, os, pathlib, sys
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
if broken == "others":
    state["rules"]["vms"][0]["root_squash"] = "guest"
if broken == "restart":
    (here / "proc/77/stat").write_text("77 (nfsd) S 2" + " 0" * 17 + " 9000 0\\n")
table()
say({{}})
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
        (self.folder / "synowebapi").write_text(WEBAPI.format(folder=str(self.folder)))
        (self.folder / "synowebapi").chmod(0o755)
        self.places = {"webapi": str(self.folder / "synowebapi"), "exports": str(self.folder / "exports"), "mounts": str(self.folder / "mounts"),
                       "version": str(self.folder / "VERSION"), "proc": str(self.folder / "proc")}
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

    def now(self):
        return json.loads((self.folder / "state.json").read_text())

    def calls(self):
        """What it asked DSM to change."""
        path = self.folder / "calls"
        return [line for line in path.read_text().splitlines() if line.split()[1] not in ("list", "load")] if path.exists() else []

    def run_it(self, *wanted, only=(), check=False, versions=("7.4",)):
        return shares.run(shares.Nas(**self.places), list(wanted), list(only), list(versions), check)

    def refused(self, *wanted, **options):
        with self.assertRaises(shares.Refused) as caught:
            self.run_it(*wanted, **options)
        return str(caught.exception)


class MakeTests(Case):
    def test_a_preview_names_everything_and_changes_nothing(self):
        before = self.now()
        changed, said, _ = self.run_it(self.pods, self.scratch, check=True)
        self.assertTrue(changed)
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
        changed, said, restarted = self.run_it(self.pods, self.scratch, only=["scratch_01"])
        self.assertEqual((changed, len(said), restarted), (True, 3, False))
        state = self.now()
        self.assertEqual(state["shares"]["scratch_01"], {"name": "scratch_01", "vol_path": self.fast, "quota_value": 1024, "enable_share_cow": False, "enable_recycle_bin": False, "hidden": False})
        self.assertEqual(state["rules"]["scratch_01"], [rule("192.0.2.80/29", squash="guest")])
        self.assertNotIn("pods_01", state["shares"])
        self.assertEqual(os.stat(f"{self.fast}/scratch_01").st_mode & 0o7777, 0o1777)
        self.assertEqual(self.calls(), ["Share create", "SharePrivilege save"])
        self.assertTrue(set(lines) <= set((self.folder / "exports").read_text().splitlines()))
        self.assertEqual(len(self.run_it(self.pods, self.scratch)[1]), 3)
        self.assertEqual(self.run_it(self.pods, self.scratch), (False, [], False))
        self.assertEqual(len(self.calls()), 4)
        # What the services have put there since doesn't matter.
        Path(self.fast, "scratch_01", "cache").mkdir()
        self.assertEqual(self.run_it(self.pods, self.scratch), (False, [], False))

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
                self.assertEqual(self.run_it(self.scratch), (False, [], False))

    def test_the_way_from_nothing_is_never_opened_before_its_mode(self):
        said = self.run_it(self.scratch, check=True)[1]
        self.assertLess([i for i, line in enumerate(said) if "mode" in line], [i for i, line in enumerate(said) if "by NFS" in line])

    def test_it_says_when_nfs_was_restarted(self):
        self.state["broken"] = {"SharePrivilege save": "restart"}
        self.keep()
        self.assertTrue(self.run_it(self.scratch)[2])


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
        self.assertEqual(self.run_it(vms), (False, [], False))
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
        for broken, why in (({"Share list": "garbage"}, "DSM's answer to list of all shares has a form"), ({"SharePrivilege load": 2370}, "it can't read the rules of that share (error 2370)"),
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
        self.assertRegex(said, r"the line of \S+/vms in the table in use has changed")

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
                          ({"synology_shares": [self.pods], "synology_nfs_exports": [{"path": f"{self.fast}/pods_01", "clients": ["x"]}]}, "describe it once")):
            with self.subTest(data=data):
                path.write_text(yaml.safe_dump(data))
                found = storage_config.validate(checkout_paths.tree(ROOT, config))
                self.assertIn(why, "; ".join(found)) if why else self.assertEqual(found, [])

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
    def play(self, share, *options):
        config = self.folder / "config"
        path = config / storage_config.STORAGE
        path.parent.mkdir(parents=True, exist_ok=True)
        (config / "grumpylab-config.yaml").write_text("example: false\n")
        path.write_text(yaml.safe_dump({"synology_shares": [self.pods, self.scratch]}))
        sudo = self.folder / "sudo"
        sudo.write_text('#!/bin/sh\nwhile [ "$1" != /bin/sh ]; do shift; done\nexec "$@"\n')
        sudo.chmod(0o755)
        host = {"ansible_connection": "local", "ansible_become_exe": str(sudo), "ansible_python_interpreter": sys.executable}
        (self.folder / "inventory.yml").write_text(yaml.safe_dump({"all": {"children": {"synology": {"hosts": {"nas01": host}}}}}))
        extra = {"synology_share": share, "synology_places": self.places}
        run = subprocess.run(["ansible-playbook", "-i", str(self.folder / "inventory.yml"), "-e", json.dumps(extra), *options, str(ANSIBLE / "playbooks/make-storage-shares.yml")],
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

    def test_the_target_needs_a_name_and_the_right_core(self):
        makefile = (ROOT / "Makefile").read_text()
        self.assertRegex(makefile, r"(?m)^storage-shares: ansible-keys-prepare\n\t@\[\[ \"\$\(SHARE\)\" =~ ")
        checked = re.search(r"^override CORE_CHECKED_TARGETS := ((?:.*\\\n)*.*)", makefile, re.M)[1]
        self.assertIn(" storage-shares ", checked)


if __name__ == "__main__":
    unittest.main()
