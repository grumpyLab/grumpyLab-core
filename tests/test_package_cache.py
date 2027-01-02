# check-fast: slow (126 s)
"""The package cache: its settings are checked, and a host fetches directly whenever the cache doesn't answer (core#57)."""

import base64
import copy
import http.server
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import package_cache_config  # noqa: E402

RULES = package_cache_config.rules
CLIENT = ROOT / "orchestration/ansible/roles/package_cache_client"
SERVER = ROOT / "orchestration/ansible/roles/package_cache"
TEST_DATA = ROOT / "tests/config"
CACHE = yaml.safe_load((TEST_DATA / package_cache_config.CONFIG).read_text())["package_cache"]
MAINTAINED = ["debian", "proxmox", "rocky", "ubuntu"]
PORTS = [{"name": "package-cache", "port": 3142, "container_port": 3142, "from": ["192.0.2.0/24"]}]


class Settings(unittest.TestCase):
    def errors(self, published=PORTS, maintained=MAINTAINED, **changes):
        cache = {**copy.deepcopy(CACHE), **changes}
        return RULES.package_cache_errors({key: value for key, value in cache.items() if value != "gone"}, maintained, published)

    def test_the_test_data_passes(self):
        self.assertEqual(self.errors(), [])
        self.assertEqual(package_cache_config.validate(TEST_DATA), [])

    def test_what_is_wrong_is_named(self):
        for changes, text in (({"name": "Packages"}, "name is"), ({"port": 80}, "port is"), ({"port": True}, "port is"), ({"folders": {"config": "/a/b", "cache": "/a/c"}}, "folders goes: the pod layout says where"),
                              ({"max_gb": 20}, "max_gb goes: its size is cache_max_gb, with the entry package-cache"), ({"folder": "/srv/x"}, "folder is unknown"), ({"clients": []}, "clients lists"),
                              ({"clients": ["0.0.0.0/0"]}, "is everybody"), ({"clients": ["192.0.2.5/24"]}, "not an IPv4 network"), ({"clients": "192.0.2.0/24"}, "clients lists"),
                              ({"distributions": ["debian", "suse"], "without": dict.fromkeys(MAINTAINED, "x")}, "suse is unknown"), ({"used_by": ["arch"]}, "used_by: arch"),
                              ({"replaces": ["/etc/passwd"]}, "replaces:"), ({"image": "x"}, "image is unknown")):
            with self.subTest(changes=changes):
                self.assertIn(text, "; ".join(self.errors(**changes)))

    def test_a_maintained_distribution_without_a_setting_is_named(self):
        self.assertEqual(self.errors(distributions=["debian", "ubuntu", "rocky"]),
                         ["proxmox is maintained here but not in distributions; add it, or name it in `without` with the reason"])
        self.assertEqual(self.errors(distributions=["debian", "ubuntu", "rocky"], without={"proxmox": "its nodes fetch directly"}), [])
        self.assertEqual(len(self.errors(distributions=["debian", "ubuntu", "rocky"], without={"proxmox": ""})), 1)

    def test_a_new_distribution_in_the_catalog_is_noticed(self):
        self.assertLessEqual({"debian", "rocky", "ubuntu"}, set(package_cache_config.maintained(TEST_DATA)))
        self.assertIn("proxmox", package_cache_config.maintained(TEST_DATA))
        self.assertIn("plan9 is maintained here", "; ".join(self.errors(maintained=[*MAINTAINED, "plan9"])))

    def test_the_firewall_names_the_same_networks(self):
        for published in ([], [{**PORTS[0], "from": ["192.0.2.0/24", "198.51.100.0/24"]}], [{**PORTS[0], "container_port": 80}], PORTS * 2):
            self.assertIn("podman/services.yaml must name the port", "; ".join(self.errors(published=published)))

    def test_a_source_of_the_installations_own(self):
        source = {"path": "tools", "known_as": ["apt.example.net/tools"], "fetch": "https://apt.example.net/tools"}
        self.assertEqual(self.errors(sources=[source]), [])
        cache = {**CACHE, "sources": [source]}
        self.assertIn("Remap-tools: apt.example.net/tools /tools ; https://apt.example.net/tools\n", RULES.package_cache_upstreams(cache))
        self.assertIn("apt.example.net/tools", RULES.package_cache_places(cache))
        for change in ({"path": "Tools x"}, {"known_as": ["http://apt.example.net/tools"]}, {"known_as": []}, {"fetch": "ftp://x/y"}, {"fetch": "https://x/y ; z"}, {"path": "debian"}):
            self.assertTrue(self.errors(sources=[{**source, **change}]), change)
        self.assertTrue(self.errors(sources=[{"path": "tools"}]))

    def test_two_paths_that_the_cache_would_take_for_one(self):
        sources = [{"path": path, "known_as": [f"apt.example.net/{path}"], "fetch": f"https://apt.example.net/{path}"} for path in ("a-b", "ab")]
        self.assertEqual(self.errors(sources=sources), ["two paths differ only in their hyphens, so the cache would take them for one: ab"])
        self.assertEqual(self.errors(sources=sources[:1]), [])

    def test_only_the_named_distributions_hosts_use_it(self):
        cache = {**CACHE, "used_by": ["debian"]}
        self.assertTrue(RULES.package_cache_used(cache, "Debian", ["managed_linux"]))
        self.assertFalse(RULES.package_cache_used(cache, "Ubuntu", []))
        self.assertFalse(RULES.package_cache_used(cache, "Debian", ["proxmox"]))  # a node goes by `proxmox`
        self.assertTrue(RULES.package_cache_used({**CACHE, "used_by": ["proxmox"]}, "Debian", ["proxmox"]))
        self.assertFalse(RULES.package_cache_used({}, "Debian", []))
        self.assertFalse(RULES.package_cache_used(cache, "Fedora", []))


class Answer(http.server.BaseHTTPRequestHandler):
    """As the cache: 406 for its start page, and `fetches` for an address."""
    start, fetches = 406, 200

    def do_HEAD(self):
        self.send_response(self.start if self.path == "/" else self.fetches)
        self.end_headers()

    def log_message(self, *_):
        pass


class Program(unittest.TestCase):
    """The program that apt asks, run as it is."""

    def ask(self, port, address):
        text = jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True).from_string((CLIENT / "templates/package-cache-proxy.j2").read_text()).render(
            package_cache_client_places=RULES.package_cache_places(CACHE), package_cache_client_name="127.0.0.1", package_cache_client_port=port)
        with tempfile.NamedTemporaryFile("w", suffix=".sh") as program:
            program.write(text)
            program.flush()
            done = subprocess.run(["bash", program.name, address], capture_output=True, text=True, timeout=20)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return done.stdout.strip()

    def cache(self, **answers):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), type("Cache", (Answer,), answers))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def test_a_cache_that_cannot_fetch_the_address_is_passed_by(self):
        address = "http://deb.debian.org/debian/dists/trixie/InRelease"
        for status in (403, 406, 500, 503):  # its start page answers as always
            self.assertEqual(self.ask(self.cache(fetches=status), address), "DIRECT", status)
        for status in (200, 304, 404):
            port = self.cache(fetches=status)
            self.assertEqual(self.ask(port, address), f"http://127.0.0.1:{port}", status)
        for status in (200, 403, 503):
            self.assertEqual(self.ask(self.cache(start=status), "http://deb.debian.org"), "DIRECT", status)

    def test_the_cache_answers(self):
        port = self.cache()
        for address in ("http://deb.debian.org/debian/dists/x", "http://deb.debian.org:80/debian", "http://deb.debian.org/debian/", "http://security.ubuntu.com/ubuntu",
                        "http://deb.debian.org/debian-debug/x", "http://download.proxmox.com", "http://download.proxmox.com/"):
            self.assertEqual(self.ask(port, address), f"http://127.0.0.1:{port}", address)
        for address in ("http://ppa.launchpad.net/x", "http://deb.debian.org.example.net/debian", "http://notdeb.debian.org/debian", "", "/", "http://$(id)/",
                        "http://deb.debian.org/debian-ports/x", "http://deb.debian.org/other", "http://dl.rockylinux.org/pub/epel", "https://deb.debian.org/debian"):
            self.assertEqual(self.ask(port, address), "DIRECT", address)

    def test_it_is_down_or_hangs(self):
        with socket.socket() as silent:
            silent.bind(("127.0.0.1", 0))
            port = silent.getsockname()[1]
            self.assertEqual(self.ask(port, "http://deb.debian.org/debian"), "DIRECT")  # nothing listens
            silent.listen()
            self.assertEqual(self.ask(port, "http://deb.debian.org/debian"), "DIRECT")  # it takes the connection and says nothing


@unittest.skipUnless(shutil.which("ansible-playbook"), "needs ansible-playbook")
class Mirrors(unittest.TestCase):
    """The role's own two tasks for Debian's lists of mirrors, on files in a temporary folder."""

    OURS = "http://deb.debian.org/debian\tpriority:1\n"
    DEBIANS = "https://deb.debian.org/debian\n"

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.list = self.tmp / "debian.list"

    def run_role(self, use, before):
        """The list afterwards, and what the run said of it."""
        self.list.write_text(before)
        tasks = [task for task in yaml.safe_load((CLIENT / "tasks/debian.yml").read_text()) if "/etc/apt/mirrors" in str(task)]
        self.assertEqual(len(tasks), 2)
        play = [{"hosts": "localhost", "gather_facts": False, "vars": {"package_cache_client_use": use}, "tasks": tasks}]
        playbook = self.tmp / "play.yml"
        playbook.write_text(yaml.safe_dump(play, sort_keys=False).replace("/etc/apt/mirrors", str(self.tmp)))
        done = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", str(playbook)], cwd=ROOT, capture_output=True, text=True, timeout=120,
                              env={**os.environ, "ANSIBLE_CONFIG": str(ROOT / "orchestration/ansible/ansible.cfg"), "ANSIBLE_NOCOLOR": "1"})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertFalse((self.tmp / "debian-security.list").exists())
        return self.list.read_text(), "changed=1" in done.stdout

    def test_our_line_goes_in_front_and_away_again(self):
        self.assertEqual(self.run_role(True, self.DEBIANS), (self.OURS + self.DEBIANS, True))
        self.assertEqual(self.run_role(True, self.OURS + self.DEBIANS), (self.OURS + self.DEBIANS, False))
        self.assertEqual(self.run_role(False, self.OURS + self.DEBIANS), (self.DEBIANS, True))

    def test_what_somebody_else_wrote_stays(self):
        other = "# ours\nhttps://mirror.example.net/debian\tpriority:1\n"
        for use in (True, False):
            self.assertEqual(self.run_role(use, other), (other, False))
        self.assertEqual(self.run_role(False, self.DEBIANS), (self.DEBIANS, False))
        self.assertEqual(self.run_role(False, other + self.OURS + self.DEBIANS), (other + self.DEBIANS, True))


@unittest.skipUnless(shutil.which("ansible-playbook"), "needs ansible-playbook")
class Validation(unittest.TestCase):
    """The validation's own question to the cache, with a program in Podman's place (core#551)."""

    PLAY = yaml.safe_load((ROOT / "orchestration/ansible/playbooks/validate-package-cache.yml").read_text())[0]

    def ask(self, podman, *more):
        """The run's exit code and text, how often it asked, and how long it took. The limits are one second instead of 30
        and four instead of 600. It runs the first question's two tasks, and those named in `more`."""
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        program = tmp / "podman"
        program.write_text(f"#!/bin/bash\necho \"$*\" >>{tmp}/asked\n{podman}\n")
        program.chmod(0o755)
        (tmp / "curl").write_text("#!/bin/bash\necho -n 503\n")
        (tmp / "curl").chmod(0o755)
        first = [task["name"] for task in self.PLAY["tasks"]].index("Ask the cache whether it is well")
        tasks = copy.deepcopy(self.PLAY["tasks"][first:first + 2] + [task for task in self.PLAY["tasks"] if task["name"] in more])
        self.assertEqual(len(tasks), 2 + len(more))
        tasks[0]["delay"] = 0
        limits = {}
        for name, real, short in (("in_container", "30", "1"), ("in_container_long", "600", "4")):
            limits[name] = [{"--kill-after=5": "--kill-after=1", real: short}.get(word, word) for word in self.PLAY["vars"][name]]
            self.assertEqual(limits[name][:3], ["timeout", "--kill-after=1", short])
        playbook = tmp / "play.yml"
        playbook.write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "vars": {**self.PLAY["vars"], **limits, "address": "http://x", "package_cache": {"distributions": ["debian"]}}, "tasks": tasks}], sort_keys=False))
        began = time.monotonic()
        done = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", str(playbook)], cwd=ROOT, capture_output=True, text=True, timeout=120,
                              env={**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}", "ANSIBLE_CONFIG": str(ROOT / "orchestration/ansible/ansible.cfg"), "ANSIBLE_NOCOLOR": "1"})
        return done.returncode, " ".join((done.stdout + done.stderr).split()), (tmp / "asked").read_text().splitlines(), time.monotonic() - began

    def test_a_call_that_hangs_is_ended_and_not_repeated(self):
        for podman in ("exec sleep 90", "trap '' TERM\nwhile :; do sleep 1; done"):  # the second one ends only by a kill
            with self.subTest(podman=podman):
                code, text, asked, seconds = self.ask(podman)
                self.assertNotEqual(code, 0)
                self.assertIn("Its storage is probably silent", text)
                self.assertEqual(asked, ["exec package-cache healthcheck"])
                self.assertLess(seconds, 60)

    def test_an_answer_counts_and_a_bad_one_is_asked_again(self):
        code, text, asked, _ = self.ask("exit 0")
        self.assertEqual((code, len(asked)), (0, 1), text)
        code, text, asked, _ = self.ask("echo no space; exit 1")
        self.assertNotEqual(code, 0)
        self.assertIn("The cache is not well: no space", text)
        self.assertGreater(len(asked), 1)

    def test_a_name_that_was_not_looked_up_is_said(self):
        code, text, _, _ = self.ask("exit 0", "Fetch a small file of each distribution", "Require each of them")
        self.assertNotEqual(code, 0)
        self.assertRegex(text, "Not fetched: debian [(]503 [)].*could not look up a server's name")

    COUNT = ("Read how full it is", "Require that it said so", "Show it")

    def test_a_long_count_passes_and_one_without_an_end_is_ended(self):
        """The count goes through the whole cache, so it may take longer than the first question's limit."""
        count = '[[ "$3" == status ]] || exit 0\n'
        code, text, asked, _ = self.ask(f"{count}sleep 2; echo size: 3 GB", *self.COUNT)
        self.assertEqual(code, 0, text)
        self.assertIn("size: 3 GB", text)
        self.assertEqual(asked, ["exec package-cache healthcheck", "exec package-cache status"])
        for end in ("exec sleep 90", "trap '' TERM\nwhile :; do sleep 1; done"):
            with self.subTest(end=end):
                code, text, asked, seconds = self.ask(count + end, *self.COUNT)
                self.assertNotEqual(code, 0)
                self.assertIn("took longer than 10 minutes and was ended. Its storage is very slow, or has gone silent", text)
                self.assertEqual(len(asked), 2)
                self.assertLess(seconds, 60)
        code, text, _, _ = self.ask(f"{count}echo no folder >&2; exit 1", *self.COUNT)
        self.assertNotEqual(code, 0)
        self.assertIn("The cache could not say how full it is: no folder", text)

    def test_nothing_is_asked_in_the_container_without_the_limit(self):
        commands = [str(task["ansible.builtin.command"]) for task in self.PLAY["tasks"] if "ansible.builtin.command" in task]
        self.assertEqual([command.split(" + ")[0].split()[-1] for command in commands if "in_container" in command], ["in_container", "in_container_long"])
        self.assertFalse([command for command in commands if "podman" in command])


class Roles(unittest.TestCase):
    def test_a_source_with_one_address_gets_a_second_way_past_the_cache(self):
        name = CLIENT / "filter_plugins/package_cache_second_way.py"
        spec = importlib.util.spec_from_file_location("package_cache_second_way", name)
        spec.loader.exec_module(module := importlib.util.module_from_spec(spec))
        places, node = RULES.package_cache_places(CACHE), "http://download.proxmox.com/debian/pve"
        second = "https://download.proxmox.com:443/debian/pve"  # with the port, or apt takes both for one
        fields, line = f"Types: deb\nURIs: {node}\nSuites: trixie\n", f"deb [arch=amd64] {node} trixie x  # mine\n"
        for before, wanted in ((fields, f"URIs: {node} {second}\nSuites"), (line, f"{line}deb [arch=amd64] {second} trixie x #"),
                               (fields.replace(node, f"{node} https://own.example.net/x"), f"https://own.example.net/x {second}\n")):
            after = module.package_cache_second_way(before, places, True)
            self.assertIn(wanted, after)
            self.assertEqual(module.package_cache_second_way(after, places, True), after)
            self.assertEqual(module.package_cache_second_way(after, places, False), before)
        for other in ("http://archive.ubuntu.com/ubuntu", "http://deb.debian.org/other", "https://deb.debian.org/debian", "mirror+file:/etc/apt/mirrors/debian.list"):
            self.assertEqual(module.package_cache_second_way(fields.replace(node, other), places, True), fields.replace(node, other))

    def test_https_never_takes_the_answer_that_was_for_http(self):
        task = next(task for task in yaml.safe_load((CLIENT / "tasks/debian.yml").read_text()) if task["name"] == "Have apt ask it")
        self.assertIn('Acquire::https::Proxy::{{ server }} "DIRECT";', task["ansible.builtin.copy"]["content"])

    def test_a_preview_on_a_new_host_restarts_nothing(self):
        for handler in yaml.safe_load((SERVER / "handlers/main.yml").read_text()):
            self.assertEqual(handler["when"], "not ansible_check_mode")

    def test_dnf_has_the_distributions_server_behind_the_cache(self):
        text = jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True).from_string((CLIENT / "templates/package-cache.repo.j2").read_text()).render(
            package_cache_client_name="packages.lab.example.net", package_cache_client_port=3142, ansible_facts={"distribution_major_version": "9"})
        self.assertEqual(text.count("http://packages.lab.example.net:3142/rocky/"), 3)
        self.assertEqual(text.count("\n        https://dl.rockylinux.org/pub/rocky/"), 3)
        self.assertEqual(text.count("gpgcheck=1"), 3)
        self.assertEqual(text.count("[package-cache-"), 3)

    def test_the_base_uses_the_switch_and_a_guest_gets_none(self):
        play = yaml.safe_load((ROOT / "orchestration/ansible/playbooks/converge-base.yml").read_text())[0]
        names = [role["role"] for role in play["roles"]]
        self.assertLess(names.index("package_cache_client"), names.index("common_baseline"))
        role = play["roles"][names.index("package_cache_client")]
        self.assertIn("package_cache_used(ansible_facts.distribution, group_names)", role["package_cache_client_use"])
        self.assertIn("not (sandbox_guest | default(false) | bool)", play["vars"]["base_package_cache"])

    def test_the_playbooks_take_what_the_layout_and_the_entry_say(self):
        """The two tasks files as the converge uses them, with a host's own layout in a temporary folder."""
        layout = {"folders": {"pods": "/srv/a/pods", "scratch": "/srv/a/scratch", "local": "/srv/a/local"},
                  "services": {"package-cache": {"uid": 70613, "parts": {"config": "pods", "cache": "scratch"}}}}
        plays = ROOT / "orchestration/ansible/playbooks"
        [play] = [play for play in yaml.safe_load((plays / "converge-package-cache.yml").read_text()) if play.get("roles")]
        [role] = play["roles"]
        given = {name: role[f"package_cache_{name}"] for name in ("uid", "config_folder", "cache_folder", "max_gb")}
        tasks = yaml.safe_load((plays / "tasks/pod-service.yml").read_text())[1:2]
        with tempfile.TemporaryDirectory() as folder:
            playbook = Path(folder, "play.yml")
            playbook.write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "tasks": [*tasks, {"ansible.builtin.debug": {"msg": {"given": given}}}], "vars": {
                "pod_service": "package-cache", "package_cache_own": {"cache_max_gb": 20},
                "pod_service_layout": {"content": base64.b64encode(json.dumps(layout).encode()).decode()}}}]))
            done = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", str(playbook)], cwd=ROOT, capture_output=True, text=True, timeout=120,
                                  env={**os.environ, "ANSIBLE_CONFIG": str(ROOT / "orchestration/ansible/ansible.cfg"), "ANSIBLE_NOCOLOR": "1"})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        found = dict(re.findall(r"""(uid|config_folder|cache_folder|max_gb)["']?: ["']?([^\s"',]+)""", done.stdout))
        self.assertEqual(found, {"uid": "70613", "config_folder": "/srv/a/pods/package-cache/config", "cache_folder": "/srv/a/scratch/package-cache/cache", "max_gb": "20"})

    def test_what_it_writes_is_what_the_image_reads(self):
        """One NAME=value in a line, without quotes, and written by the layout's program: root has no rights on the share."""
        [task] = [task for task in yaml.safe_load((SERVER / "tasks/main.yml").read_text()) if "loop" in task]
        env = jinja2.Environment(undefined=jinja2.StrictUndefined, keep_trailing_newline=True)
        written = {item["name"]: env.from_string(item["content"]).render(package_cache_clients=["192.0.2.0/24", "198.51.100.7/32"], package_cache_max_gb=20,
                                                                        package_cache_upstreams=RULES.package_cache_upstreams(CACHE)) for item in task["loop"]}
        self.assertEqual([line for line in written["settings"].splitlines() if not line.startswith("#")], ["ACNG_NETWORKS=192.0.2.0/24 198.51.100.7/32", "ACNG_MAX_GB=20"])
        self.assertIn("Remap-debian: deb.debian.org/debian /debian ; https://deb.debian.org/debian\n", written["upstreams.conf"])
        self.assertIn("'/usr/local/sbin/pod-layout', 'put', 'package-cache', 'config/' ~ item.name", task["ansible.builtin.command"]["argv"])
        self.assertNotIn("Environment", (SERVER / "templates/package-cache.container.j2").read_text())

    def test_the_image_needs_its_digest_and_each_folder_is_a_setting(self):
        tasks = yaml.safe_load((SERVER / "tasks/main.yml").read_text())
        require = next(task for task in tasks if task["name"] == "Require an image by its digest")
        self.assertIn("@sha256:[0-9a-f]{64}$", require["ansible.builtin.assert"]["that"])
        unit = (SERVER / "templates/package-cache.container.j2").read_text()
        volumes = [line for line in unit.splitlines() if line.startswith("Volume=")]
        self.assertTrue(volumes and all(re.match(r"Volume=\{\{ package_cache_(config|cache)_folder \}\}:", line) for line in volumes), volumes)
        defaults = yaml.safe_load((SERVER / "defaults/main.yml").read_text())
        self.assertEqual((defaults["package_cache_config_folder"], defaults["package_cache_cache_folder"]), ("", ""))
