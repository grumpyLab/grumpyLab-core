"""scripts/pve-notes-check: it finds what looks like a secret in invented notes, and never prints a value (core#438)."""

from http.client import IncompleteRead
import io
from pathlib import Path
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import pve_notes  # noqa: E402
import pve_read  # noqa: E402
from pve_api import ApiError  # noqa: E402

KEY = "-".join(("AB1C2", "DE3F4", "GH5J6", "KL7M8", "NP9Q0"))
SECRETS = {
    "password: marbles": "a password behind its name", "PW = x1": "a password behind its name", "**Passwort:** kanne": "a password behind its name",
    "the pin is 1234": "a password behind its name", f"licence {KEY}": "a product key",
    "-----BEGIN OPENSSH " + "PRIVATE KEY-----": "a private key", "use ghp_" + "a1" * 12: "a token",
    "root@pam!x=" + "0a1b2c3d-0a1b-4a1b": "a token", "$6$" + "saltsaltsalt" * 2: "a password's hash",
    "someone\n\nredMarbleJar": pve_notes.ALONE, "someone\nmarbles42!": pve_notes.ALONE, "**Spoons-and-7-forks**": pve_notes.ALONE,
    "- Marbles2x": pve_notes.ALONE, "2) Marbles2x": pve_notes.ALONE, "0a1b2c3d" * 4: pve_notes.ALONE,
    "admin / Marbles2x": pve_notes.LOGIN, "* root@pam / Marbles2x": pve_notes.LOGIN, "Password Marbles2x": pve_notes.LOGIN,
    "log in as user admin pass Marbles2x.": pve_notes.LOGIN, "https://admin:Marbles2x@app01.lab.example.net/x": "a login in an address",
    "login: admin / Marbles2x": pve_notes.LOGIN, "Passwort lautet Marbles2x": pve_notes.LOGIN, "Marbles2x (admin)": pve_notes.LOGIN,
    "api key: " + "0a1b2c3d" * 4: "a key behind its name", "Token = " + "Ab1_" * 6: "a key behind its name",
}
HARMLESS = ("", "Windows 11 Pro, built 2026-02-08 from an image", "Virtio SCSI\nBallooning\nqemu-guest-agent", "https://example.net/Some_Page9",
            "app01.lab.example.net", "admin@example.net", "192.0.2.10/24", "2026-02-08", "/srv/Data1/Backup", "Production", "v1.22.3-beta4x",
            "The password is in the secrets manager.".replace("password is", "password lies"), "02:00:00:00:aa:01", "Win11_25H2_x64.iso",
            "The password manager has it", "Password see the manager", "SSH key: see the wiki", "- installed 2026-02-08", "docs / Backup", "Path: docs / Backup", "Windows11 (64-bit)", "Passwort lautet anders", "2001:db8::a1b2", "https://example.net:8006/x")


class KindsTests(unittest.TestCase):
    def test_each_kind_is_found(self):
        for notes, kind in SECRETS.items():
            with self.subTest(kind=kind):
                self.assertIn(kind, pve_notes.kinds_in(f"A machine.\n{notes}\nMore words here."))

    def test_ordinary_notes_are_left_alone(self):
        for notes in HARMLESS:
            with self.subTest(notes):
                self.assertEqual(pve_notes.kinds_in(notes), [])


class Node:
    """Answers like a node with one VM, one container and one snapshot."""

    def __init__(self, vm="", container="", node="", snapshot=""):
        self.answers = {
            "/nodes/node01/config": {"description": node},
            "/nodes/node01/qemu": [{"vmid": "1128", "name": "app\x1b[2J01"}], "/nodes/node01/qemu/1128/config": {"description": vm, "cores": 2},
            "/nodes/node01/qemu/1128/snapshot": [{"name": "current", "description": "You are here!"}, {"name": "a", "description": snapshot}],
            "/nodes/node01/lxc": [{"vmid": 200, "name": "box"}], "/nodes/node01/lxc/200/config": {"description": container},
            "/nodes/node01/lxc/200/snapshot": []}

    def get(self, path, params=None):
        return self.answers[path]


class CommandTests(unittest.TestCase):
    def run_it(self, api, *nodes):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = pve_notes.main(list(nodes), config=SimpleNamespace(hypervisor_names=lambda: ["node01"]), api_factory=lambda name: api)
        return code, out.getvalue(), err.getvalue()

    def test_it_says_where_and_never_what(self):
        for notes, kind in SECRETS.items():
            for place, where in (("vm", "node01 VM 1128 app??2J01:"), ("container", "node01 container 200 box:"), ("node", "node01 (the node itself):"),
                                 ("snapshot", "node01 VM 1128 app??2J01, a snapshot:")):
                code, out, err = self.run_it(Node(**{place: notes}))
                self.assertEqual((code, err), (1, ""))
                self.assertIn(f"FOUND  {where} ", out)
                self.assertIn(kind, out)
                for word in notes.replace("*", " ").split():
                    if len(word) > 2 and any(c.isdigit() or c.isupper() for c in word[1:]):
                        self.assertNotIn(word, out)
                        self.assertNotIn("Marbles2x", out)

    def test_nothing_found(self):
        code, out, _ = self.run_it(Node(vm="Built from an image."))
        self.assertEqual((code, out), (0, "4 notes looked at, 0 with something that looks like a secret\n"))

    def test_a_node_that_cant_be_read_is_no_clean_node(self):
        class Broken:
            def __init__(self, error):
                self.error = error

            def get(self, path, params=None):
                raise self.error
        for error, said in ((ApiError("GET", "/nodes/node01/config", 403, "the notes say marbles42!"), "/nodes/node01/config gave the status 403"),
                            (IncompleteRead(b"the notes say marbles42!"), "(IncompleteRead)"), (OSError("the notes say marbles42!"), "(OSError)"),
                            (ValueError("the notes say marbles42!"), "an unexpected answer (ValueError)")):
            with self.subTest(error=type(error).__name__):
                code, out, err = self.run_it(Broken(error))
                self.assertEqual(code, 2)
                self.assertIn("1 of 1 nodes not read", out)
                self.assertIn(said, err)
                self.assertNotIn("marbles42!", out + err)

    def test_the_other_nodes_are_still_read(self):
        class Cut:
            def get(self, path, params=None):
                raise IncompleteRead(b"")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = pve_notes.main([], config=SimpleNamespace(hypervisor_names=lambda: ["node00", "node01"]),
                                  api_factory=lambda name: Cut() if name == "node00" else Node(vm="admin / Marbles2x"))
        self.assertEqual(code, 2)
        self.assertIn("FOUND  node01 VM 1128", out.getvalue())


class PlainReadTests(unittest.TestCase):
    def read(self, answer, *arguments):
        shown = []
        pve_read.main(["node01", "/nodes/node01/x", *arguments], config=object(),
                      api_factory=lambda name: SimpleNamespace(get=lambda path, params=None: answer), out=shown.append)
        return shown[0]

    def test_a_plain_read_leaves_the_notes_out_and_says_so(self):
        answers = {
            "a machine": {"cores": 2, "description": "marbles42!", "list": [{"description": ""}]},
            "a machine's pending settings": [{"key": "cores", "value": 2}, {"key": "description", "value": "marbles42!", "pending": "marbles42! too"}],
            "a storage's content": [{"volid": "x", "cores": 2, "notes": "marbles42!"}],
            "a backup job": {"cores": 2, "comment": "marbles42!", "notes-template": "{{guestname}} marbles42!"},
        }
        for name, answer in answers.items():
            with self.subTest(name):
                plain = self.read(answer)
                self.assertNotIn("marbles42!", plain)
                self.assertIn("notes left out", plain)
                self.assertRegex(plain, r'"(cores|value)": 2')
                self.assertIn("marbles42!", self.read(answer, "--notes"))

    def test_the_settings_in_a_backup_lose_their_comment_lines(self):
        text = "#admin / marbles42!\n  #more marbles42!\ncores: 2\n[snapshot]\n#marbles42!\nmemory: 512"
        plain = self.read(text)
        self.assertNotIn("marbles42!", plain)
        self.assertIn("notes left out", plain)
        self.assertIn("cores: 2\\n[snapshot]\\nmemory: 512", plain)
        self.assertIn("marbles42!", self.read(text, "--notes"))
        self.assertEqual(self.read("cores: 2"), '"cores: 2"')

    def test_an_error_has_no_text_of_the_servers(self):
        for error, said in ((ApiError("GET", "/nodes/node01/x", 403, "marbles42!"), "pve-read: /nodes/node01/x gave the status 403"),
                            (IncompleteRead(b"marbles42!"), "pve-read: /nodes/node01/x could not be read (IncompleteRead)")):
            def get(path, params=None, error=error):
                raise error
            shown, errors = [], []
            code = pve_read.main(["node01", "/nodes/node01/x"], config=object(), api_factory=lambda name, get=get: SimpleNamespace(get=get),
                                 out=shown.append, err=errors.append)
            self.assertEqual((code, shown, errors), (1, [], [said]))


if __name__ == "__main__":
    unittest.main()
