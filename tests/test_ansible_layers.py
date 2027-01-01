# check-fast: slow (86 s)
"""The converge layers (orchestration/ansible/layers.yml): each role in one layer,
no service without the base, and a limit binds every play, imported ones too."""

import contextlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
PLAYBOOKS = ROOT / "orchestration/ansible/playbooks"
ROLES = ROOT / "orchestration/ansible/roles"
CONFIG = yaml.safe_load((ROOT / "orchestration/ansible/layers.yml").read_text())
LAYERS, OUTSIDE, EXCEPTIONS = CONFIG["layers"], CONFIG["outside"], CONFIG["exceptions"]
ORDER = ["base", "platform", "service"]
LAYER_OF_ROLE = {role: layer for layer in LAYERS for role in LAYERS[layer]["roles"]}
LAYER_OF_PLAYBOOK = {name: layer for layer in LAYERS for name in LAYERS[layer]["playbooks"]}
INCLUDE = re.compile(r"^(ansible\.builtin\.)?(include|import)_role$")
BASE = "converge-base.yml"
import configuration  # noqa: E402  (the configuration the tests are given)

# ansible-playbook runs for real, locally and without tasks: the lookups refuse an example
# outside a syntax check, so it gets a live copy; ssh stays guarded.
_LIVE = contextlib.ExitStack()


def setUpModule():
    configuration.live_copy(_LIVE, fakes={"ansible-playbook": configuration.passthrough("ansible-playbook")})


def tearDownModule():
    _LIVE.close()


def entries(name):
    return yaml.safe_load((PLAYBOOKS / name).read_text()) or []


def imported(entry):
    return entry.get("ansible.builtin.import_playbook") or entry.get("import_playbook")


def included_roles(node):
    """Roles named by include_role and import_role anywhere in a play or task list."""
    if isinstance(node, dict):
        for key, value in node.items():
            if INCLUDE.match(str(key)):
                yield value["name"]
            else:
                yield from included_roles(value)
    elif isinstance(node, list):
        for item in node:
            yield from included_roles(item)


def play_roles(play):
    return {r if isinstance(r, str) else r["role"] for r in play.get("roles", [])} | set(included_roles(play))


def flat(name):
    """Every play that a playbook runs, in order, with the file it is in."""
    for entry in entries(name):
        if imported(entry):
            yield from flat(imported(entry))
        else:
            yield name, entry


def role_needs(role):
    needs = set()
    for path in list((ROLES / role / "tasks").glob("*.yml")) + list((ROLES / role / "handlers").glob("*.yml")):
        needs |= set(included_roles(yaml.safe_load(path.read_text())))
    meta = ROLES / role / "meta/main.yml"
    if meta.exists():
        needs |= {d if isinstance(d, str) else d["role"] for d in (yaml.safe_load(meta.read_text()) or {}).get("dependencies", [])}
    return needs


def problems(name, layer, plays):
    """What a layer playbook's own plays do against the rules."""
    allowed = set(LAYERS[layer]["roles"]) | set(EXCEPTIONS.get(name, {}).get("roles", []))
    found = [f"applies {role}, which is not a {layer} role" for play in plays for role in sorted(play_roles(play) - allowed)]
    return found


class LayerTests(unittest.TestCase):
    def test_every_role_and_playbook_is_in_exactly_one_place(self):
        roles = [r for layer in LAYERS.values() for r in layer["roles"]] + list(OUTSIDE["roles"])
        self.assertCountEqual(roles, [p.name for p in ROLES.iterdir() if p.is_dir()])
        playbooks = [p for layer in LAYERS.values() for p in layer["playbooks"]] + list(OUTSIDE["playbooks"]) + ["site.yml"]
        self.assertCountEqual(playbooks, [p.name for p in PLAYBOOKS.glob("*.yml") if not p.name.startswith("validate-")])
        self.assertEqual(list(LAYERS), ORDER)

    def test_playbooks_use_only_roles_of_their_own_layer(self):
        for name, layer in LAYER_OF_PLAYBOOK.items():
            with self.subTest(playbook=name):
                self.assertEqual(problems(name, layer, [e for e in entries(name) if not imported(e)]), [])

    def test_no_playbook_outside_the_layers_converges_a_host(self):
        for name in OUTSIDE["playbooks"]:
            if name.startswith("test-"):
                continue
            used = {r for e in entries(name) if not imported(e) for r in play_roles(e)}
            with self.subTest(playbook=name):
                self.assertEqual(used & set(LAYER_OF_ROLE), set(EXCEPTIONS.get(name, {}).get("roles", [])))

    def test_nothing_runs_without_the_base(self):
        """The base comes before any role, on exactly the same hosts."""
        for name in LAYER_OF_PLAYBOOK:
            if name == BASE or EXCEPTIONS.get(name, {}).get("no_base"):
                continue
            with self.subTest(playbook=name):
                applied = [(file, play) for file, play in flat(name) if play_roles(play)]
                self.assertEqual(applied[0][0], BASE, "the first roles must be the base's")
                [direct] = [e for e in entries(name) if imported(e) and not imported(e).startswith("validate-")]
                below = imported(direct)
                self.assertLess(ORDER.index(LAYER_OF_PLAYBOOK[below]), ORDER.index(LAYER_OF_PLAYBOOK[name]))
                if below == BASE:
                    for play in entries(name):
                        if play.get("hosts") not in (None, "localhost"):
                            self.assertEqual(direct["vars"]["base_hosts"], play["hosts"])

    def test_the_base_playbook_lists_every_base_role_once(self):
        [play] = entries(BASE)
        listed = [r["role"] for r in play["roles"]]
        # agent_accounts applies agent_access; the firewall is not in the base yet.
        self.assertCountEqual(listed, set(LAYERS["base"]["roles"]) - {"agent_access", "firewalld_firewall", "ufw_firewall"})
        # sshd has to read the keys of the accounts, so it runs with their tag too.
        self.assertTrue(all({"baseline", r["role"], *(["agent_accounts"] if r["role"] == "sshd" else [])} == set(r["tags"]) for r in play["roles"]))
        # agent_accounts comes before anything else that can fail, but after cloud-init is done.
        self.assertEqual(listed[:2], ["cloud_init_base", "agent_accounts"])

    def test_no_role_needs_a_higher_layer(self):
        for role, layer in LAYER_OF_ROLE.items():
            for need in role_needs(role):
                with self.subTest(role=role, needs=need):
                    self.assertLessEqual(ORDER.index(LAYER_OF_ROLE[need]), ORDER.index(layer))

    def test_exceptions_have_a_reason_and_are_used(self):
        for name, exception in EXCEPTIONS.items():
            with self.subTest(playbook=name):
                self.assertTrue(exception["reason"].strip())
                used = {r for e in entries(name) if not imported(e) for r in play_roles(e)}
                self.assertLessEqual(set(exception["roles"]), used, "a stale exception")

    def test_the_tests_would_notice(self):
        play = {"hosts": "podman_hosts", "tasks": [{"block": [{"include_role": {"name": "local_users"}}]}]}
        self.assertEqual(problems("converge-podman-host.yml", "platform", [play]),
                         ["applies local_users, which is not a platform role"])


@unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-playbook is needed")
class LimitTests(unittest.TestCase):
    """Ansible resolves the hosts of every play, imported ones included."""

    def hosts(self, playbook, *args):
        # The DNS and LDAP playbooks add their hosts while they run, so this
        # inventory has the groups already.
        pair = {"hosts": {"infra01": {}, "infra02": {}}}
        extra = {"all": {"children": {"dns_servers": pair, "identity_servers": pair}}}
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "groups.yml").write_text(yaml.safe_dump(extra))
            result = subprocess.run(
                ["ansible-playbook", "-i", str(ROOT / "tests/config/metadata/inventory/private/hosts.yml"), "-i", f"{tmp}/groups.yml",
                 "--list-hosts", *args, str(PLAYBOOKS / playbook)],
                capture_output=True, text=True, check=False,
                env={**os.environ, "ANSIBLE_CONFIG": str(ROOT / "orchestration/ansible/ansible.cfg")})
        self.assertEqual(result.returncode, 0, result.stderr)
        found = []
        for play in re.split(r"^\s+play #", result.stdout, flags=re.M)[1:]:
            names = set(re.findall(r"^      (\S+)$", play, re.M))
            if names and names != {"localhost"}:
                found.append(names)
        # A limit that empties a play would hide the play here.
        self.assertEqual(len(found), len([1 for _, p in flat(playbook) if p["hosts"] != "localhost"]), result.stdout)
        return found

    def test_each_limit_binds_every_play(self):
        for playbook, args, expected in (
                ("converge-dns-server.yml", ["-e", "dns_server_limit=infra01"], {"infra01"}),
                ("converge-dns-server.yml", [], {"infra01", "infra02"}),
                ("converge-dns-server.yml", ["--limit", "infra02"], {"infra02"}),
                ("converge-identity-server.yml", ["-e", "identity_server_limit=infra02"], {"infra02"}),
                ("converge-identity-server.yml", [], {"infra01", "infra02"}),
                ("converge-agent-host.yml", ["--limit", "workbench01"], {"workbench01"}),
                ("converge-agent-host.yml", [], {"workbench01", "workbench02"}),
                ("converge-proxmox-node.yml", ["--limit", "node01"], {"node01"}),
                ("converge-proxmox-node.yml", [], {"node01", "node02", "node03"}),
                ("deploy-podman-services.yml", ["--limit", "podman_hosts"], {"app01"}),
                ("converge-firewall-and-mounts.yml", ["--limit", "node02"], {"node02"}),
                ("converge-network-services.yml", ["--limit", "kube-wk01"], {"kube-wk01"}),
                # make agent-access-converge, make vm-converge
                (BASE, ["--limit", "infra01,workbench01"], {"infra01", "workbench01"}),
                (BASE, ["-e", "base_hosts=cloud_vms", "--limit", "app01"], {"app01"})):
            with self.subTest(playbook=playbook, args=args):
                self.assertTrue(all(found == expected for found in self.hosts(playbook, *args)))

    def base(self, inventory, limit):
        """The base with its checks alone, on this machine."""
        return subprocess.run(
            ["ansible-playbook", "-i", inventory, "-c", "local", "--limit", limit, "--tags", "nothing",
             "-e", "base_hosts=all", "-e", "ansible_become=false", str(PLAYBOOKS / BASE)],
            capture_output=True, text=True, check=False,
            env={**os.environ, "ANSIBLE_CONFIG": str(ROOT / "orchestration/ansible/ansible.cfg"), "ANSIBLE_NOCOLOR": "1"})

    def test_an_unknown_name_next_to_a_known_one_stops_the_run(self):
        """Ansible itself only warns about it."""
        for limit, status in (("here", 0), ("here,typo01", 2)):
            result = self.base("here,", limit)
            self.assertEqual(result.returncode, status, result.stdout)
        self.assertIn("Not in the inventory: typo01", result.stdout)

    def test_the_limit_that_a_make_target_gives_passes_the_check_of_names(self):
        """Two targets put localhost beside the host; an inventory doesn't list it."""
        for target, host in ((["podman-firewall-converge", "LIMIT=app01"], "app01"), (["proxmox-converge", "LIMIT=node01"], "node01")):
            made = subprocess.run(["make", "-n", *target], cwd=ROOT, capture_output=True, text=True, check=False,
                                  env={**os.environ, "GRUMPYLAB_ENV_FILE": os.devnull})
            limits = re.findall(r'--limit "(localhost,[^"]+)"', made.stdout)
            self.assertEqual(set(limits), {f"localhost,{host}"}, made.stdout + made.stderr)
            for limit, status in ((limits[0], 0), (limits[0] + ",typo01", 2)):
                with self.subTest(target=target[0], limit=limit):
                    result = self.base(f"{host},", limit)
                    self.assertEqual(result.returncode, status, result.stdout)
                    self.assertRegex(result.stdout, rf"{host} +: ok=[1-9]" if status == 0 else "Not in the inventory: typo01\\b")

    def test_the_base_alone_reaches_every_managed_host(self):
        [found] = self.hosts(BASE)
        inventory = yaml.safe_load((ROOT / "tests/config/metadata/inventory/private/hosts.yml").read_text())["all"]["children"]
        linux = {host for name, group in inventory.items() if name not in ("opnsense", "synology") for host in group.get("hosts") or {}}
        self.assertEqual(found, linux)


if __name__ == "__main__":
    unittest.main()
