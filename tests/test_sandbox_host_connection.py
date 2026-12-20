"""The sandbox host's connection and the agent-access bootstrap find agent-rw's public key
on an agent host too.

An agent host's fetched set names the public key agent-rw.pub, not <private key>.pub, so
the key comes from AGENT_RW_SSH_PUBLIC_KEY, which the Makefile sets, before the file.
"""

from pathlib import Path
import re
import unittest

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[1]
PLAYBOOKS = ROOT / "orchestration/ansible/playbooks"
# Each file that reads the key, with its make targets.
SOURCES = {
    PLAYBOOKS / "tasks/sandbox-host-connection.yml": ("sandbox-host-converge", "sandbox-host-patch-test"),
    PLAYBOOKS / "bootstrap-agent-access.yml": ("agent-access-bootstrap",),
}
BODY = "AAAAC3NzaC1lZDI1NTE5AAAAIFakeKeyBodyForTestsOnly"


def key_body(source: Path, environ: dict[str, str], files: dict[str, str], key_file: str) -> str:
    expression = yaml.safe_load(source.read_text())[0]["vars"]["agent_access_rw_key_body"]

    def lookup(kind, name):
        if kind == "ansible.builtin.env":
            return environ.get(name, "")
        if kind == "ansible.builtin.file":
            if name not in files:
                raise FileNotFoundError(name)
            return files[name]
        raise AssertionError(kind)

    return jinja2.Environment().from_string(expression).render(lookup=lookup, agent_access_rw_key_file=key_file)


class KeyBodyTests(unittest.TestCase):
    def test_the_passed_public_key_wins_without_any_file(self):
        for source in SOURCES:
            with self.subTest(source=source.name):
                body = key_body(source, {"AGENT_RW_SSH_PUBLIC_KEY": f"ssh-ed25519 {BODY} agent-rw"}, {},
                                "/run/agent/secrets/agent-rw.key")
                self.assertEqual(body, BODY)

    def test_without_it_the_file_beside_the_private_key(self):
        for source in SOURCES:
            with self.subTest(source=source.name):
                body = key_body(source, {}, {"/keys/agent-rw.key.pub": f"ssh-ed25519 {BODY} agent-rw\n"},
                                "/keys/agent-rw.key")
                self.assertEqual(body, BODY)

    def test_every_target_that_reads_the_key_passes_it(self):
        makefile = (ROOT / "Makefile").read_text()
        for target in [target for targets in SOURCES.values() for target in targets]:
            with self.subTest(target=target):
                recipe = re.search(rf"(?m)^{target}:.*\n((?:\t.*\n)+)", makefile)[1]
                self.assertIn("$(AGENT_RW_PUBLIC_KEY_ENV)", recipe)


if __name__ == "__main__":
    unittest.main()
