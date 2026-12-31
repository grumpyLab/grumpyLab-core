"""Root's public keys from root-keys.yaml: the list's check, the lines a host gets, and what is said of keys added by hand.

The role itself is rehearsed on a sandbox guest (test-root-keys.yml), with a real sshd.
"""

import base64
import importlib.util
from importlib.machinery import SourceFileLoader
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import root_keys_config as check  # noqa: E402

PLAYBOOKS = ROOT / "orchestration/ansible/playbooks"
_spec = importlib.util.spec_from_file_location("root_keys_filters", PLAYBOOKS / "filter_plugins/root_keys.py")
filters = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(filters)


def key(seed: int) -> str:
    kind = b"ssh-ed25519"
    blob = len(kind).to_bytes(4, "big") + kind + (32).to_bytes(4, "big") + bytes([seed]) * 32
    return f"ssh-ed25519 {base64.b64encode(blob).decode()}"


# The beginning of a private key's text is in it, and no key.
SECRET = base64.b64encode(b"openssh-key-v1\0" + b"an invented text" * 4).decode()
ONE = {"name": "bastion01", "owner": "an operator", "public_key": f"{key(1)} from somewhere", "addresses": ["192.0.2.47", "198.51.100.47"], "hosts": ["managed_linux"]}
TWO = {"name": "bastion02", "owner": "an operator", "public_key": key(2), "addresses": ["192.0.2.48"], "hosts": ["app01"]}
INVENTORY = {"all": {"children": {"managed_linux": {"children": {"vms": None}}, "vms": {"hosts": {"app01": None, "app02": None}}, "appliances": {"hosts": {"nas01": None}}}}}


class ListTests(unittest.TestCase):
    def errors(self, data):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for path, content in ((check.CONFIG, data), (Path("metadata/inventory/private/hosts.yml"), INVENTORY)):
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(content if isinstance(content, str) else yaml.safe_dump(content))
            return check.validate(root)

    def test_a_sound_list_an_empty_one_and_none(self):
        self.assertEqual(self.errors({"root_keys": [ONE, TWO]}), [])
        self.assertEqual(self.errors({"root_keys": []}), [])
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(check.validate(Path(folder)), [])

    def test_what_is_refused_and_no_key_is_quoted(self):
        private = "-----BEGIN OPENSSH " + "PRIVATE KEY-----"
        for change, said in (({"public_key": private}, "is not a public key"), ({"public_key": 'from="*" ' + key(1)}, "must start with its type"), ({"public_key": key(1)[:-9]}, "is damaged"),
                             ({"addresses": []}, "accepted from everywhere"), ({"addresses": None}, "accepted from everywhere"), ({"addresses": "192.0.2.47"}, "accepted from everywhere"),
                             ({"addresses": ["192.0.2.0/24"]}, "exactly one IPv4"), ({"addresses": ["*"]}, "exactly one IPv4"), ({"addresses": ["bastion01"]}, "exactly one IPv4"),
                             ({"addresses": ["127.0.0.1"]}, "a host's own address"), ({"addresses": ["192.0.2.47", "192.0.2.47"]}, "an address is listed twice"),
                             ({"hosts": []}, "list inventory hosts"), ({"hosts": ["app09"]}, "hosts[0]: is not in the inventory"), ({"hosts": ["nas01"]}, "not in managed_linux"),
                             ({"owner": ""}, "say who works"), ({"name": "Bastion 01"}, "short name of the host"), ({"password": "x"}, "1 field(s) too many"), ({"address": "192.0.2.1"}, "1 field(s) too many")):
            with self.subTest(change=change):
                errors = "\n".join(self.errors({"root_keys": [{**ONE, **change}]}))
                self.assertIn(said, errors)
                self.assertNotIn(key(1).split()[1][:40], errors)
                self.assertNotIn("PRIVATE KEY", errors)
        self.assertIn("root_keys[1].name: the name is listed twice", "\n".join(self.errors({"root_keys": [ONE, {**TWO, "name": "bastion01"}]})))
        self.assertIn("the key is listed twice", "\n".join(self.errors({"root_keys": [ONE, {**TWO, "public_key": key(1)}]})))
    def test_a_private_key_in_any_field_is_refused_and_never_shown(self):
        """The converge asks the same of the list, and says as little."""
        kind = b"ssh-ed25519"
        halves = b"".join(len(part).to_bytes(4, "big") + part for part in (kind, bytes(32), bytes([7]) * 64))
        both = base64.b64encode(halves).decode()  # the form in which an agent gets a private key, with the right type
        for change, field in (({"addresses": [SECRET]}, "addresses[0]"), ({"addresses": ["192.0.2.47", SECRET]}, "addresses[1]"), ({"addresses": SECRET}, "addresses"), ({"owner": SECRET}, "owner"),
                              ({"public_key": f"ssh-ed25519 {SECRET}"}, "public_key"), ({"public_key": f"ssh-ed25519 {both}"}, "public_key"), ({"public_key": f"{key(1)} {SECRET}"}, "public_key"),
                              ({"public_key": key(1).replace("ssh-ed25519", "ssh-rsa", 1)}, "public_key"), ({"name": SECRET}, "name"), ({"hosts": [SECRET]}, "hosts[0]"), ({"hosts": SECRET}, "hosts"), ({SECRET: 1}, None)):
            with self.subTest(field=field, change=list(change)):
                entries = [TWO, {**ONE, **change}]
                [error] = self.errors({"root_keys": entries})
                self.assertTrue(error.startswith(f"root-keys.yaml root_keys[1]{'.' + field if field else ''}: "), error)
                said = [error]
                if field != "hosts[0]":  # only the inventory shows that this one is no host
                    for ask in (lambda: filters.root_keys_read(yaml.safe_dump({"root_keys": entries})), lambda: filters.root_keys_for(entries, "app01", ["managed_linux"])):
                        with self.assertRaises(ValueError) as raised:
                            ask()
                        said.append(str(raised.exception))
                if field and field.split("[")[0] in ("addresses", "public_key", "name"):
                    self.assertIn(f"[1].{field}: ", "; ".join(filters.root_keys_refused(entries)))
                    with self.assertRaises(ValueError) as raised:
                        filters.root_keys_from(entries)
                    said += [str(raised.exception), *filters.root_keys_refused(entries)]
                for text in said:
                    self.assertNotIn(SECRET[:20], text)
                    self.assertNotIn(both[:20], text)

    def test_a_file_that_is_no_yaml_is_not_shown_either(self):
        with self.assertRaises(ValueError) as raised:
            filters.root_keys_read(f"root_keys:\n  - name: bastion01\n  {SECRET}\n  x: [\n")
        self.assertRegex(str(raised.exception), r"^root-keys.yaml is not valid YAML \(line \d+\)$")
        self.assertIsNone(raised.exception.__cause__)
        self.assertEqual(filters.root_keys_read(yaml.safe_dump({"root_keys": [ONE]})), [ONE])

    def test_the_whole_file(self):
        for text in ("root_keys:\n", "keys: []\n", "root_keys: {}\n", "root_keys: []\nother: 1\n"):
            self.assertIn("expected one list", "\n".join(self.errors(text)), text)


class LineTests(unittest.TestCase):
    def test_which_host_gets_which(self):
        both = [ONE, TWO]
        self.assertEqual(filters.root_keys_for(both, "app01", ["vms", "managed_linux"]), both)
        self.assertEqual(filters.root_keys_for(both, "app02", ["vms", "managed_linux"]), [ONE])
        self.assertEqual(filters.root_keys_for(both, "nas01", ["appliances"]), [])
        with self.assertRaisesRegex(ValueError, "must be a list"):
            filters.root_keys_for(None, "app01", [])

    def test_the_file_has_each_key_with_its_addresses_alone(self):
        self.assertEqual(filters.root_keys_text([ONE, TWO]).splitlines()[1:],
                         [f'from="192.0.2.47,198.51.100.47" {key(1)} bastion01', f'from="192.0.2.48" {key(2)} bastion02'])
        self.assertEqual(filters.root_keys_text([]), "")
        self.assertEqual(filters.root_keys_from([ONE, TWO]), ["192.0.2.47", "198.51.100.47", "192.0.2.48"])

    def test_a_converge_refuses_what_would_let_others_in(self):
        """It doesn't run make config-check first."""
        for change in ({"addresses": []}, {"addresses": ["*"]}, {"addresses": ["192.0.2.0/24"]}, {"addresses": ['192.0.2.1",command="x']}, {"addresses": None}, {"name": "a b"}, {"public_key": "x"}, {"public_key": None}):
            with self.subTest(change=change):
                self.assertTrue(filters.root_keys_refused([TWO, {**ONE, **change}])[0].startswith(f"[1].{next(iter(change))}"))
                with self.assertRaises(ValueError):
                    filters.root_keys_from([{**ONE, **change}])
        self.assertEqual(filters.root_keys_refused([ONE, TWO]), [])

    def test_the_files_that_sshd_reads(self):
        answer = "port 22\nauthorizedkeysfile .ssh/authorized_keys %h/.ssh/authorized_keys2 /etc/ssh/authorized_keys.d/%u /etc/keys/%u\npermitrootlogin yes\n"
        files = filters.root_keys_files(answer)
        self.assertEqual(filters.root_keys_paths(files), ["/root/.ssh/authorized_keys", "/root/.ssh/authorized_keys2", "/etc/keys/root"])
        self.assertEqual(filters.root_keys_paths(["none"]), [])

    def test_keys_added_by_hand_are_named(self):
        text = "\n".join(("# a note", "", f"{key(9)} somebody's; key", f'from="192.0.2.47" {key(1)} the listed one', f"{key(1)} again", f'from="192.0.2.47,192.0.2.99" {key(1)}',
                          f'no-pty,command="echo \'Please login as the user \\"debian\\"\'; exit 142" {key(8)} x', "nonsense", f'command="a b",from="192.0.2.*" {key(1)} z'))
        found = filters.root_keys_others([("/root/.ssh/authorized_keys", text)], [ONE])
        self.assertEqual([entry["open"] for entry in found], [False, False, True, True, False, True])
        self.assertRegex(found[0]["what"], r"^/root/\.ssh/authorized_keys, line 3: SHA256:[\w+/]{43} \(somebody\?s\? key\)$")
        self.assertIn("line 8: not a key", found[4]["what"])
        self.assertNotIn(key(9).split()[1], str(found))
        self.assertEqual(filters.root_keys_others([("/x", None)], []), [])


def says(permit="yes", password="yes", files=".ssh/authorized_keys .ssh/authorized_keys2", more=""):
    return f"port 22\npermitrootlogin {permit}\npasswordauthentication {password}\nkbdinteractiveauthentication no\nauthorizedkeysfile {files}\n{more}"


class SettingsTests(unittest.TestCase):
    """What sshd is told. Nothing in it may loosen what a host says by itself."""

    OURS = filters.FILE

    def settings(self, entries, answer, permit="prohibit-password"):
        return filters.root_keys_settings(entries, answer, permit)

    def test_without_a_key_only_the_password_goes(self):
        """PermitRootLogin isn't said, so a stricter one stays."""
        for was in ("no", "forced-commands-only", "without-password", "yes"):
            with self.subTest(was):
                found = self.settings([], says(was))
                self.assertEqual(found["text"].splitlines()[1:], ["Match User root", "    PasswordAuthentication no", "    KbdInteractiveAuthentication no"])
                self.assertEqual((found["opened"], found["stops"]), ("", was == "yes"))
        self.assertEqual(self.settings([], says(), ""), {"text": "", "opened": "", "stops": False})  # a Proxmox node
        self.assertIn("    PermitRootLogin no\n", self.settings([], says(), "no")["text"])  # an agent host
        self.assertFalse(self.settings([], says(password="no"))["stops"])

    def test_a_key_is_read_from_its_addresses_alone(self):
        found = self.settings([ONE], says("without-password", files=f"none .ssh/authorized_keys {self.OURS}"))
        self.assertEqual(found["text"].splitlines()[1:4], ["Match User root Address 192.0.2.47,198.51.100.47", f"    AuthorizedKeysFile .ssh/authorized_keys {self.OURS}", "    PermitRootLogin prohibit-password"])
        # A Proxmox node keeps root's password from everywhere, unless its own setting is stricter.
        self.assertNotIn("PermitRootLogin", self.settings([ONE], says(), "")["text"])
        self.assertIn("PermitRootLogin prohibit-password", self.settings([ONE], says("no"), "")["text"])
        self.assertEqual(found["opened"], "")

    def test_a_host_that_says_no_is_opened_for_the_listed_addresses_and_keys_alone(self):
        found = self.settings([ONE], says("no"))
        self.assertEqual(found["text"].splitlines()[1:5], ["Match User root Address 192.0.2.47,198.51.100.47", f"    AuthorizedKeysFile {self.OURS}", "    PermitRootLogin prohibit-password", "Match User root"])
        self.assertEqual(found["text"].count("PermitRootLogin"), 1)
        self.assertEqual(found["opened"], "no")
        # Not for a key that couldn't come in.
        shut = self.settings([ONE], says("no", more="pubkeyauthentication no\n"))
        self.assertEqual((shut["opened"], "PermitRootLogin" in shut["text"]), ("", False))

    def test_an_agent_host_gets_the_final_text_at_once(self):
        """Its own converge comes after the base, and sets for the whole host what the base sees in the next run."""
        before = [says(), says("without-password"), says("no"), says("no", files="/etc/ssh/authorized_keys.d/%u")]
        after = says("without-password", password="no", files="/etc/ssh/authorized_keys.d/%u", more="allowusers root@192.0.2.47\n")
        texts = {filters.root_keys_settings([ONE], answer, "prohibit-password", own_files=False)["text"] for answer in [*before, after]}
        self.assertEqual(len(texts), 1)
        self.assertIn(f"    AuthorizedKeysFile {self.OURS}\n    PermitRootLogin prohibit-password\n", texts.pop())
        self.assertEqual(len({filters.root_keys_settings([], answer, "no", own_files=False)["text"] for answer in [*before, after]}), 1)

    def test_a_key_with_a_command_that_works_today_goes_on_working(self):
        found = self.settings([TWO], says("forced-commands-only"))
        self.assertIn(f"    AuthorizedKeysFile .ssh/authorized_keys .ssh/authorized_keys2 {self.OURS}\n    PermitRootLogin prohibit-password\n", found["text"])
        self.assertEqual(found["opened"], "forced-commands-only")
        texts = [("/root/.ssh/authorized_keys", f'{key(9)} plain\nno-pty,command="backup" {key(8)} with one')]
        self.assertEqual([entry["command"] for entry in filters.root_keys_others(texts, [])], [False, True])

    def test_whether_a_password_is_taken(self):
        for answer, taken in ((says(), True), (says(password="no"), False), (says("without-password"), False), (says("no"), False), (says(password="no").replace("kbdinteractiveauthentication no", "kbdinteractiveauthentication yes"), True),
                              (says(more="authenticationmethods publickey,password\n"), False), (says(more="authenticationmethods publickey,password password\n"), True), (says(more="pubkeyauthentication no\n"), True)):
            self.assertIs(filters.root_keys_password(answer), taken, answer)

    def test_why_a_listed_key_does_not_get_in(self):
        ours = f".ssh/authorized_keys {self.OURS}"
        for more, permit, why in (("", "yes", ""), ("", "no", "PermitRootLogin is no"), ("allowusers alice\nallowusers bob\n", "yes", "AllowUsers"), ("allowusers alice\nallowusers root\n", "yes", ""), ("allowusers root@192.0.2.47\n", "yes", ""),
                                  ("allowusers root@192.0.2.0/24\n", "yes", ""), ("allowusers root@192.0.2.9\n", "yes", "AllowUsers"), ("allowusers *@192.0.2.*\n", "yes", ""), ("denyusers root\n", "yes", "DenyUsers"), ("denyusers root@192.0.2.9\n", "yes", ""),
                                  ("pubkeyauthentication no\n", "yes", "PubkeyAuthentication is no"), ("authenticationmethods publickey,password\n", "yes", "AuthenticationMethods is"), ("authenticationmethods publickey,password publickey\n", "yes", "")):
            with self.subTest(more=more, permit=permit):
                found = filters.root_keys_shut_out(says(permit, files=ours, more=more), "192.0.2.47")
                self.assertTrue(found.startswith(why) if why else found == "", found)
        self.assertIn("doesn't read", filters.root_keys_shut_out(says(), "192.0.2.47"))

    def test_what_else_lets_root_in(self):
        self.assertEqual(filters.root_keys_other_ways(says(more="authorizedkeyscommand none\ntrustedusercakeys none\nhostbasedauthentication no\n")), [])
        self.assertEqual(filters.root_keys_other_ways(says(more="authorizedkeyscommand /usr/bin/keys %u\ntrustedusercakeys /etc/ssh/ca.pub\nhostbasedauthentication yes\n")), ["AuthorizedKeysCommand", "TrustedUserCAKeys", "HostbasedAuthentication"])

    def test_the_real_reason_why_sshd_could_not_be_asked(self):
        for said, named, advice in (("unshare: unshare failed: Operation not permitted", "doesn't permit", False), ("mount: /etc/x: permission denied.", "doesn't permit", False),
                                    ("debug2: load_server_config: filename /x\n/etc/ssh/sshd_config: line 3: Bad configuration option: x", "refuses its settings: /etc/ssh/sshd_config: line 3", True), ("", "no reason given", True)):
            found = filters.root_keys_fault(said)
            self.assertIn(named, found)
            self.assertNotIn("debug2", found)
            self.assertIs("sshd -t names the fault" in found, advice)


class DecidesTests(unittest.TestCase):
    """The role decides only where root's way in is the same from every address, and a key is one."""

    def blocks(self, text):
        return filters.root_keys_blocks([["/etc/ssh/x.conf", base64.b64encode(text if isinstance(text, bytes) else text.encode()).decode()]])

    def test_a_block_by_address_port_host_or_group_counts(self):
        for criteria in ("Address 10.0.0.0/8", "LocalAddress 192.0.2.1", "LocalPort 2222", "Host *.example.net", "Group wheel", "RDomain x", "User root Address 10.0.0.0/8", "User r* Host x", "User alice,root Group wheel", "address=10.0.0.0/8", "Something new", "User", 'User "root'):
            for setting in ("PermitRootLogin yes", 'PasswordAuthentication "yes"', "authenticationmethods=any", '"PubkeyAuthentication" no', "AllowUsers root", "Include /etc/ssh/more.conf", "ForceCommand /bin/true", "NobodyKnowsThis 1"):
                with self.subTest(criteria=criteria, setting=setting):
                    self.assertEqual(self.blocks(f"Port 22\nMatch {criteria}\n  # a note\n\tBanner none\n  {setting}\n  {setting}\n"), [f"/etc/ssh/x.conf, line 2 (Match {criteria})"])

    def test_what_holds_from_everywhere_or_not_for_root_does_not(self):
        for text in ("PermitRootLogin yes\nPasswordAuthentication yes\n", "Match all\n PermitRootLogin yes\n", "Match User root\n PermitRootLogin no\n", "Match User alice Address 10.0.0.0/8\n PasswordAuthentication yes\n", "Match User !root,* Group wheel\n PasswordAuthentication yes\n",
                     "Match Address 10.0.0.0/8\n X11Forwarding no\n AllowTcpForwarding no\n", "Match Address 10.0.0.0/8\nMatch all\n PermitRootLogin no\n", "#Match Address 10.0.0.0/8\n PermitRootLogin yes\n", "", "\n  \n"):
            self.assertEqual(self.blocks(text), [], text)

    def test_what_can_not_be_read_for_certain_counts(self):
        self.assertEqual(filters.root_keys_blocks([]), ["sshd doesn't say which files it reads"])
        self.assertEqual(filters.root_keys_blocks([["/etc/ssh/x.conf", None]]), ["/etc/ssh/x.conf, which can't be read"])
        self.assertEqual(self.blocks(b"Port 22\n\xff\xfe yes\n"), ["/etc/ssh/x.conf, line 2, which can't be read for certain"])

    def test_sshd_names_the_files(self):
        said = "debug2: load_server_config: filename /etc/ssh/sshd_config\ndebug2: load_server_config: done config len = 3\ndebug2: load_server_config: filename /etc/ssh/trial/a b.conf\r\ndebug2: load_server_config: filename /etc/ssh/ours.conf\ndebug2: load_server_config: filename /etc/ssh/sshd_config\n"
        self.assertEqual(filters.root_keys_read_files(said, "/etc/ssh/ours.conf"), ["/etc/ssh/sshd_config", "/etc/ssh/trial/a b.conf"])

    def test_where_the_role_does_not_decide(self):
        def left(answer, permit="prohibit-password", blocks=(), entries=()):
            return filters.root_keys_left(list(blocks), answer, permit, list(entries))
        self.assertEqual(left(says()), "")
        self.assertIn("by x.conf, line 2 (Match Host y)", left(says(), blocks=["x.conf, line 2 (Match Host y)"]))
        for more, why in (("pubkeyauthentication no\n", "PubkeyAuthentication is no"), ("authenticationmethods publickey,password\n", "AuthenticationMethods is publickey,password"), ("authenticationmethods password\n", "AuthenticationMethods is password"), ("authenticationmethods publickey,publickey publickey,password\n", "AuthenticationMethods is")):
            self.assertIn(why, left(says(more=more)))
            # Nothing is lost there: root has no way in with a password.
            for answer in (says("no", more=more), says("without-password", more=more + "gssapiauthentication yes\n")):
                self.assertEqual(left(answer), "")
        for more in ("authenticationmethods any\n", "authenticationmethods publickey\n", "authenticationmethods publickey,password publickey\n"):
            self.assertEqual(left(says(more=more)), "")
        # A Proxmox node: without a key the role says nothing there at all, and with one a block matters.
        self.assertEqual(left(says(more="pubkeyauthentication no\n"), permit="", blocks=["x"]), "")
        self.assertNotEqual(left(says(), permit="", blocks=["x"], entries=[ONE]), "")

    def test_a_changed_entry_stays_where_the_role_does_not_decide(self):
        """A key is listed as long as its key material is, with another name or other addresses too."""
        now = {"keys": filters.root_keys_text([ONE, TWO]), "sshd": filters.root_keys_settings([ONE, TWO], says(), "prohibit-password")["text"]}
        self.assertEqual(filters.root_keys_leave(now, [ONE, TWO]), now)
        changed = {**ONE, "name": "bastion09", "addresses": ["198.51.100.47", "192.0.2.50"], "public_key": key(1) + " another comment"}
        found = filters.root_keys_leave(now, [changed, TWO, {**TWO, "name": "bastion03", "public_key": key(3), "addresses": ["192.0.2.47"]}])
        self.assertEqual(found["keys"], filters.root_keys_text([changed, TWO]))  # changed in place, and the new key isn't added
        # The withdrawn address is closed, also though the new key comes from there, and the added one isn't opened.
        self.assertIn("Match User root Address 198.51.100.47,192.0.2.48\n    AuthorizedKeysFile", found["sshd"])
        self.assertEqual(filters.root_keys_gone(now["keys"], [changed, TWO]), [])

    def test_the_roles_own_opening_goes_with_the_last_key_that_needs_it(self):
        for was in ("no", "forced-commands-only", "without-password", "yes"):
            for permit in ("prohibit-password", ""):
                with self.subTest(was=was, permit=permit):
                    now = {"keys": filters.root_keys_text([ONE]), "sshd": filters.root_keys_settings([ONE], says(was), permit)["text"]}
                    self.assertEqual(filters.root_keys_opening(now["sshd"]), [] if (was, permit) == ("yes", "") or (was, permit) == ("without-password", "") else ONE["addresses"])
                    found = filters.root_keys_leave(now, [])
                    self.assertEqual(found["keys"], "")
                    self.assertNotIn("Address", found["sshd"])
                    self.assertEqual("PasswordAuthentication no" in found["sshd"], bool(permit))  # what else the role had set stays
                    self.assertEqual(found["sshd"] == "", not permit)
                    self.assertEqual(filters.root_keys_leave(found, []), found)
                    self.assertRegex(filters.root_keys_gone(now["keys"], [])[0], r"^bastion01 \(SHA256:")
        nothing = {"keys": "", "sshd": ""}
        self.assertEqual(filters.root_keys_leave(nothing, [ONE]), nothing)


class LastWayTests(unittest.TestCase):
    """On a host where the role doesn't decide, a changed entry must not cost root its last way in."""

    OURS, NOTHING = filters.FILE, {"changed": [], "replaced": [], "withdrawn": []}

    def installed(self, entries, was="yes"):
        return {"keys": filters.root_keys_text(entries), "sshd": filters.root_keys_settings(entries, says(was), "prohibit-password")["text"]}

    def lost(self, now, entries, own=None):
        own = own or says()
        return filters.root_keys_would_lose(now, filters.root_keys_leave(now, entries), entries, own)

    def test_a_replaced_address_or_key_is_named_and_stops(self):
        for was in ("yes", "no"):
            now = self.installed([TWO], was)
            for change in ({"addresses": ["192.0.2.50"]}, {"public_key": key(3)}, {"addresses": ["192.0.2.50"], "name": "bastion09"}):
                with self.subTest(was=was, change=change):
                    self.assertEqual(self.lost(now, [{**TWO, **change}], says(was)), {"changed": [] if "public_key" in change else [change.get("name", "bastion02")], "replaced": ["bastion02"] if "public_key" in change else [], "withdrawn": []})

    def test_a_withdrawn_key_is_not_called_a_changed_entry(self):
        now, new = self.installed([ONE]), {**TWO, "name": "bastion03", "public_key": key(3)}
        self.assertEqual(self.lost(now, [new]), {"changed": [], "replaced": [], "withdrawn": ["bastion01"]})
        # As the message says: with no entry for the host it goes.
        self.assertEqual(self.lost(now, []), self.NOTHING)
        gone = filters.root_keys_leave(now, [])
        self.assertEqual(gone["keys"], "")
        # And as it says too: what is put back counts as new, and waits.
        self.assertEqual(filters.root_keys_leave(gone, [ONE, new]), gone)

    def test_what_still_leaves_a_key_goes_on(self):
        now = self.installed([ONE, TWO])
        for entries in ([ONE, TWO], [{**ONE, "addresses": ["192.0.2.50"]}, TWO], [{**ONE, "public_key": key(3)}, TWO], [{**ONE, "addresses": ["192.0.2.47", "192.0.2.50"]}], []):
            self.assertEqual(self.lost(now, entries), self.NOTHING)
        self.assertEqual(self.lost({"keys": "", "sshd": ""}, [ONE]), self.NOTHING)  # none was there: nothing is lost
        # A host whose sshd reads the file for everybody needs no block of the role's.
        everywhere = {"keys": filters.root_keys_text([TWO]), "sshd": ""}
        own = says("prohibit-password", files="/etc/ssh/authorized_keys.d/%u")
        self.assertEqual(self.lost(everywhere, [{**TWO, "addresses": ["192.0.2.50"]}], own), self.NOTHING)
        self.assertEqual(self.lost(everywhere, [{**TWO, "public_key": key(3)}], own), {"changed": [], "replaced": ["bastion02"], "withdrawn": []})

    def test_an_added_address_works_when_another_key_comes_from_it(self):
        now = self.installed([ONE, TWO])
        after = filters.root_keys_leave(now, [ONE, {**TWO, "addresses": ["192.0.2.48", "192.0.2.47", "192.0.2.50"]}])
        self.assertEqual(filters.root_keys_working(after, says())[key(2).split()[1]], ["192.0.2.48", "192.0.2.47"])

    def test_which_ways_are_left(self):
        def left(both, own, by_hand=()):
            return filters.root_keys_remain(both, own, filters.root_keys_others([("/root/.ssh/authorized_keys", "\n".join(by_hand))], []))
        none, listed = self.installed([]), self.installed([TWO])
        plain, command = key(9), f'command="backup" {key(8)}'
        self.assertEqual(left(listed, says()), ["the listed keys from 192.0.2.48"])
        # The base has refused the password already, and the last key goes.
        self.assertEqual(left(none, says()), [])
        self.assertEqual(left(none, says(), ["nonsense"]), [])
        self.assertEqual(left(none, says(), [plain]), ["the keys in root's own files, as named above"])
        self.assertEqual(left(none, says("no"), [plain]), [])
        self.assertEqual(left(none, says("forced-commands-only"), [plain]), [])
        self.assertEqual(left(none, says("forced-commands-only"), [command]), ["the keys in root's own files, as named above"])
        self.assertEqual(left(none, says(more="pubkeyauthentication no\n"), [plain]), [])
        self.assertEqual(left(none, says(more="trustedusercakeys /etc/ssh/ca.pub\n")), ["TrustedUserCAKeys"])
        self.assertEqual(left({"keys": "", "sshd": ""}, says()), ["the password"])  # not refused yet
        shut = {"keys": "", "sshd": filters.root_keys_settings([], says(), "no")["text"]}
        self.assertEqual(left(shut, says(), [plain]), [])
        # An agent host's own converge shuts out root's own keys right after this.
        by_hand = filters.root_keys_others([("/root/.ssh/authorized_keys", plain)], [])
        self.assertEqual(filters.root_keys_remain(listed, says(more="trustedusercakeys /etc/ssh/ca.pub\n"), by_hand, own_files=False), ["the listed keys from 192.0.2.48"])


class WiringTests(unittest.TestCase):
    def test_the_base_has_it_and_no_guest_gets_the_real_list(self):
        [base] = yaml.safe_load((PLAYBOOKS / "converge-base.yml").read_text())
        [role] = [role for role in base["roles"] if role["role"] == "root_keys"]
        self.assertNotIn("when", role)  # every host, the nodes and the agent hosts too
        for name in ("converge-base.yml", "validate-root-keys.yml"):
            text = " ".join(yaml.safe_load((PLAYBOOKS / name).read_text())[0]["vars"]["base_root_keys"].split())
            self.assertTrue(text.startswith("{{ [] if sandbox_guest | default(false) | bool"), text)
            self.assertTrue(text.endswith("| root_keys_read if base_root_keys_file is exists else none }}"), text)  # no file is no empty list
        for name in ("converge-agent-host.yml", "validate-agent-host.yml"):
            play = yaml.safe_load((PLAYBOOKS / name).read_text())[-1]
            self.assertIn("base_root_keys | default([], true) if sandbox_guest", " ".join(play["vars"]["agent_host_root_from"].split()))

    def test_only_the_agent_hosts_own_converge_handles_root_there(self):
        """The base for all hosts reaches the agent hosts too, and by itself it would leave root's other ways open."""
        [base] = yaml.safe_load((PLAYBOOKS / "converge-base.yml").read_text())
        [role] = [role for role in base["roles"] if role["role"] == "root_keys"]
        self.assertIn("'agent_hosts' in group_names and not base_of_an_agent_host", role["root_keys_elsewhere"])
        naming = [path.name for path in PLAYBOOKS.glob("*.yml") for play in yaml.safe_load(path.read_text()) or [] if (play.get("vars") or {}).get("base_of_an_agent_host")]
        self.assertEqual(naming, ["converge-agent-host.yml"])

    def test_the_configurations_checks_run_it(self):
        self.assertIn("\tpython3 scripts/root_keys_config.py\n", (ROOT / "Makefile").read_text())
        self.assertIn("root_keys_config.validate(root)", (ROOT / "scripts/validate-config.py").read_text())

    def test_the_record_of_a_run_is_no_operators_file(self):
        """Both roles change sshd's settings, each with files of its own."""
        names = [yaml.safe_load((ROOT / f"orchestration/ansible/roles/{role}/defaults/main.yml").read_text()) for role in ("root_keys", "local_users")]
        self.assertFalse({value for value in names[0].values() if isinstance(value, str) and value.startswith("/var")} & set(map(str, names[1].values())))


class GrantTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        loader = SourceFileLoader("agent_access_sudo_roots", str(ROOT / "scripts/agent-access-sudo"))
        cls.tool = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        sys.modules[loader.name] = cls.tool
        loader.exec_module(cls.tool)

    def test_the_hosts_with_a_private_half_are_found_without_pyyaml(self):
        hosts = [self.tool.Host(name, f"{name}.lab.example.net", "root") for name in ("app01", "bastion01", "bastion02")]
        flow = "root_keys:\n  - {name: bastion02, owner: x, public_key: y, addresses: [192.0.2.1], hosts: [app01]}\n"
        turned = "root_keys:\n  - owner: x\n    # name: app01\n    hosts: [app01]\n    name: 'bastion01'\n"
        for text in (yaml.safe_dump({"root_keys": [ONE, TWO]}), yaml.safe_dump({"root_keys": [ONE]}, sort_keys=False), flow, turned, "root_keys: []\n", ""):
            with self.subTest(text=text):
                listed = {entry["name"] for entry in (yaml.safe_load(text) or {}).get("root_keys") or []}
                self.assertEqual(self.tool.root_key_holders(hosts, text), [host.name for host in hosts if host.name in listed])

    def test_the_operator_says_yes_each_time(self):
        for answer, goes_on in (("everywhere\n", True), ("yes\n", False), (None, False)):
            with self.subTest(answer=answer), mock.patch("typed_confirmation.ask", return_value=answer), mock.patch("builtins.print") as said:
                if goes_on:
                    self.tool.confirm_root_keys(["bastion01"])
                else:
                    with self.assertRaisesRegex(self.tool.UsageError, "nothing was changed"):
                        self.tool.confirm_root_keys(["bastion01"])
                self.assertIn("root on every host that accepts it, the agent hosts", said.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
