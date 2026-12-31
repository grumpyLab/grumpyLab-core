# check-fast: slow (833 s)
"""make certificates-bootstrap: certificates from the toolbox (grumpyLab-core#262).

The refusals, the due read and the token's handling, in local plays against
certificates made here. Nothing reaches a certificate authority or a DNS
provider: the plays run in check mode, or stop at a refusal."""

import datetime as dt
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ANSIBLE = ROOT / "orchestration/ansible"
PLAYBOOKS = ANSIBLE / "playbooks"
COLLECTION = ANSIBLE / "collections/ansible_collections/grumpylab/cert_get_put"
sys.path.insert(0, str(PLAYBOOKS / "filter_plugins"))

from certificates_bootstrap import certificates_store_problem  # noqa: E402

TOKEN = "token-of-the-bootstrap-test-only"


def recipe(target):
    match = re.search(rf"^{re.escape(target)}:([^\n]*)\n((?:\t[^\n]*\n)+)", (ROOT / "Makefile").read_text(), re.M)
    if not match:
        raise AssertionError(f"no target {target}")
    return match.group(1), match.group(2)


def mountinfo(*points):
    """Lines as /proc/self/mountinfo writes them; the fifth field is the mount point."""
    lines = ["21 1 0:20 / / rw,relatime - overlay overlay rw"]
    lines += [f"{30 + n} 21 0:{40 + n} / {point} rw - bind /dev/x rw" for n, point in enumerate(points)]
    return "\n".join(lines) + "\n"


class StoreTests(unittest.TestCase):
    KEYS = "/workspace/config/secrets/runtime"
    STORE = KEYS + "/certificates"

    def problem(self, *points, store=STORE, keys=KEYS):
        return certificates_store_problem(mountinfo(*points), store, keys)

    def test_a_store_in_the_key_folder_under_the_checkouts_mount_passes(self):
        self.assertEqual(self.problem("/workspace/grumpyLab", "/workspace/config", "/run/grumpylab-agent"), "")

    def test_a_store_outside_the_key_folder_is_refused(self):
        for store in ("/var/lib/grumpylab/certificates", "/workspace/config/secrets/runtime-old/certificates",
                      self.KEYS, self.KEYS + "/../certificates"):
            with self.subTest(store=store):
                self.assertIn("must be inside the configuration's key folder", self.problem(store=store))

    def test_a_mount_at_or_below_the_store_is_named(self):
        for point in (self.STORE, self.STORE + "/production"):
            with self.subTest(point=point):
                self.assertIn(f"{point} is mounted there", self.problem("/workspace/config", point))

    def test_a_name_that_only_starts_the_same_is_not_a_mount_in_it(self):
        self.assertEqual(self.problem(self.STORE + "-old"), "")

    def test_unset_or_relative_paths_are_refused(self):
        self.assertIn("must both be set", self.problem(store=""))
        self.assertIn("must both be set", self.problem(keys=""))
        self.assertIn("absolute paths", self.problem(store="secrets/runtime/certificates", keys="secrets/runtime"))

    def test_escaped_spaces_are_read(self):
        self.assertIn("/k f/certificates is mounted there",
                      certificates_store_problem(mountinfo("/k\\040f/certificates"), "/k f/certificates", "/k f"))


class WiringTests(unittest.TestCase):
    def test_the_target_passes_the_settings_and_never_cert_get_put_only(self):
        needs, body = recipe("certificates-bootstrap")
        self.assertIn("certificates-collection", needs)
        self.assertIn("$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/certificates-bootstrap.yml $(CERTIFICATES_BOOTSTRAP_ARGS) "
                      "$(ANSIBLE_CHECK_ARGS)", body)
        self.assertNotIn("CERTIFICATES_ONLY_ARGS", body)
        makefile = (ROOT / "Makefile").read_text()
        self.assertIn("CERTIFICATES_ACME ?= staging\n", makefile)
        self.assertIn("-e @$(ANSIBLE_PLAYBOOK_DIR)/vars/certificates-bootstrap.yml -e certificates_acme=$(CERTIFICATES_ACME)",
                      makefile)
        # Always, so the store never falls back to the collection's default in the container layer.
        self.assertIn('-e \'{"certificates_store": "$(CERTIFICATES_STORE)", "certificates_key_dir": "$(CERTIFICATES_KEY_DIR)"}\'',
                      makefile)
        self.assertIn("CERTIFICATES_STORE ?= $(CERTIFICATES_KEY_DIR)/certificates\n", makefile)

    def test_the_token_is_declared_except_for_a_preview(self):
        self.assertIn("certificates-bootstrap: private export GRUMPYLAB_SECRETS = $(if $(ANSIBLE_CHECK),,CERT_GET_PUT_DNS_TOKEN)\n",
                      (ROOT / "Makefile").read_text())

    def test_the_settings_make_the_toolbox_the_get_host(self):
        settings = yaml.safe_load((PLAYBOOKS / "vars/certificates-bootstrap.yml").read_text())
        self.assertEqual(settings["cert_get_put_runner"], "local")
        self.assertEqual(settings["cert_get_put_get_host"], "localhost")
        self.assertEqual(settings["cert_get_put_state_dir"], "{{ certificates_store }}")
        self.assertIs(settings["cert_get_put_get_become"], False)
        self.assertIs(settings["cert_get_put_timer_enabled"], False)
        self.assertEqual(settings["cert_get_put_dns_credentials_file"], "")
        # The lookup, read as the play runs: never a value in the file.
        self.assertEqual(settings["cert_get_put_dns_credentials"],
                         {"dns_cloudflare_api_token": "{{ lookup('ansible.builtin.env', 'CERT_GET_PUT_DNS_TOKEN') }}"})


def certificate(name, days_left):
    """A self-signed certificate for one name, with this many days left."""
    return certificate_and_key(name, days_left)[0]


def certificate_and_key(name, days_left):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    now = dt.datetime.now(dt.timezone.utc)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    built = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
             .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=90 - days_left))
             .not_valid_after(now + dt.timedelta(days=days_left))
             .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
             .sign(key, hashes.SHA256()))
    return (built.public_bytes(serialization.Encoding.PEM).decode(),
            key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode())


class StoreListingTests(unittest.TestCase):
    """make certificates-store: names and dates, never a key."""

    def setUp(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        self.addCleanup(sys.path.remove, str(ROOT / "scripts"))
        import certificates_store
        self.describe = certificates_store.describe
        self.store = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.store)

    def test_the_target_runs_the_listing_with_the_store(self):
        _, body = recipe("certificates-store")
        self.assertIn('scripts/certificates_store.py "$(CERTIFICATES_STORE)"', body)

    def test_names_and_dates_without_any_key(self):
        live = self.store / "production/live/dir-a-ldap"
        live.mkdir(parents=True)
        (live / "cert.pem").write_text(certificate("dir-a-ldap.lab.example.net", 60))
        (live / "privkey.pem").write_text("KEY-THAT-MUST-NOT-SHOW\n")
        (self.store / "credentials.ab12").mkdir()
        shown = "\n".join(self.describe(self.store))
        self.assertIn("staging: none", shown)
        self.assertIn("production: 1 certificate(s)", shown)
        self.assertRegex(shown, r"dir-a-ldap: dir-a-ldap\.lab\.example\.net; until \d{4}-\d\d-\d\d, (59|60) days left")
        self.assertIn("credentials.ab12", shown)
        self.assertNotIn("KEY-THAT-MUST-NOT-SHOW", shown)

    def test_no_store_yet(self):
        self.assertEqual(self.describe(self.store / "missing"), [f"{self.store / 'missing'}: no store yet"])


@unittest.skipUnless(shutil.which("ansible-playbook") and COLLECTION.is_dir(),
                     "needs ansible-playbook and the collection (make certificates-collection)")
class PlayTests(unittest.TestCase):
    """certificates-bootstrap.yml itself, with targets on this machine (connection local)."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        self.config = self.folder / "config"
        (self.config / "metadata/config/private").mkdir(parents=True)
        (self.config / "grumpylab-config.yaml").write_text("example: false\n")
        self.keys = self.folder / "runtime"
        self.store = self.keys / "certificates"
        self.installed = self.folder / "installed"
        self.installed.mkdir()
        # The folder every toolbox has; elsewhere than on an agent host, an empty stand-in.
        self.agent_root = self.folder / "grumpylab-agent"
        self.agent_root.mkdir()
        (self.agent_root / "README.md").write_text("No agent secrets\n")
        self.agent_set = self.agent_root / "secrets"
        self.mounts = self.folder / "mountinfo"
        self.mounts.write_text(mountinfo("/workspace/grumpyLab"))
        self.defaults = self.folder / "defaults.yml"
        self.defaults.write_text("cert_get_put_runner: podman\n")
        (self.folder / "ansible.cfg").write_text(
            "[defaults]\n"
            f"lookup_plugins = {ANSIBLE / 'plugins/lookup'}\n"
            f"collections_path = {ANSIBLE / 'collections'}\n")
        local = {"ansible_connection": "local", "ansible_python_interpreter": sys.executable, "ansible_become": False}
        (self.folder / "inventory.yml").write_text(yaml.safe_dump({"all": {"children": {
            "cert_get": {"hosts": {"getter": {}}},
            "directory": {"hosts": {"dir-a": local, "dir-b": local}},
            "webs": {"hosts": {"web-1": local}}}}}))
        entries = []
        for name, host in (("dir-a-ldap", "dir-a"), ("dir-b-ldap", "dir-b"), ("web", "web-1")):
            entries.append({"name": name, "names": [f"{name}.lab.example.net"], "renew_before_days": 45, "targets": [{
                "hosts": [host], "files": [{"content": "fullchain", "path": str(self.installed / f"{name}.pem")}]}]})
        (self.config / "metadata/config/private/certificates.yaml").write_text(yaml.safe_dump({
            "cert_get_put_certificates": entries, "cert_get_put_agree_tos": True,
            "cert_get_put_check_days": 14, "cert_get_put_dns_propagation_seconds": 30}))

    def install(self, name, days_left):
        (self.installed / f"{name}.pem").write_text(certificate(f"{name}.lab.example.net", days_left))

    def run_play(self, *options, acme="production", only=None, find_collection=False, plain=False, settings=()):
        extra = {
            "certificates_acme": acme,
            "certificates_store": str(self.store),
            "certificates_key_dir": str(self.keys),
            "certificates_bootstrap_agent_set": str(self.agent_set),
            "certificates_bootstrap_mountinfo": str(self.mounts),
            # The collection on main before its local runner still asks for an image.
            "cert_get_put_image": "docker.io/certbot/dns-cloudflare@sha256:" + "0" * 64,
            **dict(settings),
        }
        if only:
            extra["certificates_only"] = [only]
        if not find_collection:
            extra["certificates_bootstrap_collection_defaults"] = str(self.defaults)
        run = subprocess.run(
            ["ansible-playbook", *([] if plain else ["-vvv"]), "-i", "inventory.yml", "-e", f"@{PLAYBOOKS / 'vars/certificates-bootstrap.yml'}",
             "-e", json.dumps(extra), *options, str(PLAYBOOKS / "certificates-bootstrap.yml")],
            cwd=self.folder, capture_output=True, text=True, stdin=subprocess.DEVNULL,
            env={**os.environ, "ANSIBLE_CONFIG": str(self.folder / "ansible.cfg"), "GRUMPYLAB_CONFIG_DIR": str(self.config),
                 "ANSIBLE_NOCOLOR": "1", "CERT_GET_PUT_DNS_TOKEN": TOKEN,
                 **({"ANSIBLE_CALLBACK_RESULT_FORMAT": "yaml"} if plain else {})})
        if plain:
            self.assertNotIn(TOKEN, run.stdout + run.stderr)
            return run.returncode, run.stdout + run.stderr
        shown = " ".join((run.stdout + run.stderr).split())
        self.assertNotIn(TOKEN, shown)
        return run.returncode, shown

    def verdict(self, name, **options):
        """What scripts/certificates-run reads in the real play's output, as make prints it."""
        log = self.folder / "run.log"
        log.write_text(self.run_play("--check", only=name, plain=True, **options)[1])
        function = "staging_verdict" if options.get("acme") == "staging" else f"preview_verdict {name}"
        return subprocess.run(["bash", "-c", f'source "$1"; {function} "$2"', "bash", str(ROOT / "scripts/certificates-run"), str(log)],
                              check=True, capture_output=True, text=True).stdout.strip()

    def test_the_operators_script_reads_the_real_output(self):
        self.placeholder("dir-a-ldap", None)
        self.assertEqual(self.verdict("dir-a-ldap"), "request")
        self.assertEqual(self.verdict("web"), "converge")
        self.install("dir-b-ldap", 60)
        self.assertEqual(self.verdict("dir-b-ldap"), "nothing")
        self.install("dir-b-ldap", 20)
        self.assertEqual(self.verdict("dir-b-ldap"), "request")
        self.assertEqual(self.verdict("dir-b-ldap", acme="staging"), "request")
        # In the store already: get has nothing to request, and the server still needs it.
        live = self.store / "production/live/dir-a-ldap"
        live.mkdir(parents=True)
        for folder in (self.store, self.store / "production"):
            folder.chmod(0o700)  # the collection refuses a store that others can read
        (live / "cert.pem").write_text(certificate("dir-a-ldap.lab.example.net", 89))
        self.assertEqual(self.verdict("dir-a-ldap"), "install")
        (self.installed / "web.pem").mkdir()
        self.assertEqual(self.verdict("web"), "stop the preview reports a problem")

    # Leaves in the store what certbot leaves there. It can fail as certbot does, and then
    # shows its credentials, which the collection must take out.
    FAKE_CERTBOT = """#!{python}
import pathlib, sys
sys.path[:0] = [{tests!r}, {filters!r}]
from test_certificates_bootstrap import certificate_and_key
option = lambda name: [word.split("=", 1)[1] for word in sys.argv if word.startswith("--" + name + "=")]
store, name = pathlib.Path(option("config-dir")[0]), option("cert-name")[0]
with open({requests!r}, "a") as log:
    log.write(store.name + " " + name + "\\n")
credentials = pathlib.Path(option("dns-cloudflare-credentials")[0]).read_text()
if pathlib.Path({fails!r}).exists():
    sys.exit("Incorrect TXT record; " + credentials)
live = store / "live" / name
live.mkdir(parents=True)
pem, key = certificate_and_key(option("domain")[0], 90)
for file, text in (("cert", pem), ("chain", ""), ("fullchain", pem), ("privkey", key)):
    (live / (file + ".pem")).write_text(text)
(live / "privkey.pem").chmod(0o600)
(store / "renewal").mkdir(exist_ok=True)
(store / "renewal" / (name + ".conf")).write_text("archive_dir = " + str(store / "archive" / name) + "\\n")
"""

    def real_run(self, **options):
        """The play as the operator runs it, not in check mode: (exit code, output, the script's "trouble")."""
        certbot = self.folder / "certbot"
        certbot.write_text(self.FAKE_CERTBOT.format(
            python=sys.executable, tests=str(ROOT / "tests"), filters=str(PLAYBOOKS / "filter_plugins"),
            requests=str(self.folder / "requests"), fails=str(self.folder / "certbot-fails")))
        certbot.chmod(0o755)
        code, shown = self.run_play(plain=True, settings={
            "cert_get_put_certbot_command": str(certbot), "cert_get_put_backup_dir": str(self.folder / "backup")}.items(), **options)
        log = self.folder / "run.log"
        log.write_text(shown)
        trouble = subprocess.run(["bash", "-c", 'source "$1"; if trouble_in "$2"; then echo yes; else echo no; fi', "bash",
                                  str(ROOT / "scripts/certificates-run"), str(log)], check=True, capture_output=True, text=True).stdout.strip()
        return code, shown, trouble

    def requests(self):
        path = self.folder / "requests"
        return path.read_text().splitlines() if path.exists() else []

    def test_a_real_run_requests_and_installs(self):
        """Staging, then production with the install: check mode shows neither the request nor put."""
        self.placeholder("dir-a-ldap", None)
        self.install("dir-b-ldap", 60)
        temporary = (self.installed / "dir-a-ldap.pem").read_text()
        code, shown, trouble = self.real_run(acme="staging")
        self.assertEqual((code, trouble), (0, "no"), shown[-3000:])
        self.assertIn("Report that certbot failed", shown)  # the title that is there on every request
        self.assertEqual(self.requests(), ["staging dir-a-ldap", "staging dir-b-ldap", "staging web"])
        self.assertEqual((self.installed / "dir-a-ldap.pem").read_text(), temporary)

        code, shown, trouble = self.real_run(only="dir-a-ldap")
        self.assertEqual((code, trouble), (0, "no"), shown[-3000:])
        self.assertEqual(self.requests()[3:], ["production dir-a-ldap"])
        stored = (self.store / "production/live/dir-a-ldap/fullchain.pem").read_text()
        self.assertEqual((self.installed / "dir-a-ldap.pem").read_text().strip(), stored.strip())
        self.assertEqual(self.verdict("dir-a-ldap"), "nothing")
        self.assertEqual(list(self.store.glob("credentials.*")), [])

        # Lost on the server, still in the store: installed again without a request.
        self.placeholder("dir-a-ldap", None)
        self.assertEqual(self.verdict("dir-a-ldap"), "install")
        code, shown, trouble = self.real_run(only="dir-a-ldap")
        self.assertEqual((code, trouble), (0, "no"), shown[-3000:])
        self.assertEqual(len(self.requests()), 4)
        self.assertEqual((self.installed / "dir-a-ldap.pem").read_text().strip(), stored.strip())

    def test_a_failing_certbot_is_trouble_and_shows_no_token(self):
        (self.folder / "certbot-fails").touch()
        self.placeholder("dir-a-ldap", None)
        before = (self.installed / "dir-a-ldap.pem").read_text()
        for acme in ("staging", "production"):
            with self.subTest(acme=acme):
                code, shown, trouble = self.real_run(acme=acme, only="dir-a-ldap")  # looks for the token itself
                self.assertNotEqual(code, 0)
                self.assertEqual(trouble, "yes")
                self.assertIn("Incorrect TXT record", shown)
                self.assertEqual((self.installed / "dir-a-ldap.pem").read_text(), before)
                self.assertEqual(list(self.store.glob("credentials.*")), [])

    def refused(self, text, **options):
        code, shown = self.run_play("--check", **options)
        self.assertNotEqual(code, 0, shown[-3000:])
        self.assertIn(text, shown)
        self.assertNotIn("Due:", shown)

    def test_an_agent_host_is_refused_by_its_fetched_set(self):
        self.agent_set.mkdir()
        self.refused("This toolbox runs on an agent host")

    def test_an_agent_host_is_refused_by_the_sets_status_file(self):
        (self.agent_root / "secrets-status.json").write_text("{}\n")
        self.refused("This toolbox runs on an agent host")

    def test_the_operators_toolbox_with_the_empty_stand_in_passes(self):
        for name in ("dir-a-ldap", "dir-b-ldap", "web"):
            self.install(name, 60)
        code, shown = self.run_play("--check")
        self.assertEqual(code, 0, shown[-3000:])
        self.assertNotIn("This toolbox runs on an agent host", shown)
        self.assertIn("Nothing is due.", shown)

    def test_a_store_on_a_mount_is_refused(self):
        self.mounts.write_text(mountinfo(str(self.folder), str(self.store)))
        self.refused(f"{self.store} is mounted there")

    def test_a_store_outside_the_key_folder_is_refused(self):
        self.store = self.folder / "elsewhere"
        self.refused("must be inside the configuration's key folder")

    def test_the_store_is_always_passed(self):
        self.store = ""
        self.refused("CERTIFICATES_STORE and the key folder must both be set")

    def test_a_collection_without_the_local_runner_is_refused(self):
        self.defaults.write_text("cert_get_put_image: ''\n")
        self.refused("has no cert_get_put_runner")

    def collection_copy(self, defaults):
        """The installed collection, copied where the play's Ansible looks first, with these get settings."""
        copy = self.folder / "collections/ansible_collections/grumpylab/cert_get_put"
        shutil.copytree(COLLECTION, copy)
        (copy / "roles/get/defaults/main.yml").write_text(defaults)
        config = (self.folder / "ansible.cfg").read_text()
        (self.folder / "ansible.cfg").write_text(config.replace(
            "collections_path = ", f"collections_path = {self.folder / 'collections'}:"))

    def test_the_installed_collection_is_found_where_ansible_looks(self):
        self.collection_copy("cert_get_put_image: ''\n")
        code, shown = self.run_play("--check", find_collection=True)
        self.assertNotEqual(code, 0)
        self.assertIn("has no cert_get_put_runner", shown)
        shutil.rmtree(self.folder / "collections")
        self.collection_copy("cert_get_put_runner: podman\n")
        for name in ("dir-a-ldap", "dir-b-ldap", "web"):
            self.install(name, 60)
        code, shown = self.run_play("--check", find_collection=True)
        self.assertEqual(code, 0, shown[-3000:])
        self.assertIn("Nothing is due.", shown)

    def test_only_staging_or_production(self):
        self.refused("CERTIFICATES_ACME is staging or production", acme="custom")

    def test_a_killed_runs_credentials_are_removed_first(self):
        (self.store / "credentials.x1y2").mkdir(parents=True)
        (self.store / "credentials.x1y2/credentials").write_text("dns_cloudflare_api_token = left\n")
        self.install("dir-a-ldap", 60)
        self.install("dir-b-ldap", 60)
        self.install("web", 60)
        code, shown = self.run_play()
        self.assertEqual(code, 0, shown[-3000:])
        self.assertFalse((self.store / "credentials.x1y2").exists())

    def test_production_requests_only_what_the_targets_serve_as_due(self):
        self.install("dir-a-ldap", 60)
        self.install("dir-b-ldap", 20)
        # web has nothing installed: missing is due too.
        code, shown = self.run_play("--check")
        self.assertEqual(code, 0, shown[-3000:])
        self.assertIn("Due: dir-b-ldap, web", shown)
        self.assertIn("dir-a-ldap on dir-a: not due", shown)
        # The collection counts whole days left, so a certificate made with 20 has 19.
        self.assertRegex(shown, r"dir-b-ldap on dir-b: (19|20) days are left")
        self.assertIn("would be requested from the production environment", shown)

    def test_a_preview_only_reports_a_killed_runs_credentials(self):
        (self.store / "credentials.x1y2").mkdir(parents=True)
        for name in ("dir-a-ldap", "dir-b-ldap", "web"):
            self.install(name, 60)
        code, shown = self.run_play("--check")
        self.assertEqual(code, 0, shown[-3000:])
        self.assertRegex(shown, r"changed: \[localhost\] => \(item=\S*/credentials\.x1y2\)")
        self.assertTrue((self.store / "credentials.x1y2").is_dir())

    def placeholder(self, name, subject, *options):
        """openldap_server's own command for its temporary certificate, so that a change there is tested here."""
        tasks = yaml.safe_load((ANSIBLE / "roles/openldap_server/tasks/main.yml").read_text())
        command = next(task["ansible.builtin.command"]["cmd"] for task in tasks
                       if task["name"] == "Make a self-signed certificate until the real one is installed")
        self.assertIn("-days 30", command)
        command = (command.replace("{{ openldap_server_key_file }}", str(self.folder / "placeholder.key"))
                   .replace("{{ openldap_server_certificate_file }}", str(self.installed / f"{name}.pem")))
        self.assertNotIn("{{", command)
        words = shlex.split(command)
        if subject:
            words[words.index("-subj") + 1] = subject
        subprocess.run([*words, *options], check=True, capture_output=True)

    def test_a_services_temporary_certificate_is_due(self):
        # 30 days, inside the list's window of 45: the collection reports a problem and no reasons.
        self.placeholder("dir-a-ldap", None)
        self.install("dir-b-ldap", 60)
        self.install("web", 60)
        code, shown = self.run_play("--check")
        self.assertEqual(code, 0, shown[-3000:])
        self.assertIn("dir-a-ldap on dir-a: the names changed", shown)
        self.assertIn("Due: dir-a-ldap", shown)
        self.assertNotIn("Nothing is due.", shown)
        self.assertIn("would be requested from the production environment", shown)

    def test_the_lists_own_certificate_shorter_than_its_window_stops_the_run(self):
        # The right names and key type, for 30 days: requesting it again would never settle.
        self.placeholder("dir-a-ldap", "/CN=dir-a-ldap.lab.example.net",
                         "-addext", "subjectAltName=DNS:dir-a-ldap.lab.example.net")
        self.install("dir-b-ldap", 20)
        self.install("web", 60)
        self.refused("Nothing was requested. See the PROBLEM lines above for")
        code, shown = self.run_play("--check")
        self.assertRegex(shown, r"dir-a-ldap on dir-a: PROBLEM: .*the renewal window \(45 days\)")
        self.assertNotIn("would be requested", shown)

    def test_an_installed_certificate_that_cannot_be_read_stops_the_run(self):
        # A folder in its place fails to open for every user, root in the toolbox included.
        (self.installed / "dir-a-ldap.pem").mkdir()
        self.install("dir-b-ldap", 20)
        self.install("web", 60)
        self.refused("dir-a-ldap on dir-a: PROBLEM: the installed certificate could not be read: cannot read")
        self.refused("Nothing was requested.")

    def test_with_a_target_away_a_renewal_goes_on_and_a_first_certificate_waits(self):
        """One certificate for two hosts, of which dir-b can't be reached (core#559)."""
        settings = self.config / "metadata/config/private/certificates.yaml"
        listed = yaml.safe_load(settings.read_text())
        pair = {"name": "pair", "names": ["pair.lab.example.net"], "renew_before_days": 45, "targets": [{
            "hosts": ["directory"], "files": [{"content": "fullchain", "path": str(self.installed / "pair.pem")}]}]}
        listed["cert_get_put_certificates"].append(pair)
        settings.write_text(yaml.safe_dump(listed))
        inventory = yaml.safe_load((self.folder / "inventory.yml").read_text())
        inventory["all"]["children"]["directory"]["hosts"]["dir-b"] = {"ansible_connection": "ssh", "ansible_host": "127.0.0.1", "ansible_port": 1}
        (self.folder / "inventory.yml").write_text(yaml.safe_dump(inventory))
        self.install("dir-a-ldap", 60)
        self.install("web", 20)  # its only target answers
        left_out = "Not requested, because a target can't be reached and no other one has the certificate yet: pair."

        def preview(**options):
            code, shown = self.run_play("--check", **options)
            return code, shown.replace("\\u0027", "'").replace("''", "'")

        for days in (20, -3):  # due, and expired: the list's own all the same
            with self.subTest(days=days):
                self.install("pair", days)
                _, shown = preview()
                self.assertIn("WARNING: No login with root rights on dir-b", shown)
                self.assertIn("Due: pair, web", shown)
                self.assertNotIn("Not requested", shown.split("Name what is due and left out")[1])
        for what in ("a temporary certificate", "none"):
            with self.subTest(what=what):
                (self.installed / "pair.pem").unlink()
                if what != "none":
                    self.placeholder("pair", None)
                _, shown = preview()
                self.assertIn(left_out, shown)
                self.assertRegex(shown, r"Due: web\W")
                self.assertNotIn("Due: pair", shown)
                self.placeholder("pair", None)
        code, shown = preview(only="pair")  # by name it stops
        self.assertNotEqual(code, 0)
        self.assertIn("Nothing was requested.", shown)
        self.assertNotIn("Due:", shown)

    def test_nothing_due_requests_and_installs_nothing_even_with_an_empty_store(self):
        for name in ("dir-a-ldap", "dir-b-ldap", "web"):
            self.install(name, 60)
        code, shown = self.run_play()
        self.assertEqual(code, 0, shown[-3000:])
        self.assertIn("Nothing is due.", shown)
        self.assertNotIn("Choose the certificates that certbot supplies", shown)
        self.assertNotIn("Refuse staging certificates unless allowed", shown)
        self.assertFalse(self.store.exists())

    def test_one_certificate_by_name(self):
        code, shown = self.run_play("--check", only="web")
        self.assertEqual(code, 0, shown[-3000:])
        self.assertIn("Due: web", shown)
        self.assertNotIn("dir-a-ldap on dir-a", shown)

    def test_staging_reads_no_target_and_installs_nothing(self):
        for name in ("dir-a-ldap", "dir-b-ldap", "web"):
            self.install(name, 60)
        code, shown = self.run_play("--check", acme="staging")
        self.assertEqual(code, 0, shown[-3000:])
        self.assertIn("Staging: get requests what its own store lacks or has due", shown)
        self.assertNotIn("on dir-a:", shown)
        self.assertIn("would be requested from the staging environment", shown)
        self.assertNotIn("Refuse staging certificates unless allowed", shown)


if __name__ == "__main__":
    unittest.main()
