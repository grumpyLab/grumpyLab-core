"""No container of the core has a file outside the pod layout (docs/specifications/technical-specification.md#the-pod-layout), but those in OLD_PLACES."""

import base64
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import publication_check  # noqa: E402
ANSIBLE = ROOT / "orchestration/ansible"


def load(path: Path, name: str):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    sys.modules[name] = module  # a dataclass or a NamedTuple looks there
    loader.exec_module(module)
    return module


FILES = load(ANSIBLE / "playbooks/filter_plugins/container_files.py", "container_files")
Mount = FILES.Mount
# How each file that starts a container is read here. Another one fails the test until it is added.
TEMPLATES = {  # what each quadlet of a role needs to be rendered; its folders are the settings of the tests' configuration
    "lab_watcher": {"lab_watcher_uid": 70500, "lab_watcher_folder": "/local/pods/lab-watcher"},
    "mail_hub": {"mail_hub_uid": 70501, "mail_hub_folder": "/local/pods/mail-hub"},
    "package_cache": {"package_cache_uid": 70502, "package_cache_settings_sum": "0", "package_cache_config_folder": "/vol/pods/package-cache/config", "package_cache_cache_folder": "/vol/scratch/package-cache/cache"},
}
STARTS = {"orchestration/ansible/roles/playbook_runner/files/run-playbook",       # core_containers asks the program itself
          "orchestration/ansible/playbooks/validate-podman-firewall.yml"}      # started_in reads it: a look from inside a container's network
TESTS_OWN = re.compile(r"orchestration/ansible/playbooks/(?:files/|tasks/)?test-[\w-]+\.(?:yml|sh)")  # rehearsals on sandbox guests start throwaway containers
TOOLBOX = ("services/containers/bootstrap/", "scripts/toolbox-up")  # a tool, on no Podman host, and what starts it
QUADLETS = re.compile(r"\.(?:container|volume|kube|pod|build|image)(?:\.j2)?$")
READS_QUADLETS = {"orchestration/ansible/playbooks/filter_plugins/container_files.py"}  # names the section, and writes none


def tracked() -> list[str]:
    done = subprocess.run(["git", "-c", f"safe.directory={ROOT}", "ls-files", "-z", "orchestration", "scripts", "services"], cwd=ROOT,
                          capture_output=True, text=True, check=True)
    return [name for name in done.stdout.split("\0") if name]


def certificate_job(folders: dict | None = None) -> str:
    """The quadlet of the certificates' collection, rendered by Ansible with the paths that the core's own task sets."""
    roles = ANSIBLE / "collections/ansible_collections/grumpylab/cert_get_put/roles"
    [paths] = [task for task in yaml.safe_load((ANSIBLE / "playbooks/tasks/certificates-settings.yml").read_text()) if task["name"] == "Take the paths of the pod layout"]
    play = [{"hosts": "localhost", "gather_facts": False, "tasks": [
        paths,
        {"ansible.builtin.set_fact": {"cert_get_put_secrets": {"credentials": "{{ cert_get_put_dns_credentials_file }}", "environment": ""}}},
        {"ansible.builtin.debug": {"msg": "QUADLET{{ lookup('ansible.builtin.template', job) | b64encode }}QUADLET"}}],
        "vars_files": [str(roles / name) for name in ("common/defaults/main.yml", "common/vars/main.yml", "get/defaults/main.yml", "get/vars/main.yml")],
        "vars": {"podman_pod_folders": folders or {}, "job": str(roles / "get/templates/cert-get-put.container.j2"), "cert_get_put_image": "image", "cert_get_put_dns_plugin": "dns-cloudflare"}}]
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder, "play.yml")
        path.write_text(yaml.safe_dump(play))
        done = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", str(path)], cwd=ANSIBLE, capture_output=True, text=True, check=False,
                              env={**os.environ, "ANSIBLE_FILTER_PLUGINS": str(ANSIBLE / "playbooks/filter_plugins")})
    found = re.search(r"QUADLET([\w+/=]+)QUADLET", done.stdout)
    if not found:
        raise AssertionError(done.stdout + done.stderr)
    return base64.b64decode(found[1]).decode()


def started_in(name: str) -> list[list[str]]:
    """Each command in a playbook that starts a container, written as a list."""
    found = []

    def walk(part):
        if isinstance(part, list) and part and all(isinstance(word, str) for word in part) and FILES.starts_container(json.dumps(part)):
            found.append(part)
        for inner in part.values() if isinstance(part, dict) else part if isinstance(part, list) else []:
            walk(inner)
    walk(yaml.safe_load((ROOT / name).read_text()))
    return found


# A health check of a container with folders, and why it never waits for their storage itself
# (docs/specifications/technical-specification.md#the-pod-layout, "Health checks"). {service: (the command, the reason)}
HEALTH_CHECKS = {
    "package-cache": ("/usr/local/bin/healthcheck", "the image's own check, which only reads what another program in the background heard last from the storage, "
                                                     "and fails when that is too old (grumpyLab-container-apt-cacher-ng#14)"),
}


def health_checks(text: str) -> list[str]:
    """The commands by which a quadlet, or a command line in one string, lets Podman ask the container, also only while it starts.
    "none" switches one off."""
    found = re.findall(r"(?m)^[ \t]*Health(?:Startup)?Cmd[ \t]*=[ \t]*(.*?)[ \t]*$", text) + re.findall(r"--health-(?:startup-)?cmd(?:=|[ \t]+)(\"[^\"]*\"|'[^']*'|\S+)", text)
    return [command for command in (command.strip("\"'") for command in found) if command != "none"]


def out_of_sight(name: str, text: str) -> list[str]:
    """What gives a container something that `core_containers` doesn't read: a drop-in of a quadlet, or a quadlet in another file."""
    found = [f"{name}: a drop-in of a quadlet; write it into the quadlet itself"] if re.search(r"\bcontainer\.d(?![\w.-])", f"{name}\n{text}") else []
    if "[Container]" in text and not name.endswith((".container", ".container.j2")) and name not in READS_QUADLETS:
        found.append(f"{name}: a quadlet in another file; make it a .container or .container.j2 of its own")
    return found


def core_containers() -> dict[str, tuple[str, list]]:
    """{service: (its quadlet, or its command in one string; its mounts)} for every container of the core."""
    found = {}
    for name in tracked():
        path = ROOT / name
        if name.endswith(".container"):
            text = path.read_text()
            service, mounts = FILES.quadlet(text)
            found[service] = text, mounts
        elif name.endswith(".container.j2"):
            role = path.parents[1]
            env = jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True)
            text = env.from_string(path.read_text()).render({**yaml.safe_load((role / "defaults/main.yml").read_text()), **TEMPLATES[role.name]})
            service, mounts = FILES.quadlet(text)
            found[service] = text, mounts
    job = certificate_job()
    found["cert-get-put"] = job, FILES.quadlet(job)[1]
    command = runner_command("/local/pods")
    found["playbook-runner"] = " ".join(command), FILES.command_mounts(command)
    return found


def runner_command(local: str) -> list[str]:
    """How the playbook runner starts its container, with the base folder that its role writes into the program."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder, "run-playbook")
        path.write_text((ROOT / "orchestration/ansible/roles/playbook_runner/files/run-playbook").read_text().replace("@LOCAL@", local))
        return load(path, "run_playbook_files").container_command("image", "play.yml", None, False)


def waits(service: str, text: str, mounts: list, allowed: dict) -> list[str]:
    """The health checks that may wait for silent storage. Where a folder lies is a setting, so any folder counts."""
    return [f"{service}: {command}" for command in health_checks(text) if mounts and allowed.get(service, ("",))[0] != command]


class CoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.containers = core_containers()
        cls.mounts = {service: mounts for service, (_, mounts) in cls.containers.items()}

    def test_every_container_of_the_core_is_known_here(self):
        self.assertEqual(set(self.mounts), {"whoami", *publication_check.CORE_CONTAINERS})  # none of them is an installation's name
        self.assertEqual({len(mounts) > 0 for service, mounts in self.mounts.items() if service != "whoami"}, {True})
        starts = {name for name in tracked() if not name.startswith(TOOLBOX) and not TESTS_OWN.fullmatch(name) and not name.endswith(".md")
                  and (ROOT / name).is_file() and not (ROOT / name).is_symlink() and FILES.starts_container((ROOT / name).read_text(errors="replace"))}
        # The guard only speaks of the command.
        self.assertEqual(starts - {"scripts/agent-guard"}, STARTS)

    def test_no_health_check_waits_for_silent_storage(self):
        """A new one of a container with a folder is refused until somebody has looked whether it asks the storage in the background."""
        found = [line for service, (text, mounts) in self.containers.items() for line in waits(service, text, mounts, HEALTH_CHECKS)]
        self.assertEqual(found, [], "it may wait for as long as the storage is silent: see 'Health checks' in the pod layout, then name it in HEALTH_CHECKS with the reason")
        self.assertEqual({service: health_checks(self.containers[service][0]) for service in HEALTH_CHECKS},
                         {service: [command] for service, (command, _) in HEALTH_CHECKS.items()}, "take what is gone out of HEALTH_CHECKS")
        self.assertTrue(all(reason for _, reason in HEALTH_CHECKS.values()))

    def test_every_quadlet_is_a_file_that_is_read_here(self):
        """Else its folders and its health check would be looked at by nobody."""
        names = [name for name in tracked() if not TESTS_OWN.fullmatch(name) and not name.endswith(".md") and (ROOT / name).is_file() and not (ROOT / name).is_symlink()]
        self.assertGreater(len(names), 100)
        self.assertEqual([line for name in names for line in out_of_sight(name, (ROOT / name).read_text(errors="replace"))], [])
        self.assertEqual({name for name in READS_QUADLETS if "[Container]" not in (ROOT / name).read_text()}, set(), "take what is gone out of READS_QUADLETS")

    def test_the_look_from_inside_a_network_mounts_nothing(self):
        [command] = started_in("orchestration/ansible/playbooks/validate-podman-firewall.yml")
        self.assertEqual(FILES.command_mounts(command), [])

    def test_each_mount_is_in_the_layout_or_has_its_ticket(self):
        wrong = [f"{service}: {why}" for service, mounts in self.mounts.items() for mount in mounts
                 if (why := FILES.problem(service, mount)) and not FILES.old_place(service, mount.source)]
        self.assertEqual(wrong, [])

    def test_another_base_folder_is_the_only_thing_that_changes(self):
        folders = {"local": "/srv/of-this-lab/pods"}
        for service, mounts in (("cert-get-put", FILES.quadlet(certificate_job(folders))[1]), ("playbook-runner", FILES.command_mounts(runner_command(folders["local"])))):
            with self.subTest(service=service):
                self.assertGreater(len(mounts), 1)
                self.assertEqual({FILES.problem(service, mount, given=folders) for mount in mounts}, {""})
                self.assertEqual({"outside this service" in FILES.problem(service, mount) for mount in mounts}, {True})

    def test_the_runners_old_places_are_what_its_container_got(self):
        """Its program on the host keeps files beside them, which stay."""
        for path in ("/etc/playbook-runner/key", "/var/lib/playbook-runner/core", "/var/lib/playbook-runner/config"):
            found = FILES.container_files([json.dumps({"Name": "playbook-runner", "Mounts": [{"Type": "bind", "Source": path, "Destination": "/x", "RW": False}]})])
            self.assertEqual((found["wrong"], found["old"]), ([], [f"playbook-runner: {path} is to be moved: make pod-move-in SERVICE=playbook-runner"]))
            self.assertIn(path, FILES.old_folders())
        self.assertNotIn("/etc/playbook-runner", FILES.old_folders())
        self.assertNotIn("/var/lib/playbook-runner", FILES.old_folders())

    def test_the_list_of_old_places_only_gets_shorter(self):
        used = {(service, folder) for service, mounts in self.mounts.items() for mount in mounts if FILES.problem(service, mount)
                for name, folder, _ in FILES.OLD_PLACES if name == service and FILES.inside(mount.source, folder)}
        self.assertEqual([(service, folder) for service, folder, _ in FILES.OLD_PLACES if (service, folder) not in used], [], "nothing uses these any more")

    def test_the_only_quadlets_are_containers(self):
        """A volume of Podman's own has no place, and nobody has looked at what a pod, a kube file or a build does to files."""
        self.assertEqual([name for name in tracked() if (kind := QUADLETS.search(name)) and not kind[0].startswith(".container")], [])


class JudgmentTests(unittest.TestCase):
    def test_every_way_to_write_a_health_check_is_seen(self):
        folder = "Volume=/local/pods/demo/data:/d\n"
        for line in ("HealthCmd=df /d", " HealthCmd = df /d ", "PodmanArgs=--health-cmd='df /d'", 'PodmanArgs=--rm --health-cmd "df /d"', "podman run --health-cmd=df image",
                     "HealthStartupCmd=df /d", "PodmanArgs=--health-startup-cmd='df /d'", "podman run --health-startup-cmd df image"):
            with self.subTest(line=line):
                text = f"[Container]\nContainerName=demo\n{folder}{line}\n"
                self.assertEqual(len(waits("demo", text, [Mount("/local/pods/demo/data", "/d", False)], {})), 1)
                self.assertEqual(waits("demo", text, [], {}), [])  # without a folder nothing can be silent
        mounts = [Mount("/local/pods/demo/data", "/d", False)]
        self.assertEqual(waits("demo", "HealthCmd=/a\n", mounts, {"demo": ("/a", "why")}), [])
        self.assertEqual(waits("demo", "HealthCmd=/b\n", mounts, {"demo": ("/a", "why")}), ["demo: /b"])  # another command than the one that was looked at
        self.assertEqual(waits("demo", "HealthCmd=/a\nHealthStartupCmd=df /d\n", mounts, {"demo": ("/a", "why")}), ["demo: df /d"])  # beside the one that was looked at
        for line in ("HealthCmd=none", "HealthStartupInterval=5s", "PodmanArgs=--health-cmd=none", "# HealthCmd=df /d", "HealthInterval=30s"):
            self.assertEqual(waits("demo", line + "\n", mounts, {}), [], line)

    def test_a_quadlet_out_of_sight_is_refused(self):
        role = "orchestration/ansible/roles/demo"
        playbook = "- ansible.builtin.copy:\n    dest: /etc/containers/systemd/{}\n    content: |\n{}"
        for name, text, words in ((f"{role}/files/demo.container.d/health.conf", "[Service]\nRestart=no\n", ["a drop-in"]),
                                  (f"{role}/templates/health.conf.j2", "[Container]\nHealthCmd=df /d\n", ["in another file"]),
                                  (f"{role}/tasks/main.yml", playbook.format("{{ name }}.container.d/x.conf", "      [Service]\n"), ["a drop-in"]),
                                  (f"{role}/tasks/main.yml", "path: /etc/containers/systemd/container.d", ["a drop-in"]),
                                  ("orchestration/ansible/playbooks/demo.yml", playbook.format("demo.container", "      [Container]\n      Image=x\n"), ["in another file"]),
                                  ("orchestration/ansible/playbooks/demo.yml", 'content: "[Container]\\nImage=x\\n"', ["in another file"]),
                                  ("scripts/demo", "[Container]\ndemo.container.d/x.conf", ["a drop-in", "in another file"])):
            with self.subTest(name=name, text=text):
                found = out_of_sight(name, text)
                self.assertEqual([word in line for word, line in zip(words, found, strict=True)], [True] * len(words))
        for name, text in ((f"{role}/templates/demo.container.j2", "[Container]\nImage=x\n"), ("services/x.container", "[Container]\n"),
                           (f"{role}/tasks/main.yml", "path: /etc/systemd/system/demo.service.d/x.conf"), (f"{role}/tasks/main.yml", "src: demo.container.j2\ndest: demo.container")):
            self.assertEqual(out_of_sight(name, text), [], name)
        for name, own in (("playbooks/tasks/test-demo.yml", True), ("playbooks/files/test-demo.sh", True), ("playbooks/test-demo.yml", True), ("playbooks/tasks/demo.yml", False), ("roles/demo/tasks/test-demo.yml", False)):
            self.assertEqual(bool(TESTS_OWN.fullmatch(f"orchestration/ansible/{name}")), own, name)

    def test_what_has_a_place(self):
        for mount in (Mount("/local/pods/demo/config/a.yaml", "/a", True), Mount("/vol/pods/demo/config", "/a", True), Mount("/local/pods/demo/secrets/key", "/k", True),
                      Mount("/vol/pods/demo/data", "/d", False), Mount("/local/pods/demo/data", "/d", False, ("Z",)), Mount("/vol/scratch/demo/cache/x", "/c", False),
                      Mount("/local/pods/demo/tmp", "/t", False), Mount("/local/pods/demo/secrets/demo.env", "", True, environment=True)):
            with self.subTest(mount=mount):
                self.assertEqual(FILES.problem("demo", mount), "")

    def test_what_is_refused(self):
        for mount, why in ((Mount("/etc/demo/a.yaml", "/a", True), "outside"), (Mount("/var/lib/demo", "/d", False), "outside"),
                           (Mount("/local/pods/other/data", "/d", False), "outside"), (Mount("/local/podsx/demo/data", "/d", False), "outside"),
                           (Mount("demo-data", "/d", False), "Podman's own"), (Mount("", "/d", False), "unnamed volume"), (Mount("%h/data", "/d", False), "Podman's own"),
                           (Mount("/local/pods/demo/../other/data", "/d", False), "plain path"), (Mount("/local/pods/$X/data", "/d", False), "plain path"),
                           (Mount("/local/pods/demo", "/d", True), "whole folder"), (Mount("/local/pods/demo/logs", "/d", False), "no place"),
                           (Mount("/local/pods/demo/cache", "/c", False), "no place"), (Mount("/vol/pods/demo/secrets", "/k", True), "no place"),
                           (Mount("/vol/pods/demo/export", "/e", False), "export"), (Mount("/vol/pods/demo/holder", "/h", True), "no place"),
                           (Mount("/local/pods/demo/config", "/a", False), "may write in config/"), (Mount("/local/pods/demo/secrets", "/k", False), "may write in secrets/"),
                           (Mount("/local/pods/demo/secrets/store/production", "/k", False), "may write in secrets/"),
                           (Mount("/vol/pods/demo/data", "/d", False, ("Z",)), "option Z"), (Mount("/etc/ssl/certs", "/ca", True), "outside"),
                           (Mount("/local/pods/demo/config/demo.env", "", True, environment=True), "in secrets/")):
            with self.subTest(mount=mount):
                self.assertIn(why, FILES.problem("demo", mount))

    def test_the_two_named_exceptions(self):
        store = Mount("/local/pods/cert-get-put/secrets/store/production", "/etc/letsencrypt", False)
        self.assertEqual(FILES.problem("cert-get-put", store), "")
        self.assertIn("may write", FILES.problem("cert-get-put", store._replace(source="/local/pods/cert-get-put/secrets")))
        self.assertIn("may write", FILES.problem("cert-get-put", store._replace(source="/local/pods/cert-get-put/secrets/stores")))
        self.assertIn("may write", FILES.problem("cert-get-put", store, {}))  # an entry that doesn't say so
        host = Mount("/etc/ssl/certs", "/ca", True)
        self.assertEqual(FILES.problem("mail-hub", host), "")
        self.assertIn("may write there", FILES.problem("mail-hub", host._replace(read_only=False)))
        self.assertIn("outside", FILES.problem("mail-hub", host._replace(source="/etc/ssl")))

    def test_every_way_to_write_a_mount_is_read(self):
        text = """[Unit]
Volume=/not/this:/x
[Container]
ContainerName=demo
# Volume=/nor/this:/x
Volume=/a:/b:ro,Z
Volume = /spaced:/b
Volume=/only-a-target
Volume=named:/b
Mount=type=bind,source=/c,target=/d,ro=true
Mount=type=bind,src=/c2,dst=/d,relabel=private
Mount=type=volume,target=/v
Mount=type=tmpfs,destination=/t
EnvironmentFile=-/e/demo.env
PodmanArgs=--volume=/f:/g -v /h:/i:ro \\
  --mount type=bind,source=/j,target=/k --env-file=/l
Tmpfs=/tmp
"""
        name, mounts = FILES.quadlet(text)
        self.assertEqual(name, "demo")
        self.assertEqual([(mount.source, mount.read_only) for mount in mounts],
                         [("/a", True), ("/spaced", False), ("", False), ("named", False), ("/c", True), ("/c2", False), ("", False),
                          ("/e/demo.env", True), ("/f", False), ("/h", True), ("/j", False), ("/l", True)])
        self.assertEqual(mounts[0].options, ("ro", "Z"))
        self.assertEqual(mounts[5].options, ("Z",))
        command = ["podman", "--log-level", "error", "run", "--name", "-v", "-v/a:/b", "--env-file", "/c", "-tv", "/d:/e", "-dit", "image", "-v", "/not/this:/x"]
        self.assertEqual([mount.source for mount in FILES.command_mounts(command)], ["/a", "/c", "/d"])

    def test_what_the_check_does_not_know_is_refused(self):
        for line in ("Rootfs=/etc/x", "GlobalArgs=--root=/srv", "SomethingNew=/x", "PodmanArgs=--rootfs /etc/x", "PodmanArgs=--volumes-from other",
                     "PodmanArgs=--something-new=/x", "PodmanArgs=--privileged", "PodmanArgs=-Z", "PodmanArgs=-tZ", "PodmanArgs=--rm image"):
            with self.subTest(line=line):
                mounts = FILES.quadlet(f"[Container]\nContainerName=demo\nVolume=/local/pods/demo/data:/d\n{line}\n")[1]
                self.assertTrue(any("doesn't know what that does" in FILES.problem("demo", mount) for mount in mounts), mounts)
        self.assertIn("outside", FILES.problem("demo", FILES.quadlet("[Container]\nPodmanArgs=-tv /etc/x:/x\n")[1][0]))
        self.assertIn("doesn't know", FILES.problem("demo", FILES.command_mounts(["podman", "kube", "play", "x.yaml"])[0]))
        for line in ("Secret=token", "PodmanArgs=--secret=token"):
            self.assertIn("a secret is a file in secrets/", FILES.problem("demo", FILES.quadlet(f"[Container]\n{line}\n")[1][0]))

    def test_every_way_to_write_a_start_is_seen(self):
        for text in ("podman run image", "/usr/bin/podman  container create image", "argv: [podman, run, image]", "argv:\n  - podman\n  - run\n  - image",
                     "argv:\n  - podman\n  - --log-level\n  - error\n  - run\n", "podman --log-level=error run image", '["podman", "--root", "/x", "create"]',
                     "podman kube play x.yaml", "podman play kube x.yaml", "podman pod create x", "podman container clone x", "podman compose up", "- podman_container:\n    name: x",
                     "containers.podman.podman_pod:\n  name: x", "sudo podman \\\n  run image"):
            with self.subTest(text=text):
                self.assertTrue(FILES.starts_container(text))
        for text in ("podman ps --all", "podman container inspect x", "# podman run image", "podman exec x run", "name: podman\nrun_once: true", "podman_container_networks: []",
                     "podman compose version", "podman network create x", "podman pull image"):
            with self.subTest(text=text):
                self.assertFalse(FILES.starts_container(text))

    def test_the_containers_of_a_host(self):
        def container(name, *mounts):
            return json.dumps({"Name": name, "Mounts": [{"Type": kind, "Source": source, "Destination": "/x", "RW": writes} for kind, source, writes in mounts]})
        lines = [container("cert-get-put", ("bind", "/var/lib/cert_get_put/production", True), ("bind", "/etc/cert_get_put/credentials", False)),
                 container("by-hand", ("bind", "/etc/by-hand", False), ("volume", "/var/lib/containers/storage/volumes/0a1b/_data", True)),
                 container("demo", ("bind", "/local/pods/demo/data", True), ("bind", "/usr/share/zoneinfo", False)), container("whoami")]
        found = FILES.container_files(lines, [{"name": "demo", "host_files": {"/usr/share/zoneinfo": "its clock"}}])
        self.assertEqual(found["old"], ["cert-get-put: /etc/cert_get_put/credentials is to be moved: make pod-move-in SERVICE=cert-get-put",
                                        "cert-get-put: /var/lib/cert_get_put/production is to be moved: make pod-move-in SERVICE=cert-get-put"])
        self.assertEqual(found["wrong"], ["by-hand: /etc/by-hand is outside this service's folders", "by-hand: an unnamed volume for /x is a volume of Podman's own"])
        self.assertEqual(FILES.container_files([], None), {"wrong": [], "old": []})
        # A path counts where it leads, too.
        lines = [container("demo", ("bind", "/local/pods/demo/data", True), ("bind", "/local/pods/demo/config", False))]
        self.assertEqual(FILES.container_sources(lines), ["/local/pods/demo/config", "/local/pods/demo/data"])
        self.assertEqual(FILES.container_files(lines, None, ["/local/pods/demo/config", "/local/pods/demo/data"])["wrong"], [])
        self.assertEqual(FILES.container_files(lines, None, ["/local/pods/demo/config", "/etc"])["wrong"],
                         ["demo: /local/pods/demo/data is a link, and /etc is outside this service's folders"])
        with self.assertRaises(ValueError):
            FILES.container_files(lines, None, ["/local/pods/demo/config"])
        # A place from before is known for its own service only.
        self.assertEqual(len(FILES.container_files([container("other", ("bind", "/etc/lab-watcher", False))])["wrong"]), 1)


if __name__ == "__main__":
    unittest.main()
