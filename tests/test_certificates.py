# check-fast: slow (718 s)
"""Certificates through the cert_get_put collection (grumpyLab-core#180).

The wiring only: the collection's own tests cover what it does. Nothing here
reaches a certificate authority or a DNS provider."""

import base64
import grp
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
ANSIBLE = ROOT / "orchestration/ansible"
PLAYBOOKS = ANSIBLE / "playbooks"
MAKEFILE = (ROOT / "Makefile").read_text()


def recipe(target):
    match = re.search(rf"^{re.escape(target)}:([^\n]*)\n((?:\t[^\n]*\n)+)", MAKEFILE, re.M)
    if not match:
        raise AssertionError(f"no target {target}")
    return match.group(1), match.group(2)


class WiringTests(unittest.TestCase):
    def test_the_collection_follows_main_unless_the_configuration_pins_it(self):
        listed = yaml.safe_load((ANSIBLE / "requirements.yml").read_text())["collections"]
        self.assertEqual(listed, [{"name": "https://github.com/grumpyLab/grumpyLab-ansible-cert_get_put.git",
                                   "type": "git", "version": "main"}])
        self.assertIn("$(wildcard $(CONFIG_DIR)/metadata/config/private/certificates-collection.yaml)", MAKEFILE)

    def test_it_is_installed_into_a_folder_outside_git_that_ansible_reads_first(self):
        _, body = recipe("certificates-collection")
        self.assertIn("ansible-galaxy collection install --force", body)
        self.assertIn("-p orchestration/ansible/collections", body)
        self.assertRegex((ANSIBLE / "ansible.cfg").read_text(), r"(?m)^collections_path = collections:")
        self.assertIn("\norchestration/ansible/collections/\n", (ROOT / ".gitignore").read_text())

    def test_every_job_installs_it_first_and_so_do_the_checks(self):
        for target, playbook in (("certificates-get", "certificates-get.yml"),
                                 ("certificates-put", "certificates-put.yml"),
                                 ("certificates-put-files", "certificates-put-files.yml"),
                                 ("certificates-check", "certificates-check.yml")):
            with self.subTest(target=target):
                needs, body = recipe(target)
                self.assertIn("certificates-collection", needs)
                self.assertIn(f"$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/{playbook}", body)
                self.assertIn("$(CERTIFICATES_ONLY_ARGS)", body)
        self.assertIn("$(ANSIBLE_CHECK_ARGS)", recipe("certificates-get")[1])
        self.assertIn("$(ANSIBLE_CHECK_ARGS)", recipe("certificates-put")[1])
        self.assertNotIn("ANSIBLE_CHECK", recipe("certificates-check")[1])
        # The tests syntax-check every playbook too: without this, `make test` on a
        # fresh checkout fails, and in `make check` it races the install.
        self.assertIn("test test-changed ansible-syntax ansible-lint: certificates-collection", MAKEFILE)

    def test_the_files_alone_are_for_one_named_certificate(self):
        """Without its service, put's own check would fail and take the files away again (core#428)."""
        plays, whole = (yaml.safe_load((PLAYBOOKS / name).read_text()) for name in ("certificates-put-files.yml", "certificates-put.yml"))
        self.assertEqual(plays[:-1], whole[:len(plays) - 1])  # the same hosts and settings
        self.assertEqual(plays[-1]["ansible.builtin.import_playbook"], "grumpylab.cert_get_put.put")
        self.assertEqual(plays[-1]["vars"], {"cert_get_put_hosts": "cert_get_put_targets", "cert_get_put_files_only": True})
        # The collection knows the setting: a wrong name would touch the service after all.
        defaults = yaml.safe_load((ANSIBLE / "collections/ansible_collections/grumpylab/cert_get_put/roles/put/defaults/main.yml").read_text())
        self.assertIs(defaults["cert_get_put_files_only"], False)
        body = recipe("certificates-put-files")[1]
        self.assertIn("$(ANSIBLE_CHECK_ARGS)", body)
        check = next(line for line in body.splitlines() if "[[" in line).strip().removeprefix("@")
        for name, wanted in (("", 1), ("a b", 1), ("-e", 1), ("app01-page", 0)):
            done = subprocess.run(["bash", "-c", check.replace("$(CERTIFICATES_ONLY)", name).replace("$$", "$")], capture_output=True, text=True)
            self.assertEqual(done.returncode, wanted, name)

    def test_the_wrappers_import_the_collections_playbooks(self):
        expected = {"certificates-get.yml": "grumpylab.cert_get_put.get",
                    "certificates-put.yml": "grumpylab.cert_get_put.put_and_check",
                    "certificates-check.yml": "grumpylab.cert_get_put.check"}
        for name, imported in expected.items():
            with self.subTest(playbook=name):
                plays = yaml.safe_load((PLAYBOOKS / name).read_text())
                [play] = [play for play in plays if play.get("ansible.builtin.import_playbook", "").startswith("grumpylab.")]
                self.assertEqual(play["ansible.builtin.import_playbook"], imported)
                if name != "certificates-put.yml":  # there, what follows only notes that a renewal is in use
                    self.assertIs(play, plays[-1])
                if name != "certificates-get.yml":
                    self.assertEqual(play["vars"], {"cert_get_put_hosts": "cert_get_put_targets"})

    def test_the_renewal_runbook_names_the_get_hosts_units(self):
        runbook = (ROOT / "docs/runbooks/certificate-renewal-failure.md").read_text()
        self.assertIn("cert-get-put.service", runbook)
        self.assertNotIn("cert-get-put-get.service", runbook)
        self.assertNotIn("cert-get-put-put.service", runbook)


class SettingsPlayTests(unittest.TestCase):
    """tasks/certificates-settings.yml and tasks/certificates-targets.yml in a local play."""

    LIST = [
        {"name": "dir-a-ldap", "names": ["dir-a.lab.example.net"],
         "targets": [{"hosts": ["dir-a"], "files": [{"content": "fullchain", "path": "/x"}]}]},
        {"name": "web", "names": ["web.lab.example.net"],
         "targets": [{"hosts": ["webs"], "files": [{"content": "fullchain", "path": "/y"}]}]},
        {"name": "kept", "names": ["kept.lab.example.net"]},
    ]

    def setUp(self):
        if not shutil.which("ansible-playbook"):
            self.skipTest("needs ansible-playbook")
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        self.config = self.folder / "config"
        (self.config / "metadata/config/private/podman").mkdir(parents=True)
        (self.config / "metadata/config/private/podman/services.yaml").write_text("podman_pod_folders: {}\n")
        # Not an example: the lookup refuses one for a run that may reach a host.
        (self.config / "grumpylab-config.yaml").write_text("example: false\n")
        (self.folder / "ansible.cfg").write_text(
            f"[defaults]\nfilter_plugins = {PLAYBOOKS / 'filter_plugins'}\nlibrary = {ANSIBLE / 'plugins/modules'}\nlookup_plugins = {ANSIBLE / 'plugins/lookup'}\nvars_plugins = {ANSIBLE / 'plugins/vars'}\n"
            "precedence = all_inventory, all_plugins_inventory, all_plugins_play, groups_inventory, groups_plugins_inventory, groups_plugins_play\n")
        (self.folder / "inventory.yml").write_text(yaml.safe_dump({"all": {"children": {
            "cert_get": {"hosts": {"getter": {}}},
            "webs": {"hosts": {"web-1": {}, "web-2": {}}},
            "others": {"hosts": {"dir-a": {}, "unrelated": {}}}}}}))
        # The get host's folder in the pod layout, and what the layout's program answers there.
        self.job = self.folder / "job"
        (self.job / "secrets").mkdir(parents=True)
        self.answers(0)

    def answers(self, code, text=""):
        program = self.folder / "pod-layout-move"
        program.write_text(f"#!/bin/sh\n[ \"$*\" = 'needed cert-get-put' ] || exit 9\necho '{text}'\nexit {code}\n")
        program.chmod(0o755)

    def write_settings(self, settings):
        (self.config / "metadata/config/private/certificates.yaml").write_text(yaml.safe_dump(settings))

    def run_play(self, *options, sandbox=False, targets=False, host="getter", **extra):
        extra = {"cert_get_put_get_become": False, "certificates_job_folder": str(self.job), "certificates_move_program": str(self.folder / "pod-layout-move"), **extra}
        options = (*options, "-e", json.dumps(extra))
        tasks =[{"ansible.builtin.include_tasks": str(PLAYBOOKS / "tasks/certificates-settings.yml")}]
        if targets:
            tasks.append({"ansible.builtin.include_tasks": str(PLAYBOOKS / "tasks/certificates-targets.yml")})
        tasks.append({"ansible.builtin.debug": {"msg": "RESULT {{ {'list': cert_get_put_certificates | map(attribute='name'),"
                                                       " 'hosts': cert_get_put_certificates | map(attribute='targets', default=[])"
                                                       " | flatten | map(attribute='hosts') | flatten | unique | sort,"
                                                       " 'schedule': cert_get_put_timer_schedule | default(''),"
                                                       " 'paths': [cert_get_put_state_dir | default(''), cert_get_put_timer_dir | default(''),"
                                                       " cert_get_put_dns_credentials_file | default('')],"
                                                       " 'targets': groups['cert_get_put_targets'] | default([]) | sort}"
                                                       " | to_json }}"}})
        play = [{"hosts": host, "connection": "local", "gather_facts": False,
                 "vars": {"sandbox_guest": sandbox}, "tasks": tasks}]
        (self.folder / "play.yml").write_text(json.dumps(play))
        run = subprocess.run(["ansible-playbook", "-i", "inventory.yml", *options, "play.yml"], cwd=self.folder,
                             capture_output=True, text=True,
                             env={**os.environ, "ANSIBLE_CONFIG": str(self.folder / "ansible.cfg"),
                                  "GRUMPYLAB_CONFIG_DIR": str(self.config), "ANSIBLE_VARS_ENABLED": "grumpylab_settings", "ANSIBLE_NOCOLOR": "1",
                                  "ANSIBLE_STDOUT_CALLBACK": "default", "ANSIBLE_CALLBACK_RESULT_FORMAT": "json"})
        shown = run.stdout + run.stderr
        found = re.search(r"RESULT (\{.*?\})\"", shown)
        return run.returncode, shown, json.loads(found.group(1).replace('\\"', '"')) if found else None

    def test_the_list_is_loaded_as_it_is(self):
        self.write_settings({"cert_get_put_certificates": self.LIST})
        code, shown, result = self.run_play()
        self.assertEqual(code, 0, shown)
        self.assertEqual(result["list"], ["dir-a-ldap", "web", "kept"])
        self.assertEqual(result["schedule"], "")

    def test_a_missing_list_is_refused(self):
        self.write_settings({"cert_get_put_environment": "staging"})
        code, shown, _ = self.run_play()
        self.assertNotEqual(code, 0)
        self.assertIn("must set cert_get_put_certificates", shown)

    def test_a_sandbox_guest_requests_nothing_and_its_timer_never_fires(self):
        self.write_settings({"cert_get_put_certificates": self.LIST})
        code, shown, result = self.run_play(sandbox=True)
        self.assertEqual(code, 0, shown)
        self.assertEqual(result["list"], [])
        self.assertEqual(result["schedule"], "2099-01-01 00:00:00")

    def test_the_list_keeps_its_targets_off_a_sandbox_guest(self):
        self.write_settings({"cert_get_put_certificates": self.LIST})
        code, shown, result = self.run_play()
        self.assertEqual(code, 0, shown)
        self.assertEqual(result["hosts"], ["dir-a", "webs"])

    def test_check_mode_on_a_sandbox_guest_keeps_the_list_with_the_guest_as_target(self):
        # A sandbox run's inventory holds only the guest; the collection checks every target.
        self.write_settings({"cert_get_put_certificates": self.LIST})
        code, shown, result = self.run_play("--check", sandbox=True)
        self.assertEqual(code, 0, shown)
        self.assertEqual(result["list"], ["dir-a-ldap", "web", "kept"])
        self.assertEqual(result["hosts"], ["getter"])
        self.assertEqual(result["schedule"], "2099-01-01 00:00:00")

    def test_targets_are_hosts_and_the_members_of_groups(self):
        self.write_settings({"cert_get_put_certificates": self.LIST})
        code, shown, result = self.run_play(targets=True)
        self.assertEqual(code, 0, shown)
        self.assertEqual(result["targets"], ["dir-a", "web-1", "web-2"])

    def test_a_target_the_inventory_lacks_is_refused(self):
        self.write_settings({"cert_get_put_certificates": self.LIST + [
            {"name": "typo", "names": ["t.lab.example.net"], "targets": [{"hosts": ["dir-z"], "files": []}]}]})
        code, shown, _ = self.run_play(targets=True)
        self.assertNotEqual(code, 0)
        self.assertIn("dir-z, which the inventory does not have", shown)

    def test_the_pod_layout_says_where_the_jobs_files_lie(self):
        ours = [f"{self.job}/secrets/store", f"{self.job}/config/timer", f"{self.job}/secrets/credentials"]
        # Not a setting, and the same on a target, where put asks for the store's path.
        for more, host, paths in (({"cert_get_put_dns_plugin": "dns-cloudflare", "cert_get_put_state_dir": "/elsewhere", "cert_get_put_timer_dir": "/elsewhere"}, "getter", ours),
                                  ({"cert_get_put_dns_plugin": "dns-cloudflare"}, "web-1", ours),
                                  ({"cert_get_put_dns_plugin": "dns-route53", "cert_get_put_dns_credentials_file": "/its/own"}, "getter", [*ours[:2], "/its/own"])):
            with self.subTest(more=more, host=host):
                self.write_settings({"cert_get_put_certificates": self.LIST, **more})
                code, shown, result = self.run_play(host=host)
                self.assertEqual(code, 0, shown)
                self.assertEqual(result["paths"], paths)

    def test_a_store_in_the_old_place_stops_every_run_on_the_get_host(self):
        self.write_settings({"cert_get_put_certificates": self.LIST})
        self.answers(3, "the files of cert-get-put are still in the old place; move them first: make pod-move-in SERVICE=cert-get-put")
        for options in ((), ("--check",)):
            code, shown, result = self.run_play(*options)
            self.assertNotEqual(code, 0)
            self.assertIn("make pod-move-in SERVICE=cert-get-put. Nothing was requested or changed.", " ".join(shown.split()))
            self.assertIsNone(result)
        self.assertEqual(self.run_play(host="web-1")[0], 0)  # any_errors_fatal in the playbooks stops the targets
        code, shown, result = self.run_play(certificates_store_stop=False)  # certificates-check
        self.assertEqual(code, 0, shown)
        self.assertIn("make pod-move-in SERVICE=cert-get-put", shown)
        self.answers(1, "something else is wrong")
        self.assertNotEqual(self.run_play(certificates_store_stop=False)[0], 0)

    def test_a_get_host_without_the_jobs_folder_needs_its_converge_first(self):
        self.write_settings({"cert_get_put_certificates": self.LIST})
        shutil.rmtree(self.job)
        code, shown, _ = self.run_play()
        self.assertNotEqual(code, 0)
        self.assertIn("make podman-converge comes first", " ".join(shown.split()))

    def test_the_toolboxs_bootstrap_is_never_stopped(self):
        """With its own extra variables, on the get host as well: it is the failsafe, and its store is another one."""
        self.write_settings({"cert_get_put_certificates": self.LIST})
        self.answers(3, "the files are still in the old place")
        given = yaml.safe_load((PLAYBOOKS / "vars/certificates-bootstrap.yml").read_text())
        for missing in (False, True):
            if missing:
                shutil.rmtree(self.job)
            code, shown, result = self.run_play(**{**given, "certificates_acme": "production", "certificates_store": "/the/toolboxs/store"})
            self.assertEqual(code, 0, shown)
            self.assertEqual(result["paths"], ["/the/toolboxs/store", "", ""])

    def test_the_old_store_needs_a_renewal_from_the_new_place(self):
        """Without a proof of its own, one good run that renews nothing would be enough to delete the old store."""
        job = yaml.safe_load((PLAYBOOKS / "vars/pod-moves.yml").read_text())["pod_moves"]["cert-get-put"]
        self.assertEqual(job["proof"]["new_file_in"], "secrets/store/*/archive")
        self.assertIn("renewed in the new place", job["proof"]["is"])

    def test_a_refused_start_names_the_converge_that_comes_next(self):
        targets = (ROOT / "Makefile").read_text()
        for name, move in yaml.safe_load((PLAYBOOKS / "vars/pod-moves.yml").read_text())["pod_moves"].items():
            self.assertIn(f"\n{move['converge'].removeprefix('make ')}:", targets, name)

    def test_which_playbooks_stop(self):
        loads = lambda play: any("certificates-settings.yml" in str(task) for task in play.get("tasks", []))  # noqa: E731
        for name in ("certificates-get.yml", "certificates-put.yml", "certificates-put-files.yml"):
            [play] = [play for play in yaml.safe_load((PLAYBOOKS / name).read_text()) if loads(play) and "cert_get" in play["hosts"].split(":")]
            self.assertIs(play["any_errors_fatal"], True, name)
            self.assertNotIn("certificates_store_stop", play.get("vars", {}), name)
        [check] = [play for play in yaml.safe_load((PLAYBOOKS / "certificates-check.yml").read_text()) if loads(play) and play["hosts"] != "localhost"]
        self.assertIs(check["vars"]["certificates_store_stop"], False)


@unittest.skipUnless((ANSIBLE / "collections/ansible_collections/grumpylab/cert_get_put").is_dir() and shutil.which("openssl"),
                     "needs make certificates-collection and openssl (run in the toolbox)")
class NoteTests(unittest.TestCase):
    """certificates-put.yml itself, with the real collection, against folders on this machine: when it notes the first renewal,
    which lets make pod-remove-old delete the old store. The certificates are invented."""

    NEW_KEY = ("-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes")
    PROGRAM = """#!/bin/sh
echo "$*" >> {folder}/calls
case "$*" in
  "needed cert-get-put") exit 0 ;;
  "proven cert-get-put --check") [ -e {folder}/renewed ] && exit 0; echo "pod-layout-move: $(cat {folder}/why)" >&2; exit 1 ;;
  "proven cert-get-put") exit 0 ;;
esac
exit 9
"""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        self.store = self.folder / "job/secrets/store/production"
        (self.folder / "config/metadata/config/private/podman").mkdir(parents=True)
        (self.folder / "config/metadata/config/private/podman/services.yaml").write_text("podman_pod_folders: {}\n")
        (self.folder / "config/grumpylab-config.yaml").write_text("example: false\n")
        (self.folder / "why").write_text("not yet: a renewal\n")
        for name, text in (("pod-layout-move", self.PROGRAM.replace("{folder}", str(self.folder))),
                           # Nobody becomes root here: what sudo would run, runs as it is.
                           ("sudo", '#!/bin/sh\nwhile [ "$1" != /bin/sh ]; do shift; done\nexec "$@"\n')):
            (self.folder / name).write_text(text)
            (self.folder / name).chmod(0o755)
        targets = {name: {"cert_get_put_backup_dir": str(self.folder / name / "before")} for name in ("one", "two")}
        (self.folder / "inventory.yml").write_text(yaml.safe_dump({"all": {
            "vars": {"ansible_connection": "local", "ansible_become_exe": str(self.folder / "sudo")},
            "children": {"cert_get": {"hosts": {"getter": {}}}, "others": {"hosts": targets}}}}))
        entries, owner, group = [], pwd.getpwuid(os.getuid()).pw_name, grp.getgrgid(os.getgid()).gr_name
        for name in targets:
            (self.folder / name).mkdir()
            entries.append({"name": name, "names": [f"{name}.lab.example.net"], "targets": [{"hosts": [name], "files": [
                {"content": "fullchain", "path": str(self.folder / name / "cert.pem"), "owner": owner, "group": group},
                {"content": "key", "path": str(self.folder / name / "key.pem"), "owner": owner, "group": group}]}]})
        (self.folder / "config/metadata/config/private/certificates.yaml").write_text(yaml.safe_dump(
            {"cert_get_put_environment": "production", "cert_get_put_certificates": entries}))
        self.openssl("req", "-x509", *self.NEW_KEY, "-days", "300", "-subj", "/CN=An invented CA",
                     "-keyout", "ca.key", "-out", "ca.pem")
        for name in targets:
            self.certificate(name)

    def openssl(self, *arguments):
        subprocess.run(["openssl", *arguments], cwd=self.folder, check=True, capture_output=True)

    def certificate(self, name, covers=None):
        live = self.store / "live" / name
        live.mkdir(parents=True, exist_ok=True)
        for folder in (self.store.parent, self.store):
            folder.chmod(0o700)
        (self.folder / "names").write_text(f"subjectAltName=DNS:{covers or name}.lab.example.net\nextendedKeyUsage=serverAuth\n")
        self.openssl("req", *self.NEW_KEY, "-subj", f"/CN={covers or name}.lab.example.net",
                     "-keyout", str(live / "privkey.pem"), "-out", "asked.pem")
        self.openssl("x509", "-req", "-in", "asked.pem", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial", "-days", "90",
                     "-extfile", "names", "-out", str(live / "cert.pem"))
        shutil.copy(self.folder / "ca.pem", live / "chain.pem")
        (live / "privkey.pem").chmod(0o600)

    def put(self, *options, **extra):
        """The exit code, whether it noted a renewal, and its last line."""
        (self.folder / "calls").write_text("")
        extra = {"cert_get_put_get_become": False, "certificates_job_folder": str(self.folder / "job"),
                 "certificates_move_program": str(self.folder / "pod-layout-move"), **extra}
        run = subprocess.run(["ansible-playbook", "-i", str(self.folder / "inventory.yml"), "-e", json.dumps(extra), *options,
                              str(PLAYBOOKS / "certificates-put.yml")], cwd=ANSIBLE, capture_output=True, text=True, check=False,
                             env={**os.environ, "ANSIBLE_CONFIG": str(ANSIBLE / "ansible.cfg"), "GRUMPYLAB_CONFIG_DIR": str(self.folder / "config"), "ANSIBLE_VARS_ENABLED": "grumpylab_settings",
                                  "ANSIBLE_NOCOLOR": "1", "ANSIBLE_STDOUT_CALLBACK": "default"})
        shown = " ".join((run.stdout + run.stderr).split())
        said = re.search(r"The certificate job'+s old store: (.*?)\.\W", shown)
        return run.returncode, "proven cert-get-put" in (self.folder / "calls").read_text().splitlines(), said.group(1) if said else shown[-3000:]

    def test_only_a_run_that_left_every_certificate_in_use_notes_it(self):
        code, noted, said = self.put()
        self.assertEqual((code, noted), (0, False), said)
        self.assertIn("not noted, because not yet: a renewal", said)

        (self.folder / "renewed").touch()
        self.certificate("one", covers="another")  # its target refuses it, and the other one is installed
        self.certificate("two")
        code, noted, said = self.put()
        self.assertNotEqual(code, 0)
        self.assertFalse(noted, said)
        self.assertIn("not noted, because not every certificate is in use on one", said)

        self.certificate("one")
        for options, extra, why in ((("--check",), {}, "a preview notes nothing"), ((), {"cert_get_put_only": ["one"]}, "only a run for all certificates counts")):
            code, noted, said = self.put(*options, **extra)
            self.assertFalse(noted, said)
            self.assertIn(why, said)

        code, noted, said = self.put()
        self.assertEqual((code, noted), (0, True), said)
        self.assertIn("noted, a certificate that was renewed in the new place is in use", said)
        self.assertNotIn("not noted", said)

        (self.folder / "renewed").unlink()
        for why, wanted in (("that is noted already, on 2027-03-02", "that is noted already, on 2027-03-02, so make pod-remove-old SERVICE=cert-get-put may delete the old one"),
                            ("its old files are deleted, or partly so", "nothing to note, its old files are deleted, or partly so")):
            (self.folder / "why").write_text(why)
            self.assertEqual(self.put(), (0, False, wanted))

    def test_a_target_that_cannot_be_reached_or_ends_with_an_error_notes_nothing(self):
        (self.folder / "renewed").touch()
        inventory = yaml.safe_load((self.folder / "inventory.yml").read_text())
        for change in ({"ansible_connection": "ssh", "ansible_host": "127.0.0.1", "ansible_port": 1}, {"cert_get_put_backup_dir": "/dev/null/no"}):
            with self.subTest(change=change):
                changed = json.loads(json.dumps(inventory))
                changed["all"]["children"]["others"]["hosts"]["two"].update(change)
                (self.folder / "inventory.yml").write_text(yaml.safe_dump(changed))
                (self.folder / "one/cert.pem").unlink(missing_ok=True)
                self.certificate("two")
                code, noted, said = self.put()
                self.assertNotEqual(code, 0)
                self.assertFalse(noted, said)
                self.assertTrue((self.folder / "one/cert.pem").exists(), said)  # the first target was served

    def test_a_list_without_targets_notes_nothing(self):
        (self.folder / "renewed").touch()
        settings = self.folder / "config/metadata/config/private/certificates.yaml"
        settings.write_text(yaml.safe_dump({"cert_get_put_environment": "production", "cert_get_put_certificates": []}))
        code, noted, said = self.put()
        self.assertEqual((code, noted), (0, False), said)
        self.assertIn("not noted, because no certificate has a target", said)

    def test_what_is_renewed_while_it_runs_is_not_noted(self):
        # The question comes before the installation, the note after it.
        plays = yaml.safe_load((PLAYBOOKS / "certificates-put.yml").read_text())
        names = [play["name"] for play in plays]
        self.assertLess(names.index("Look for a certificate that was renewed in the new place"), names.index("Install and check the certificates"))
        self.assertLess(names.index("Install and check the certificates"), names.index("Remember the targets that have everything"))
        self.assertEqual(names[-1], "Note the first renewal from the new place")


class NodeTests(NoteTests):
    """A Proxmox node in the list, with the connection that the inventory gives it, not a sandbox guest's (core#559)."""

    # Lets in only the agents' read-write account through the jump host, as a real node does, and runs the command here.
    SSH = r"""#!/bin/bash
echo "$*" >> FOLDER/ssh-calls
[[ "$*" == *'User="agent-rw"'* && "$*" == *scripts/agent-jump* && "$*" == *StrictHostKeyChecking=yes* && ! -e FOLDER/down ]] \
  || { echo "deploy@node: Permission denied (publickey)." >&2; exit 255; }
exec sh -c "${@: -1}"
"""
    BEGINS = "Load the certificate settings on the get host"

    def setUp(self):
        super().setUp()
        for name in ("shared/defaults/agent-access.yaml", "private/agent-access.yaml", "private/ssh/known_hosts"):
            there, source = self.folder / "config/metadata/config" / name, ROOT / "tests/config/metadata/config" / name
            there.parent.mkdir(parents=True, exist_ok=True)
            there.write_text(source.read_text() if source.exists() else "")
        (self.folder / "ssh").write_text(self.SSH.replace("FOLDER", str(self.folder)))
        (self.folder / "ssh").chmod(0o755)
        inventory = yaml.safe_load((self.folder / "inventory.yml").read_text())
        children = inventory["all"]["children"]
        node = {**children["others"]["hosts"].pop("two"), "ansible_connection": "ssh", "ansible_host": "192.0.2.250", "ansible_ssh_executable": str(self.folder / "ssh")}
        children["proxmox"] = {"hosts": {"two": node}}
        inventory["all"]["vars"]["ansible_user"] = "deploy"  # Ansible's login, which a node doesn't have
        (self.folder / "inventory.yml").write_text(yaml.safe_dump(inventory))
        self.enterContext(mock.patch.dict(os.environ, {"AGENT_RW_SSH_PRIVATE_KEY_FILE": str(self.folder / "agent-rw.key")}))

    def calls(self):
        path = self.folder / "ssh-calls"
        return path.read_text().splitlines() if path.exists() else []

    def test_put_reaches_the_node_and_the_others_as_before(self):
        code, _, said = self.put()
        self.assertEqual(code, 0, said)
        for name in ("one", "two"):
            self.assertTrue((self.folder / name / "cert.pem").exists(), name)
        self.assertTrue(self.calls())
        self.assertFalse([call for call in self.calls() if "agent-jump" not in call])

    def test_without_the_keys_path_nothing_connects(self):
        with mock.patch.dict(os.environ):
            del os.environ["AGENT_RW_SSH_PRIVATE_KEY_FILE"]
            code, _, said = self.put()
        self.assertNotEqual(code, 0)
        self.assertEqual(self.calls(), [])
        self.assertFalse((self.folder / "one/cert.pem").exists(), said)

    def before_a_request(self, *options, **extra):
        """certificates-get.yml up to the request: the exit code, what it says, and the certificates that it would go on with, or None."""
        plays = yaml.safe_load((PLAYBOOKS / "certificates-get.yml").read_text())
        first = plays[:[play["name"] for play in plays].index(self.BEGINS) + 1]
        first[-1]["tasks"] = [task for task in first[-1]["tasks"] if "dns-token" not in str(task)]
        for step in [play for play in first if "ansible.builtin.import_playbook" in play] + [task for play in first for task in play.get("tasks", [])]:
            for word in ("ansible.builtin.import_playbook", "ansible.builtin.import_tasks", "ansible.builtin.include_tasks"):
                if word in step:
                    step[word] = str(PLAYBOOKS / step[word])
        first[-1]["tasks"].append({"ansible.builtin.debug": {"msg": "THE REQUEST FOR {{ cert_get_put_certificates | map(attribute='name') | join('+') }}."}})
        (self.folder / "get.yml").write_text(yaml.safe_dump(first, sort_keys=False))
        extra = {"cert_get_put_get_become": False, "certificates_job_folder": str(self.folder / "job"),
                 "certificates_move_program": str(self.folder / "pod-layout-move"), **extra}
        run = subprocess.run(["ansible-playbook", "-i", str(self.folder / "inventory.yml"), "-e", json.dumps(extra), *options, str(self.folder / "get.yml")],
                             cwd=ANSIBLE, capture_output=True, text=True, check=False,
                             env={**os.environ, "ANSIBLE_CONFIG": str(ANSIBLE / "ansible.cfg"), "GRUMPYLAB_CONFIG_DIR": str(self.folder / "config"), "ANSIBLE_VARS_ENABLED": "grumpylab_settings",
                                  "ANSIBLE_NOCOLOR": "1", "ANSIBLE_STDOUT_CALLBACK": "default"})
        said = " ".join((run.stdout + run.stderr).split()).replace("''", "'")  # YAML doubles an apostrophe
        found = re.search(r"THE REQUEST FOR ([a-z+]*)\.", said)
        return run.returncode, said, found and found[1]

    def as_root(self):
        """The stand-in for sudo runs the command, in which `id` answers as for root, unless the grant is over."""
        (self.folder / "root").mkdir()
        (self.folder / "root/id").write_text("#!/bin/sh\necho 0\n")
        (self.folder / "root/id").chmod(0o755)
        (self.folder / "sudo").write_text(f'#!/bin/sh\n[ ! -e {self.folder}/no-sudo ] || {{ echo "sudo: a password is required" >&2; exit 1; }}\n'
                                          f'while [ "$1" != /bin/sh ]; do shift; done\nPATH={self.folder}/root:$PATH exec "$@"\n')

    def test_a_target_that_is_asked_for_by_name_is_tried_before_the_request(self):
        self.as_root()
        for options in ((), ("--check",)):
            code, said, requested = self.before_a_request(*options, cert_get_put_only=["two"])
            self.assertEqual((code, requested), (0, "one+two"), said)
            self.assertNotIn("WARNING: No login", said)
            for problem in ("down", "no-sudo"):
                with self.subTest(problem=problem, options=options):
                    (self.folder / problem).touch()
                    code, said, requested = self.before_a_request(*options, cert_get_put_only=["two"])
                    (self.folder / problem).unlink()
                    self.assertNotEqual(code, 0)
                    self.assertIsNone(requested, said)
                    self.assertIn("No login with root rights on two, so a certificate couldn't be installed there. A Proxmox node needs a sudo grant", said)
                    self.assertIn("Nothing was requested.", said)

    def test_a_host_that_is_away_holds_up_no_renewal_but_gets_no_first_certificate(self):
        self.as_root()
        (self.folder / "no-sudo").touch()  # the grant on the node is over
        code, said, requested = self.before_a_request()
        self.assertEqual(requested, "one+two", said)
        self.assertRegex(said, "WARNING: No login with root rights on (one, )?two")  # the local host too, unless the test runs as root
        (self.folder / "no-sudo").unlink()
        (self.folder / "down").touch()
        for options in ((), ("--check",)):
            code, said, requested = self.before_a_request(*options)  # both are in the store
            self.assertEqual(requested, "one+two", said)
            self.assertIn("WARNING: No login with root rights on two", said)
            self.assertNotIn("Not requested", said)
        shutil.rmtree(self.store / "live/two")
        for options in ((), ("--check",)):
            code, said, requested = self.before_a_request(*options)
            self.assertEqual(requested, "one", said)
            self.assertIn("Not requested, because it would be the first certificate for a target that can't be reached: two.", said)
        code, said, requested = self.before_a_request(cert_get_put_only=["one"])  # the other one, by name
        self.assertEqual((code, requested), (0, "one+two"), said)
        self.assertNotIn("on two", said)

    def test_the_bootstrap_tries_them_too_and_make_passes_the_key(self):
        text = (PLAYBOOKS / "certificates-bootstrap.yml").read_text()
        names = [play["name"] for play in yaml.safe_load(text)]
        self.assertLess(names.index("Try the targets before a request"), names.index("Choose what to request"))
        exported = re.search(r"^(certificates-get [^\n]*bootstrap): \\\n\tprivate export AGENT_RW_SSH_PRIVATE_KEY_FILE = \$\(agent_rw_key_path\)$", MAKEFILE, re.M)[1]
        self.assertEqual(set(exported.split()), {f"certificates-{name}" for name in ("get", "put", "put-files", "check", "bootstrap")})

    # The parent's own tests ran already.
    test_only_a_run_that_left_every_certificate_in_use_notes_it = None
    test_a_target_that_cannot_be_reached_or_ends_with_an_error_notes_nothing = None
    test_a_list_without_targets_notes_nothing = None
    test_what_is_renewed_while_it_runs_is_not_noted = None


class DnsTokenTests(unittest.TestCase):
    """tasks/certificates-dns-token.yml in a local play: the get host's token from
    the secrets store to its credentials file."""

    TOKEN = "Zx9-fake_token_for_tests_only_0123456789"

    def setUp(self):
        if not shutil.which("ansible-playbook"):
            self.skipTest("needs ansible-playbook")
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        self.file = self.folder / "secrets/credentials"
        self.file.parent.mkdir(mode=0o750)  # the pod layout's

    TASKS = PLAYBOOKS / "tasks/certificates-dns-token.yml"

    def run_play(self, *options, token=None, sandbox=False, plugin="dns-cloudflare", tasks=TASKS):
        variables = {"sandbox_guest": sandbox, "cert_get_put_get_become": False,
                     "cert_get_put_dns_plugin": plugin, "cert_get_put_dns_credentials_file": str(self.file)}
        play = [{"hosts": "localhost", "connection": "local", "gather_facts": False, "vars": variables,
                 "tasks": [{"ansible.builtin.include_tasks": str(tasks)}]}]
        (self.folder / "play.yml").write_text(json.dumps(play))
        environment ={key: value for key, value in os.environ.items() if key != "CERT_GET_PUT_DNS_TOKEN"}
        if token is not None:
            environment["CERT_GET_PUT_DNS_TOKEN"] = token
        run = subprocess.run(["ansible-playbook", "-i", "localhost,", "-v", *options, "play.yml"], cwd=self.folder,
                             capture_output=True, text=True,
                             env={**environment, "ANSIBLE_NOCOLOR": "1", "ANSIBLE_STDOUT_CALLBACK": "default",
                                  "ANSIBLE_CONFIG": str(ANSIBLE / "ansible.cfg")})  # this checkout's, also when run without make
        return run.returncode, run.stdout + run.stderr

    def test_a_diff_never_shows_the_token(self):
        # First that this test would see it: the same tasks, written with Ansible's own module and without no_log and diff: false.
        text, content = self.TASKS.read_text(), "content: \"{{ (certificates_dns_token_field ~ ' = ' ~ certificates_dns_token ~ '\\n') | b64encode }}\"\n"
        for part in ("      secret_file:\n        path: ", content, "      no_log: true\n", "      diff: false\n"):
            self.assertEqual(text.count(part), 1, part)
        open_tasks = self.folder / "open.yml"
        open_tasks.write_text(text.replace("      secret_file:\n        path: ", "      ansible.builtin.copy:\n        dest: ")
                              .replace(content, content.replace(" | b64encode", "")).replace("      no_log: true\n", "").replace("      diff: false\n", ""))
        self.assertIn(self.TOKEN, self.run_play("--diff", token=self.TOKEN, tasks=open_tasks)[1])
        self.file.unlink()
        for options in (("--diff", "--check"), ("--diff", "-vvvv"), ("--diff",)):  # a preview, the first write, and nothing to do
            code, shown = self.run_play(*options, token=self.TOKEN)
            self.assertEqual(code, 0, shown)
            self.assertNotIn(self.TOKEN, shown)
            self.assertNotIn(base64.b64encode(f"dns_cloudflare_api_token = {self.TOKEN}\n".encode()).decode(), shown)
        self.assertIn(self.TOKEN, self.file.read_text())

    def test_the_token_is_written_for_root_only_and_never_shown(self):
        code, shown = self.run_play(token=self.TOKEN)
        self.assertEqual(code, 0, shown)
        self.assertEqual(self.file.read_text(), f"dns_cloudflare_api_token = {self.TOKEN}\n")
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.file.parent.stat().st_mode & 0o777, 0o750)  # as the pod layout made it
        if os.geteuid() == 0:
            self.assertEqual((self.file.stat().st_uid, self.file.stat().st_gid), (0, 0))
        self.assertNotIn(self.TOKEN, shown)
        # A second run changes nothing.
        code, shown = self.run_play(token=self.TOKEN)
        self.assertEqual(code, 0, shown)
        self.assertRegex(shown, r"changed=0\b")

    def test_a_get_host_without_a_file_refuses_a_run_without_the_token(self):
        code, shown = self.run_play()
        self.assertNotEqual(code, 0)
        self.assertIn("CERT_GET_PUT_DNS_TOKEN is empty", " ".join(shown.split()))
        self.assertFalse(self.file.exists())

    def test_a_run_without_the_token_leaves_the_file_that_is_there(self):
        """Such as make podman-deploy, which converges the container hosts first."""
        self.run_play(token=self.TOKEN)
        before = self.file.read_text()
        code, shown = self.run_play()
        self.assertEqual(code, 0, shown)
        self.assertIn("is there and stays as it is", " ".join(shown.split()))
        self.assertRegex(shown, r"changed=0\b")
        self.assertEqual(self.file.read_text(), before)

    def test_a_preview_needs_no_token_and_writes_nothing(self):
        code, shown = self.run_play("--check")
        self.assertEqual(code, 0, shown)
        self.assertIn("is missing; make podman-converge and make certificates-get write it", " ".join(shown.split()))
        self.assertFalse(self.file.exists())

    def test_a_global_key_or_a_value_with_spaces_is_refused_and_not_shown(self):
        for value, secret in (("0123456789abcdef0123456789abcdef01234", "0123456789abcdef0123456789abcdef01234"),
                              ("Qv7xSecretPart someone@example.test", "Qv7xSecretPart"),
                              ("Wm3kFirstLine\nWm3kSecondLine", "Wm3k")):
            with self.subTest(value=value):
                code, shown = self.run_play(token=value)
                self.assertNotEqual(code, 0)
                self.assertIn("must be one scoped API token", shown)
                self.assertNotIn(secret, shown)
                self.assertNotIn("someone@example.test", shown)
                self.assertFalse(self.file.exists())

    def test_a_sandbox_guest_gets_a_fake_value_through_the_same_path(self):
        code, shown = self.run_play(sandbox=True)
        self.assertEqual(code, 0, shown)
        self.assertEqual(self.file.read_text(), "dns_cloudflare_api_token = sandbox-fake-token-not-a-credential\n")

    def test_a_sandbox_guest_never_gets_a_token_from_the_environment(self):
        code, shown = self.run_play(token=self.TOKEN, sandbox=True)
        self.assertEqual(code, 0, shown)
        self.assertEqual(self.file.read_text(), "dns_cloudflare_api_token = sandbox-fake-token-not-a-credential\n")
        self.assertNotIn(self.TOKEN, self.file.read_text())
        self.assertNotIn(self.TOKEN, shown)

    def test_an_unknown_plugin_needs_its_line_named(self):
        code, shown = self.run_play(token=self.TOKEN, plugin="dns-route53")
        self.assertNotEqual(code, 0)
        self.assertIn("set certificates_dns_token_field", shown)
        self.assertNotIn(self.TOKEN, shown)

    def test_the_get_hosts_converge_places_the_token_with_the_same_task(self):
        plays = yaml.safe_load((PLAYBOOKS / "converge-podman-host.yml").read_text())
        token = [play for play in plays if "DNS token" in play.get("name", "")]
        self.assertEqual(len(token), 1)
        self.assertEqual([task["ansible.builtin.import_tasks"] for task in token[0]["tasks"]],
                         ["tasks/certificates-settings.yml", "tasks/certificates-dns-token.yml"])
        for task in token[0]["tasks"]:
            self.assertEqual(task["when"], "inventory_hostname in groups.get('cert_get', [])")
        self.assertIs(plays.index(token[0]), len(plays) - 1, "after the Podman runtime")

    def test_the_gets_and_the_converges_declare_the_token_except_for_a_preview(self):
        self.assertIn("certificates-get podman-converge site-converge: private export GRUMPYLAB_SECRETS = "
                      "$(if $(ANSIBLE_CHECK),,$(certificates_token))\n", MAKEFILE)
        self.assertIn("certificates_token = $(if $(wildcard $(CONFIG_DIR)/metadata/config/private/certificates.yaml),CERT_GET_PUT_DNS_TOKEN)\n", MAKEFILE)
        self.assertNotIn("CLOUDFLARE_TOKEN", (PLAYBOOKS / "tasks/certificates-dns-token.yml").read_text()
                         .replace("not CLOUDFLARE_TOKEN", ""))
        plays = yaml.safe_load((PLAYBOOKS / "certificates-get.yml").read_text())
        [get_host] = [play for play in plays if play.get("hosts") == "cert_get"]
        self.assertEqual(get_host["tasks"][-1]["ansible.builtin.import_tasks"], "tasks/certificates-dns-token.yml")
        catalog = yaml.safe_load((ROOT / "tests/config/metadata/config/shared/secrets-manager-catalog.yaml")
                                 .read_text())["keys"]
        self.assertIn({"name": "CERT_GET_PUT_DNS_TOKEN", "project": "main"}, catalog)
        self.assertIn("\nCERT_GET_PUT_DNS_TOKEN=\n", (ROOT / ".env.example").read_text())


if __name__ == "__main__":
    unittest.main()
