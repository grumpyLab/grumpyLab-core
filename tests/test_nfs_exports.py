"""The storage host's NFS export table against hosts/storage/nfs-server.yaml (role synology)."""

import importlib.util
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "orchestration/ansible/roles/synology"
spec = importlib.util.spec_from_file_location("nfs_exports", ROLE / "filter_plugins/nfs_exports.py")
nfs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(nfs)

OPTIONS = "(rw,async,no_wdelay,crossmnt,no_root_squash,insecure_locks,anonuid=1024,anongid=100,sec=sys)"
LISTED = [{"path": "/volume1/vms", "clients": ["node01-fs.lab.example.net", "198.18.2.0/24"]},
          {"path": "/volume1/scripts", "clients": ["bastion01-fs.lab.example.net"]}]
TABLE = (f"\n/volume1/vms\tnode01-fs.lab.example.net{OPTIONS}\t198.18.2.0/24{OPTIONS}\n"
         f"/volume1/scripts\tbastion01-fs.lab.example.net{OPTIONS}\n")


class DifferenceTests(unittest.TestCase):
    def differences(self, table, listed=LISTED):
        return nfs.nfs_export_differences(table, listed)

    def test_the_same_in_any_order_or_spelling(self):
        self.assertEqual(self.differences(TABLE), [])
        other = ("# a comment\r\n/volume1/scripts Bastion01-FS.lab.example.net.(ro) # and one here\r\n"
                 "\"/volume1/vms\" 198.18.2.0/255.255.255.0(rw) \\\n  node01-fs.lab.example.net(rw)\r\n")
        self.assertEqual(self.differences(other), [])

    def test_one_too_many_is_named(self):
        table = TABLE.replace("\tbastion01", f"\tgone01-fs.lab.example.net{OPTIONS} bastion01")
        self.assertEqual(self.differences(table), [
            "/volume1/scripts: gone01-fs.lab.example.net is allowed on the storage host, but not in the configuration"])
        self.assertEqual(self.differences(TABLE + "/volume1/old 192.0.2.9(rw)\n"), [
            "/volume1/old: is exported to 192.0.2.9, but not in the configuration"])

    def test_one_missing_is_named_for_its_own_export(self):
        # The network is still allowed on the other export, so a search in the whole table finds it.
        table = TABLE.replace(f"\t198.18.2.0/24{OPTIONS}", "").replace("/volume1/scripts\t", f"/volume1/scripts\t198.18.2.0/24{OPTIONS} ")
        self.assertEqual(self.differences(table), [
            "/volume1/scripts: 198.18.2.0/24 is allowed on the storage host, but not in the configuration",
            "/volume1/vms: 198.18.2.0/24 is in the configuration, but not allowed on the storage host"])
        self.assertEqual(self.differences(""), ["/volume1/scripts: is in the configuration, but not exported",
                                                "/volume1/vms: is in the configuration, but not exported"])

    def test_an_export_to_everybody_is_named(self):
        for clients in ("", " (rw)", f" *{OPTIONS}"):
            table = TABLE.replace(f"\tbastion01-fs.lab.example.net{OPTIONS}", clients)
            self.assertIn("/volume1/scripts: everybody is allowed on the storage host, but not in the configuration",
                          self.differences(table), clients)

    OPTION = re.compile(r"squash|anon|\bsec\b|sys|async|wdelay|crossmnt|insecure|\br[ow]\b|1024|=")

    def test_a_line_that_cannot_be_read_fails_with_its_number_and_no_option(self):
        for line, name in ((f"/volume1/x host{OPTIONS[:-1]}", "line 4 (/volume1/x)"), (f"volume1/x host{OPTIONS}", "line 4"),
                           (f"/volume1/x{OPTIONS} host", "line 4"), (f"/volume1/x -{OPTIONS[1:-1]} host", "line 4 (/volume1/x)"),
                           (f'"/volume1/x host{OPTIONS}', "line 4 (/volume1/x)"), (OPTIONS, "line 4")):
            with self.subTest(line):
                [problem] = self.differences(TABLE + line + "\n")
                self.assertEqual(problem, f"{name} of the table can't be read, so its clients aren't compared")
                self.assertNotRegex(problem.replace(name, ""), self.OPTION)

    def test_a_stray_option_is_no_client_and_is_not_shown(self):
        for stray in (",no_root_squash", "no_root_squash", "sec=sys", "anonuid=1024", "rw", "async", "-rw", "host,rw", "a=b"):
            with self.subTest(stray):
                table = TABLE.replace(f"{OPTIONS}\t198", f"{OPTIONS} {stray} 198")
                self.assertNotEqual(table, TABLE)
                self.assertEqual(self.differences(table), ["line 2 (/volume1/vms) of the table can't be read, so its clients aren't compared"])

    def test_the_number_is_the_first_line_of_a_continued_entry(self):
        table = TABLE + "/volume1/x host(rw) \\\n  other(rw \\\n  third(rw)\n/volume1/y (rw\n"
        self.assertEqual([problem.split(" of the table")[0] for problem in self.differences(table)],
                         ["line 4 (/volume1/x)", "line 7 (/volume1/y)"])

    def test_other_forms_of_a_client_are_read(self):
        clients = ["*.lab.example.net", "@trusted_hosts", "2001:db8::/64", "192.0.2.9"]
        self.assertEqual(self.differences("/volume1/x " + " ".join(c + OPTIONS for c in clients) + "\n",
                                          [{"path": "/volume1/x", "clients": clients}]), [])

    def test_a_listed_export_without_clients_is_named(self):
        self.assertIn("/volume1/vms: the configuration lists no clients, so they can't be compared",
                      self.differences(TABLE, [{"path": "/volume1/vms"}, LISTED[1]]))

    def test_a_path_with_a_space(self):
        self.assertEqual(self.differences("/volume1/my\\040share 192.0.2.9(rw)\n", [{"path": "/volume1/my share", "clients": ["192.0.2.9"]}]), [])


class RightsTests(unittest.TestCase):
    """What a client may do, where the list says it."""

    ENTRY = {"path": "/volume1/vms", "access": "rw", "root_is": "guest", "confirms_early": False,
             "clients": ["node01.lab.example.net", {"client": "bastion01.lab.example.net", "access": "ro"}]}

    def differences(self, node, bastion="ro,sync,root_squash,anonuid=1025", entry=None):
        return nfs.nfs_export_differences(f"/volume1/vms\tnode01.lab.example.net({node})\tbastion01.lab.example.net({bastion})\n", [entry or self.ENTRY])

    def test_the_same_rights_and_one_client_that_differs_as_listed(self):
        self.assertEqual(self.differences("rw,sync,root_squash,anonuid=1025"), [])
        self.assertEqual(self.differences("rw"), [])  # exports(5): sync and root_squash when nothing is said

    def test_too_many_rights_are_named_in_words(self):
        there, listed = "/volume1/vms: node01.lab.example.net: on the storage host ", ", and in the configuration "
        for options, difference in (("rw,no_root_squash", f"its root keeps root's rights{listed}its root is guest"), ("rw,anonuid=1024", f"its root is admin{listed}its root is guest"),
                                    ("rw,all_squash,anonuid=1025", f"everybody on it is guest{listed}its root is guest"), ("rw,anonuid=1031", f"its root is account 1031{listed}its root is guest"),
                                    ("rw,async", f"a write is confirmed before it is stored{listed}a write is confirmed when it is stored")):
            with self.subTest(options):
                self.assertEqual(self.differences(options), [there + difference])
        self.assertEqual(self.differences("rw", "rw"), [f"/volume1/vms: bastion01.lab.example.net: on the storage host it reads and writes{listed}it only reads"])

    def test_too_few_rights_are_named(self):
        self.assertEqual(self.differences("ro"), ["/volume1/vms: node01.lab.example.net: on the storage host it only reads, and in the configuration it reads and writes"])

    def test_every_difference_of_a_client_is_named(self):
        self.assertEqual(len(self.differences("ro,async,no_root_squash")), 3)

    def test_a_client_that_stands_there_twice_is_compared_both_times(self):
        table = "/volume1/vms node01.lab.example.net(rw) bastion01.lab.example.net(ro)\n/volume1/vms NODE01.lab.example.net(rw,no_root_squash)\n"
        [difference] = nfs.nfs_export_differences(table, [self.ENTRY])
        self.assertIn("its root keeps root's rights", difference)

    def test_what_is_not_said_is_not_compared_and_is_named(self):
        entry = {"path": "/volume1/vms", "clients": ["node01.lab.example.net", "bastion01.lab.example.net"]}
        self.assertEqual(self.differences("rw,async,no_root_squash", entry=entry), [])
        self.assertEqual(nfs.nfs_rights_unsaid([entry, self.ENTRY]), ["/volume1/vms"])
        self.assertEqual(nfs.nfs_rights_unsaid([self.ENTRY]), [])
        # One client that says everything doesn't speak for the other.
        whole = {"client": "bastion01.lab.example.net", "access": "ro", "root_is": "guest", "confirms_early": False}
        self.assertEqual(nfs.nfs_rights_unsaid([{**entry, "clients": ["node01.lab.example.net", whole]}]), ["/volume1/vms"])

    def test_a_value_that_is_none_is_refused(self):
        self.assertEqual(nfs.nfs_rights_errors([self.ENTRY, LISTED[1]]), [])
        self.assertEqual(nfs.nfs_rights_errors(None), [])
        for change, why in (({"access": "write"}, "/volume1/vms: access is ro or rw"), ({"root_is": "nobody"}, "root_is is guest or admin or root"),
                            ({"confirms_early": "no"}, "confirms_early is false or true"), ({"confirms_early": 0}, "confirms_early is false or true"),
                            ({"clients": [{"client": "app01", "access": "all"}]}, "/volume1/vms, app01: access is ro or rw"), ({"clients": [{"access": "ro"}]}, "has client"),
                            ({"clients": [{"client": "app01", "acess": "ro"}]}, "has client"), ({"clients": ["App01", {"client": "app01", "access": "ro"}]}, "app01 is listed twice")):
            with self.subTest(change=change):
                self.assertIn(why, "; ".join(nfs.nfs_rights_errors([{**self.ENTRY, **change}])))
        self.assertEqual(nfs.nfs_rights_errors([{"path": "/volume1/vms", "clients": ["app01", "app01"]}]), [])  # as before

    def test_a_path_that_is_listed_twice_is_refused(self):
        """The second entry would win: here it says nothing about rights, so none would be compared."""
        for path in ("/volume1/vms", "/volume1/vms/"):
            twice = [self.ENTRY, {"path": path, "clients": ["node01.lab.example.net"]}, LISTED[1]]
            self.assertEqual(nfs.nfs_rights_errors(twice), ["/volume1/vms is listed twice; one entry holds all of its clients"])
        for path in ("/volume1/VMs", "/volume1//vms", "//volume1/vms/"):
            twice = [self.ENTRY, {"path": path, "clients": ["node01.lab.example.net"]}, LISTED[1]]
            self.assertEqual(nfs.nfs_rights_errors(twice), [f"/volume1/vms is listed twice, also as {path.rstrip('/')}; one entry holds all of its clients"])
        self.assertEqual(nfs.nfs_rights_errors([self.ENTRY, {**self.ENTRY, "path": "/volume1/vms2"}, *LISTED[1:]]), [])

    def test_a_described_share_is_compared_with_its_rules(self):
        [entry] = nfs.shares_as_exports([{"name": "vms", "volume": "/volume1", "nfs": [{"client": "node01.lab.example.net", "access": "rw", "root_is": "admin"}]}])
        self.assertEqual(nfs.nfs_rights_unsaid([entry]), [])
        self.assertEqual(nfs.nfs_export_differences("/volume1/vms node01.lab.example.net(rw,sync,anonuid=1024)\n", [entry]), [])
        self.assertEqual(len(nfs.nfs_export_differences("/volume1/vms node01.lab.example.net(rw,async,anonuid=1025)\n", [entry])), 2)

    def test_the_example_says_everything(self):
        listed = yaml.safe_load((ROOT / "tests/config/hosts/storage/nfs-server.yaml").read_text())["synology_nfs_exports"]
        self.assertEqual((nfs.nfs_rights_errors(listed), nfs.nfs_rights_unsaid(listed)), ([], []))


@unittest.skipIf(shutil.which("ansible-playbook") is None, "needs ansible-playbook")
class RoleTests(unittest.TestCase):
    """The role itself, against a file on this machine."""

    def run_role(self, table, listed=LISTED, **more):
        with tempfile.TemporaryDirectory() as folder:
            exports, play, sudo, calls = (Path(folder) / name for name in ("exports", "play.yml", "sudo", "calls"))
            exports.write_text(table)
            # A stand-in that notes what it was asked to run with root's rights.
            sudo.write_text(f'#!/bin/sh\nwhile [ "$1" != /bin/sh ]; do shift; done\necho "$*" >> {calls}\nexec "$@"\n')
            sudo.chmod(0o755)
            play.write_text(yaml.safe_dump([{
                "hosts": "all", "gather_facts": False, "connection": "local", "roles": [str(ROLE)],
                "vars": {"ansible_become_exe": str(sudo), "synology_exports_file": str(exports), "synology_nfs_exports": listed,
                         "synology_nfs_required_clients": ["node01-fs.lab.example.net"], "synology_nfs_trusted_networks": ["198.18.2.0/24"], **more}}]))
            run = subprocess.run(["ansible-playbook", "-i", "nas01,", str(play)], cwd=ROOT / "orchestration/ansible",
                                 capture_output=True, text=True, env={**os.environ, "ANSIBLE_BECOME_ALLOW_SAME_USER": "true"})  # the tests may run as root
            self.assertEqual(exports.read_text(), table)
            self.raised = calls.read_text().splitlines() if calls.exists() else []
        return run.returncode, run.stdout + run.stderr

    def test_it_passes_and_names_one_too_many(self):
        code, out = self.run_role(TABLE)
        self.assertEqual(code, 0, out)
        self.assertIn("none missing and none too many", out)
        self.assertIn("compared, for: /volume1/vms, /volume1/scripts", " ".join(out.split()))
        code, out = self.run_role(TABLE + "/volume1/old 192.0.2.9(rw)\n")
        self.assertNotEqual(code, 0)
        self.assertIn("/volume1/old: is exported to 192.0.2.9, but not in the configuration", out)
        self.assertIn("compared, for: /volume1/vms, /volume1/scripts", " ".join(out.split()))  # also when the comparison fails
        code, out = self.run_role(TABLE, [*LISTED, LISTED[0]])
        self.assertNotEqual(code, 0)
        self.assertIn("/volume1/vms is listed twice", out)
        self.assertEqual(self.raised, [])  # refused before anything is read

    def test_only_the_read_has_roots_rights(self):
        """The table is root's alone on the appliance, and the login isn't root."""
        code, out = self.run_role(TABLE)
        self.assertEqual(code, 0, out)
        [call] = self.raised
        self.assertRegex(call, r"cat .*/exports")
        for path in ("tasks/main.yml", "tasks/shares.yml"):
            tasks = yaml.safe_load((ROLE / path).read_text())
            remote = [task for task in tasks if not {"ansible.builtin.assert", "ansible.builtin.debug"} & set(task) and "VERSION" not in str(task)]
            self.assertEqual([task.get("become") for task in tasks], [task in remote or None for task in tasks], path)
        for play in ("configure-synology.yml", "make-storage-shares.yml"):
            self.assertNotIn("become", yaml.safe_load((ROOT / "orchestration/ansible/playbooks" / play).read_text())[0])

    def test_rights_that_differ_fail_and_a_word_that_is_none_is_refused(self):
        said = {"access": "rw", "root_is": "root", "confirms_early": True}
        code, out = self.run_role(TABLE, [{**entry, **said} for entry in LISTED])
        self.assertEqual(code, 0, out)
        self.assertNotIn("compared, for:", " ".join(out.split()))
        code, out = self.run_role(TABLE, [{**LISTED[0], **said, "root_is": "guest"}, LISTED[1]])
        self.assertNotEqual(code, 0)
        self.assertIn("/volume1/vms: node01-fs.lab.example.net: on the storage host its root keeps root's rights, and in the configuration its root is guest", out)
        self.assertNotRegex(out, r"squash|anonuid|crossmnt|wdelay|sec=")
        code, out = self.run_role(TABLE, [{**LISTED[0], "access": "write"}, LISTED[1]])
        self.assertNotEqual(code, 0)
        self.assertIn("synology_shares: /volume1/vms: access is ro or rw", out)

    def test_the_service_and_the_version_are_compared(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "fs/nfsd").mkdir(parents=True)
            (Path(folder) / "fs/nfsd/versions").write_text("+3 +4 -4.1 -4.2\n")
            (Path(folder) / "VERSION").write_text('majorversion="7"\nproductversion="7.4.0"\nbuildnumber="12345"\nsmallfixnumber="3"\n')
            webapi = Path(folder) / "synowebapi"
            webapi.write_text("""#!/bin/sh\necho '{"data": {"enable_nfs": true, "read_size": 16384, "write_size": 8192}, "success": true}'\n""")
            webapi.chmod(0o755)
            there = {"synology_places": {"webapi": str(webapi), "proc": folder, "version": f"{folder}/VERSION"}}
            code, out = self.run_role(TABLE, **there, synology_nfs_service={"versions": [3, 4], "write_packet_bytes": 8192}, synology_dsm_version="7.4.0-12345 Update 4")
            self.assertEqual(code, 0, out)
            self.assertIn("compared: enabled, read_packet_bytes", " ".join(out.split()))
            self.assertIn("DSM is 7.4.0-12345 Update 3 there, and 7.4.0-12345 Update 4 on record", " ".join(out.split()))
            code, out = self.run_role(TABLE, **there, synology_nfs_service={"versions": [2, 3], "write_packet_bytes": 4096})
            self.assertNotEqual(code, 0)
            for difference in ("version 4 is offered, and not", "version 2 is in the configuration, and not", "writing have up to 8192 bytes, and in the configuration 4096"):
                self.assertIn(difference, " ".join(out.split()))
            code, out = self.run_role(TABLE, **there, synology_dsm_version="7.4.0-12345 Update 3", synology_dsm_versions=["7.3"])
            self.assertNotEqual(code, 0)
            self.assertIn("was tried with 7.3 only", " ".join(out.split()))

    def test_its_output_shows_no_option(self):
        for table in (TABLE + f"/volume1/x host{OPTIONS[:-1]}\n", TABLE.replace("\t198", ",no_root_squash 198")):
            code, out = self.run_role(table)
            self.assertNotEqual(code, 0)
            self.assertIn("of the table can't be read", out)
            self.assertNotRegex(out, r"squash|anonuid|crossmnt|wdelay|sec=")


if __name__ == "__main__":
    unittest.main()
