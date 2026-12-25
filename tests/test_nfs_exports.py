"""The storage host's NFS export table against hosts/storage/nfs-server.yaml (role synology)."""

import importlib.util
from pathlib import Path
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

    def test_what_cannot_be_read_never_passes(self):
        for line in ("volume1/x host(rw)", "/volume1/x host(rw", "/volume1/x -ro host"):
            [problem] = self.differences(TABLE + line + "\n")
            self.assertIn("can't be read", problem)
        self.assertIn("/volume1/vms: the configuration lists no clients, so they can't be compared",
                      self.differences(TABLE, [{"path": "/volume1/vms"}, LISTED[1]]))

    def test_a_path_with_a_space(self):
        self.assertEqual(self.differences("/volume1/my\\040share 192.0.2.9(rw)\n", [{"path": "/volume1/my share", "clients": ["192.0.2.9"]}]), [])


@unittest.skipIf(shutil.which("ansible-playbook") is None, "needs ansible-playbook")
class RoleTests(unittest.TestCase):
    """The role itself, against a file on this machine."""

    def run_role(self, table):
        with tempfile.TemporaryDirectory() as folder:
            exports, play = Path(folder) / "exports", Path(folder) / "play.yml"
            exports.write_text(table)
            play.write_text(yaml.safe_dump([{
                "hosts": "all", "gather_facts": False, "connection": "local", "roles": [str(ROLE)],
                "vars": {"synology_exports_file": str(exports), "synology_nfs_exports": LISTED,
                         "synology_nfs_required_clients": ["node01-fs.lab.example.net"], "synology_nfs_trusted_networks": ["198.18.2.0/24"]}}]))
            run = subprocess.run(["ansible-playbook", "-i", "nas01,", str(play)], cwd=ROOT / "orchestration/ansible",
                                 capture_output=True, text=True)
            self.assertEqual(exports.read_text(), table)
        return run.returncode, run.stdout + run.stderr

    def test_it_passes_and_names_one_too_many(self):
        code, out = self.run_role(TABLE)
        self.assertEqual(code, 0, out)
        self.assertIn("none missing and none too many", out)
        code, out = self.run_role(TABLE + "/volume1/old 192.0.2.9(rw)\n")
        self.assertNotEqual(code, 0)
        self.assertIn("/volume1/old: is exported to 192.0.2.9, but not in the configuration", out)


if __name__ == "__main__":
    unittest.main()
