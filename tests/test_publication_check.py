"""The publication check, on an invented lab: which files it reads, the lab-value scan, and what it says."""

import contextlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publication_check as pc  # noqa: E402

# Invented values. Secrets are put together at run time, so that this file holds none.
KEY_BODY = "AAAAC3NzaC1lZDI1NTE5AAAAIK" + "Q7fakeKestrelHeronPlover0123456789abcdefXYZ"
HASH = "$" + "6$" + "invented.salt$" + "Zq" * 20
QUOTE = "the oper" + "ator, 2031-04-05: keep it"
PVE_MAC = "bc:24:" + "11:aa:bb:cc"  # Proxmox VE's prefix
PEM_BODY = "\n".join(("MIIBfakeCertificateLine" + str(n)) * 3 for n in range(4))

CONFIG = {
    "services/dns/zones/lab.example.net.yaml": """\
        ---
        '':
          type: NS
          values: [ns-a.lab.example.net.]
        kestrel01:
          type: A
          value: 10.77.3.21
        heron-box:
          type: CNAME
          value: kestrel01.lab.example.net.
        gamma:
          type: A
          value: 10.77.3.22
        """,
    "metadata/inventory/private/hosts.yml": """\
        all:
          vars:
            ansible_user: wrenadmin
          children:
            servers:
              hosts:
                plover02:
                  ansible_host: 10.77.3.40
        """,
    "metadata/networks/segments.yaml": """\
        network_segments:
          primary:
            cidr: 10.77.3.0/24
          everything:
            cidr: 10.0.0.0/8
        dns:
          resolvers: [10.77.3.1, 1.1.1.1]
          search_domain: lab.example.net
        """,
    "metadata/config/private/ldap/directory.yaml": """\
        identity_server:
          bind_dn: uid=larkbind,ou=people,dc=lab,dc=example,dc=net
        """,
    "metadata/config/shared/defaults/base.yaml": f"""\
        local_users_managed_users:
          - name: finchops
            password: "{HASH}"
        interfaces: [enx02a1b2c3d4e5]
        """,
    "metadata/config/private/agent-access.yaml": f"""\
        agent_access_public_keys:
          agent-ro:
            - key: ssh-ed25519 {KEY_BODY} invented
        """,
    "hosts/infra/vms.yaml": """\
        vms:
          - name: osprey03
            node: kestrel01
            mac: 02:5E:00:11:22:33
        """,
    "docs/records/observed.yaml": """\
        guests:
          - name: tern04
            nodes: [plover02]
        """,
    "metadata/config/private/ssh/known_hosts": f"kestrel01 ssh-ed25519 {KEY_BODY}\n",
    "metadata/config/private/proxmox/ca/kestrel01.pem":
        f"-----BEGIN CERTIFICATE-----\n{PEM_BODY}\n-----END CERTIFICATE-----\n",
}

PUBLIC = {
    "README.md": "A clean core file about gamma, test and 127.0.0.1 and 192.0.2.10.\n",
    "docs/guide.md": "Log in to kestrel01 as finchops.\nThe network is 10.0.0.0/8.\n",
    "src/tool.py": "HOST = 'osprey03.lab.example.net'\n",
}
MARKER = pc.checkout_paths.MARKER
ZONE = "services/dns/zones/lab.example.net.yaml"


class LabTests(unittest.TestCase):
    """An invented core, and an invented lab's configuration in a folder of its own."""

    def setUp(self):
        self.root, self.config = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.addCleanup(shutil.rmtree, self.config)
        for name, text in PUBLIC.items():
            self.write(name, text)
        for name, text in {**CONFIG, MARKER: "example: false\n"}.items():
            self.configure(name, textwrap.dedent(text))
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.git_add()

    def write(self, name, text, folder=None):
        path = (folder or self.root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def configure(self, name, text):
        self.write(name, text, self.config)

    def git_add(self):
        subprocess.run(["git", "-C", str(self.root), "add", "-A"], check=True)

    def values(self):
        return pc.build_values(self.config)

    def findings(self, name):
        return pc.scan(self.root, [name], self.values())

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = pc.main([*args, "--root", str(self.root), "--config-dir", str(self.config)])
        return code, out.getvalue(), err.getvalue()


class ValueTests(LabTests):
    def test_values_come_from_every_kind_of_source(self):
        values = self.values()
        words = values.words
        for word, kind in (("kestrel01", "host"), ("heron-box", "host"), ("plover02", "host"),
                           ("osprey03", "host"), ("tern04", "host"), ("lab.example.net", "domain"),
                           ("kestrel01.lab.example.net", "fqdn"), ("dc=lab,dc=example", "domain"),
                           ("wrenadmin", "account"), ("larkbind", "account"), ("finchops", "account")):
            self.assertEqual(words.get(word), kind, word)
        self.assertIn("025e00112233", values.macs)
        self.assertIn("02a1b2c3d4e5", values.macs)
        self.assertEqual({str(n) for n in values.networks}, {"10.77.3.0/24"})
        self.assertEqual(sorted(v.split()[0] for v in values.keys.values()), ["certificate", "key"])

    def test_a_list_of_jump_hosts_is_read_inline_and_as_a_block(self):
        forms = {"inline": "agent_access_jump_hosts: [snipe01.lab.example.net, snipe02]\n",
                 "block": "agent_access_jump_hosts:\n  - snipe01.lab.example.net\n  - snipe02\n",
                 "single": "agent_access_jump_host: snipe02\n"}
        for form, text in forms.items():
            with self.subTest(form=form):
                self.configure("metadata/config/private/agent-access.yaml", text)
                words = self.values().words
                self.assertEqual(words.get("snipe02"), "host")
                if form != "single":
                    self.assertEqual(words.get("snipe01.lab.example.net"), "fqdn")
                self.write("docs/planted.md", "Hop through snipe02 first.\n")
                self.assertIn(("host", "snipe02"), {(f.kind, f.value) for f in self.findings("docs/planted.md")})

    def test_storage_ids_are_lab_values_but_proxmox_defaults_are_not(self):
        self.configure("hosts/hypervisors/proxmox-standalone-nodes.yaml",
                       "hypervisors:\n  - name: kestrel01\n    storage: [local, local-lvm, nfs-heron_kestrel_01]\n")
        self.configure("metadata/config/private/proxmox-templates.yaml",
                       "targets:\n  a: {transfer_storage: nfs-plover-xfer, datastore_id: local-lvm}\n")
        words = self.values().words
        self.assertEqual(words.get("nfs-heron_kestrel_01"), "storage")
        self.assertEqual(words.get("nfs-plover-xfer"), "storage")
        for default in ("local", "local-lvm"):
            self.assertNotIn(default, words)
        self.write("docs/planted.md", "Dump onto nfs-heron_kestrel_01 first.\n")
        self.assertIn(("storage", "nfs-heron_kestrel_01"), {(f.kind, f.value) for f in self.findings("docs/planted.md")})

    def test_common_words_and_generic_values_are_left_out(self):
        values = self.values()
        for word in ("gamma", "agent-ro", "net"):
            self.assertNotIn(word, values.words)
        self.assertNotIn("10.0.0.0/8", {str(n) for n in values.networks})
        self.assertFalse(any(str(a) == "1.1.1.1" for a in values.addresses))

    def test_a_missing_source_fails(self):
        shutil.rmtree(self.config / "metadata/networks")
        with self.assertRaisesRegex(pc.CheckError, "metadata/networks/segments.yaml"):
            self.values()

    def test_recorded_readings_are_read_where_there_are_any(self):
        self.assertIn("tern04", self.values().words)
        shutil.rmtree(self.config / "docs/records")
        self.assertNotIn("tern04", self.values().words)


class ScanTests(LabTests):
    def plant(self, text, name="docs/planted.md"):
        self.write(name, text)
        return {(f.kind, f.value.lower()) for f in self.findings(name)}

    def test_service_names_the_core_derives_are_no_lab_value_but_their_full_names_are(self):
        self.configure(ZONE, (self.config / ZONE).read_text() + textwrap.dedent("""\
            ldap01:
              type: A
              value: 10.77.3.30
            ns2:
              type: A
              value: 10.77.3.31
            ldap1:
              type: A
              value: 10.77.3.32
            """))
        found = self.plant("ldap01 and ns2, ldap01.lab.example.net at 10.77.3.30, ns2.lab.example.net, ldap1\n")
        self.assertNotIn(("host", "ldap01"), found)
        self.assertNotIn(("host", "ns2"), found)
        self.assertIn(("fqdn", "ldap01.lab.example.net"), found)
        self.assertIn(("fqdn", "ns2.lab.example.net"), found)
        self.assertIn(("address", "10.77.3.30"), found)
        self.assertIn(("host", "ldap1"), found)  # not a name the core derives (it writes ldap01)

    def test_a_planted_value_of_each_kind_is_found(self):
        found = self.plant(textwrap.dedent(f"""\
            ssh to Kestrel01, or heron-box.lab.example.net
            TOKEN_PLOVER02=x
            route 10.77.3.99 and 10.77.3.0/24
            mac 02-5e-00-11-22-33 and {PVE_MAC} on enx02a1b2c3d4e5
            base dc=lab,dc=example,dc=net for larkbind
            key ssh-ed25519 {KEY_BODY}
            cert {PEM_BODY.splitlines()[-1]}
            hash {HASH}
            {QUOTE}
            """))
        kinds = {kind for kind, _ in found}
        self.assertEqual(kinds, {"host", "fqdn", "address", "mac", "domain", "account", "key",
                                 "password-hash", "quote"})
        self.assertIn(("host", "kestrel01"), found)
        self.assertIn(("host", "plover02"), found)
        self.assertIn(("fqdn", "heron-box.lab.example.net"), found)
        self.assertIn(("address", "10.77.3.99"), found)
        self.assertIn(("mac", "bc2411aabbcc"), found)
        self.assertIn(("mac", "02a1b2c3d4e5"), found)
        self.assertEqual(sum(1 for kind, _ in found if kind == "key"), 2)

    def test_clean_text_has_no_findings(self):
        self.assertEqual(self.findings("README.md"), [])
        self.assertEqual(self.plant("kestrel010 and xkestrel01 and 10.77.30.1 and 110.77.3.1\n"), set())

    def test_a_file_name_is_scanned(self):
        self.write("docs/kestrel01-notes.md", "nothing\n")
        found = self.findings("docs/kestrel01-notes.md")
        self.assertEqual([(f.line, f.kind) for f in found], [(0, "host")])

    def test_secret_values_are_never_printed(self):
        self.write("docs/guide.md", f"{HASH}\nssh-ed25519 {KEY_BODY}\n{PEM_BODY}\n")
        self.git_add()
        code, out, err = self.run_main("list")
        self.assertEqual(code, 0, err)
        self.assertIn("password-hash (not shown)", out)
        self.assertIn("key key sha256:", out)
        for secret in (HASH, KEY_BODY[-32:], "invented.salt", PEM_BODY.splitlines()[1]):
            self.assertNotIn(secret, out + err)

    def test_slapd_and_nginx_are_services_names(self):
        # A certificate's entry names the service to restart (certificates.yaml).
        for name in ("slapd", "nginx", "pveproxy"):
            self.configure("hosts/infra/more.yaml", f"vms: [{{name: {name}}}]\n")
            self.assertEqual(self.plant(f"systemctl restart {name}\n"), set())

    def test_only_the_four_known_public_roots_pass(self):
        roots = pc.node_pins.ROOTS.read_text()
        made = {}
        for name in ("a node's own CA", "an unknown public root"):  # both are certificates that aren't on the list
            made[name] = subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                                         "-keyout", "/dev/null", "-days", "30", "-subj", f"/O=Invented/CN={name}"],
                                        check=True, capture_output=True, text=True).stdout
        self.configure("metadata/config/private/proxmox/ca/kestrel01.pem", "".join(made.values()) + roots)
        self.write("docs/roots.md", roots)
        self.assertEqual(self.findings("docs/roots.md"), [])
        for name, certificate in made.items():
            with self.subTest(name):
                self.write("docs/guide.md", certificate)
                self.assertEqual({finding.kind for finding in self.findings("docs/guide.md")}, {"key"})
        # One letter more or less, and it isn't the known root any more.
        block = pc.node_pins.BLOCK.search(roots)[0]
        self.assertTrue(pc.node_pins.known_root(block))
        self.assertFalse(pc.node_pins.known_root(block.replace("MII", "MIJ", 1)))
        self.assertFalse(pc.node_pins.known_root(block + "\n" + made["a node's own CA"]))

    def test_the_cores_own_containers_are_no_lab_value_and_another_service_is(self):
        self.configure("metadata/config/private/podman/services.yaml",
                       "podman_pod_services: [{name: cert-get-put, host: podman77}, {name: family-photos, host: podman77}]\n")
        self.assertEqual(self.plant("cert-get-put and family-photos on podman77\n"), {("host", "family-photos"), ("host", "podman77")})

    def test_podman_is_a_programs_name_and_its_default_networks(self):
        # The firewall's settings name that network (podman/services.yaml).
        self.configure("metadata/config/private/podman/services.yaml",
                       "podman_container_networks: [{name: podman, interface: podman0, subnet: 10.88.0.0/16}]\n")
        self.assertEqual(self.plant("podman ps, podman0 with 10.88.0.0/16\n"), set())
        # Only that very network: another one beside it stays a lab value.
        self.configure("metadata/config/private/podman/services.yaml",
                       "podman_container_networks: [{name: podman, interface: podman0, subnet: 10.89.0.0/16}]\n")
        self.assertEqual(self.plant("podman0 with 10.89.0.0/16\n"), {("address", "10.89.0.0/16")})
        # A host whose name only begins with it stays a lab value.
        self.configure("hosts/podman/hosts.yaml", "podman_hosts: [{name: podman77}, {name: podman-box}]\n")
        self.assertEqual(self.plant("podman on podman77 and podman-box\n"), {("host", "podman77"), ("host", "podman-box")})


class CheckTests(LabTests):
    def setUp(self):
        super().setUp()
        for name in PUBLIC:
            self.write(name, "Nothing of the lab.\n")

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.root), "-c", "commit.gpgsign=false", "-c", "user.name=Bot",
                        "-c", "user.email=bot@example.com", *args], check=True, capture_output=True)

    def test_a_clean_core_passes(self):
        code, out, err = self.run_main("check")
        self.assertEqual(code, 0, err)
        self.assertIn("passed: 3 files", out)

    def test_a_planted_name_fails_with_its_place_and_kind_but_not_its_value(self):
        self.write("docs/guide.md", "Fine.\nLog in to kestrel01.\n")
        code, out, err = self.run_main("check")
        self.assertEqual(code, 1)
        self.assertIn("docs/guide.md:2: host", err)
        self.assertNotIn("kestrel01", out + err)

    def test_a_new_file_that_git_does_not_know_yet_is_read_an_ignored_one_is_not(self):
        self.write(".gitignore", "drafts/\n")
        self.write("drafts/a.md", "kestrel01\n")
        self.assertEqual(self.run_main("check")[0], 0)
        self.write("docs/new.md", "10.77.3.99\n")
        code, _, err = self.run_main("check")
        self.assertEqual(code, 1)
        self.assertIn("docs/new.md:1: address", err)

    def test_a_text_to_post_is_read_alone_also_when_git_ignores_it(self):
        self.write("docs/guide.md", "kestrel01\n")
        self.write(".gitignore", "drafts/\n")
        self.write("drafts/pr.md", "ok\nplover02\n")
        code, _, err = self.run_main("check", "drafts/pr.md")
        self.assertEqual(code, 1)
        self.assertIn("drafts/pr.md:2: host", err)
        self.assertNotIn("docs/guide.md", err)
        self.write("drafts/pr.md", "ok\n")
        self.assertEqual(self.run_main("check", "drafts/pr.md")[0], 0)
        code, _, err = self.run_main("check", "drafts/other.md")
        self.assertEqual(code, 1)
        self.assertIn("not a file: drafts/other.md", err)

    def test_the_branchs_own_messages_and_name_are_read(self):
        self.git("commit", "-q", "-m", "Before the branch, on kestrel01")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("checkout", "-q", "-b", "fix-plover02")
        self.git("commit", "-q", "--allow-empty", "-m", "Clean title", "-m", "for osprey03")
        code, _, err = self.run_main("check")
        self.assertEqual(code, 1)
        self.assertIn("branch name:1: host", err)
        self.assertRegex(err, r"commit [0-9a-f]{12} message:3: host")
        self.assertEqual(err.count("message:"), 1)

    def test_without_an_origin_main_it_says_that_the_messages_were_not_read(self):
        self.assertIn("commit messages were not read, there is no origin/main", self.run_main("check")[1])
        self.git("commit", "-q", "-m", "First")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.assertNotIn("were not read", self.run_main("check")[1])

    def test_a_configurations_file_in_the_core_is_refused_by_its_place_alone(self):
        """A real one that lands here by mistake; make check and the public CI have no values to know it by."""
        self.configure(MARKER, "example: true\n")
        for name in ("hosts/infra/kestrel01.yaml", ZONE, "metadata/config/private/dns-server.yaml", MARKER,
                     "iac/terraform/environments/private/vms.tf"):
            with self.subTest(name=name):
                self.write(name, "nothing: known\n")
                for options in ((), ("--allow-example",)):
                    code, out, err = self.run_main("check", *options)
                    self.assertEqual(code, 1)
                    self.assertIn("files of a configuration are in the core", err)
                    self.assertIn(": 1 file\n", err)
                    self.assertNotIn("kestrel01", out + err)  # the name of the file may be a value
                (self.root / name).unlink()
        self.write("metadata/config/shared/templates/service.yaml", "the core's own\n")
        self.write("tests/config/hosts/infra/vms.yaml", "test: data\n")
        self.assertEqual(self.run_main("check", "--allow-example")[0], 0)

    def test_a_value_in_a_path_is_not_shown(self):
        self.write("docs/kestrel01/plover02-notes.md", "also osprey03\n")
        code, out, err = self.run_main("check")
        self.assertEqual(code, 1)
        self.assertIn("docs/[…]/[…]:1: host", err)
        self.assertIn("docs/[…]/[…] (file name): host", err)
        for value in ("kestrel01", "plover02", "osprey03"):
            self.assertNotIn(value, out + err)

    def test_an_example_is_no_clean_result(self):
        self.write("docs/guide.md", "kestrel01\n")
        self.configure(MARKER, "example: true\n")
        for args in ((), ("docs/guide.md",), ("docs/guide.md", "--allow-example")):
            with self.subTest(args=args):
                code, out, err = self.run_main("check", *args)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("nothing was scanned", err)
        # As a part of make check it passes, and says what it didn't do.
        code, out, _ = self.run_main("check", "--allow-example")
        self.assertEqual(code, 0)
        self.assertIn("Nothing was scanned", out)

    def test_what_was_accepted_is_kept_in_the_configuration(self):
        self.write("docs/guide.md", "kestrel01\n")
        self.assertEqual(self.run_main("check")[0], 1)
        self.assertEqual(self.run_main("check", "--accept")[0], 0)
        self.assertNotIn("kestrel01", (self.config / pc.ACCEPTED).read_text())
        self.assertFalse((self.root / pc.ACCEPTED).exists())
        self.assertEqual(self.run_main("check")[0], 0)
        self.write("docs/guide.md", "kestrel01\nplover02\n")
        code, _, err = self.run_main("check")
        self.assertEqual(code, 1)
        self.assertIn("docs/guide.md:2: host", err)
        self.assertNotIn("docs/guide.md:1:", err)


# The operator of the invented lab, planted at run time like the secrets above.
OPERATOR = ["Pat " + "Kestrelson", "pat.k" + "@mail.example.org", "patk" + "-gh"]


class PlacesTests(LabTests):
    """Commit data, tickets and pull requests, with the operator's identity from the configuration."""

    def setUp(self):
        super().setUp()
        self.configure(pc.IDENTITY, "operator_identity:\n" + "".join(f"  - {v}\n" for v in OPERATOR))
        self.git_add()

    def commit(self, message, author=("Example Bot", "bot@example.com")):
        env = {**os.environ, "GIT_AUTHOR_NAME": author[0], "GIT_AUTHOR_EMAIL": author[1],
               "GIT_COMMITTER_NAME": "Example Bot", "GIT_COMMITTER_EMAIL": "bot@example.com"}
        subprocess.run(["git", "-C", str(self.root), "-c", "commit.gpgsign=false", "commit", "-q",
                        "--allow-empty", "-m", message], check=True, env=env)
        return subprocess.run(["git", "-C", str(self.root), "rev-parse", "HEAD"], capture_output=True,
                              text=True, check=True).stdout.strip()[:12]

    def test_identity_values_are_lab_values_everywhere(self):
        values = self.values()
        for value in OPERATOR:
            self.assertEqual(values.words[value.lower()], "identity")
        self.write("docs/planted.md", f"Written by {OPERATOR[0]}, mail {OPERATOR[1].upper()}\n")
        found = {(f.kind, f.value.lower()) for f in self.findings("docs/planted.md")}
        self.assertEqual(found, {("identity", OPERATOR[0].lower()), ("identity", OPERATOR[1])})

    def test_commit_data_and_ref_names_are_read(self):
        clean = self.commit("Add the invented lab")
        planted = self.commit("Fix kestrel01 for 10.77.3.99", author=(OPERATOR[0], OPERATOR[1]))
        subprocess.run(["git", "-C", str(self.root), "branch", "fix-kestrel01"], check=True)
        code, out, err = self.run_main("history")
        self.assertEqual(code, 1, err)
        self.assertIn(f"commit {planted} author:1: identity {OPERATOR[0]}", out)
        self.assertIn(f"commit {planted} author:1: identity {OPERATOR[1]}", out)
        self.assertIn(f"commit {planted} message:1: host kestrel01", out)
        self.assertIn(f"commit {planted} message:1: address 10.77.3.99", out)
        self.assertIn("ref name:1: host kestrel01", out)
        self.assertNotIn(clean, out)

    def test_an_accepted_place_is_not_reported_again(self):
        first = self.commit("Fix kestrel01", author=(OPERATOR[0], OPERATOR[1]))
        code, out, _ = self.run_main("history", "--accept")
        self.assertEqual(code, 0)
        accepted = (self.config / pc.ACCEPTED).read_text()
        for value in (OPERATOR[0].lower(), OPERATOR[1], "kestrel01"):
            self.assertNotIn(value, accepted.lower())  # a hash, not the value
        code, out, _ = self.run_main("history")
        self.assertEqual(code, 0, out)
        self.assertIn("no new findings", out)
        second = self.commit("Also heron-box.lab.example.net")
        code, out, _ = self.run_main("history")
        self.assertEqual(code, 1)
        self.assertNotIn(first, out)
        self.assertIn(f"commit {second} message:1: fqdn heron-box.lab.example.net", out)

    def test_tickets_pull_requests_and_comments_are_read(self):
        lists = {
            "issues": [{"number": 7, "title": "kestrel01 is down", "body": "ok\nsee 10.77.3.99",
                        "user": {"login": OPERATOR[2]}},
                       {"number": 8, "title": "Clean", "body": None, "user": {"login": "someone"},
                        "pull_request": {}}],
            "pulls": [{"number": 8, "head": {"ref": "fix-kestrel01"}}],
            "issues/comments": [{"id": 31, "issue_url": "https://x/issues/7", "body": f"thanks {OPERATOR[0]}",
                                 "user": {"login": "someone"}}],
            "pulls/comments": [{"id": 41, "pull_request_url": "https://x/pulls/8", "body": "fine",
                                "user": {"login": OPERATOR[2]}}],
        }
        asked = []

        def items(path):
            asked.append(path)
            return lists[path.split("/", 3)[3].split("?")[0]]

        found = {(f.path, f.line, f.kind, f.value.lower()) for place, n, text in pc.github_items("o/r", items)
                 for f in pc.scan_text(place, n, text, self.values())}
        self.assertEqual(found, {
            ("ticket #7 title", 1, "host", "kestrel01"),
            ("ticket #7 text", 2, "address", "10.77.3.99"),
            ("ticket #7 author", 1, "identity", OPERATOR[2]),
            ("pull request #8 branch", 1, "host", "kestrel01"),
            ("comment 31 on #7", 1, "identity", OPERATOR[0].lower()),
            ("review comment 41 on #8 author", 1, "identity", OPERATOR[2]),
        })
        self.assertTrue(all(path.startswith("repos/o/r/") for path in asked))

    def test_a_bad_identity_list_stops_the_check(self):
        self.configure(pc.IDENTITY, "operator_identity: Pat\n")
        with self.assertRaises(pc.CheckError):
            self.values()
        self.configure(pc.IDENTITY, "other: 1\n")
        self.assertEqual(pc.identity(self.config), [])

    def test_github_needs_a_repository_name(self):
        code, _, err = self.run_main("github")
        self.assertEqual(code, 1)
        self.assertIn("github needs --repo OWNER/NAME", err)



class TestDataTests(unittest.TestCase):
    """tests/config against the same paths in a real configuration (invented values here)."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root, self.config = self.tmp / "core", self.tmp / "config"

    def write(self, relative, test, real):
        for base, text in ((self.root / "tests/config", test), (self.config, real)):
            (base / relative).parent.mkdir(parents=True, exist_ok=True)
            (base / relative).write_text(text)

    def errors(self):
        return pc.test_data_errors(self.root, self.config)

    def test_invented_data_passes(self):
        self.write("hosts/a.yaml", "vmid: 9001\nnote: written for the tests by hand\n",
                   "vmid: 4321\nnote: inspected on the console by the operator\n")
        self.assertEqual(self.errors(), [])

    def test_shared_numbers_hex_ids_macs_and_notes_fail_without_showing_the_value(self):
        self.write("hosts/a.yaml", "vmid: 4321\nid: backup-c0ffee12\nmac: 52:54:00:12:34:56\nnote: copied from the real file here\n",
                   "vmid: 4321\nid: backup-c0ffee12\nmac: 52:54:00:12:34:56\nnote: copied from the real file here\n")
        errors = "\n".join(self.errors())
        for kind in ("a number", "a hex id", "a MAC address", "a text"):
            self.assertIn(kind, errors)
        for value in ("4321", "c0ffee12", "52:54:00:12:34:56", "copied from"):
            self.assertNotIn(value, errors)

    def test_generic_values_and_code_pass(self):
        self.write("hosts/a.yaml", "ttl: 3600\nblock: {start: 9100, end: 9199}\n", "ttl: 3600\nblock: {start: 9100, end: 9199}\n")
        code = 'locals {\n  hypervisor = one([for h in local.hypervisors : h if h.name == local.node])\n}\n'
        self.write("iac/terraform/environments/private/main.tf", code, code)
        self.write("iac/terraform/environments/private/.terraform.lock.hcl", 'h1:0123456789abcdef', 'h1:0123456789abcdef')
        self.assertEqual(self.errors(), [])

    def test_a_file_without_a_counterpart_is_not_compared(self):
        (self.root / "tests/config/hosts").mkdir(parents=True)
        (self.root / "tests/config/hosts/only-here.yaml").write_text("vmid: 4321\n")
        self.config.mkdir()
        self.assertEqual(self.errors(), [])

if __name__ == "__main__":
    unittest.main()
