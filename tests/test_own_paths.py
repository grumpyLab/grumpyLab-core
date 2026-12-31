"""Where our own files are on a host (docs/specifications/technical-specification.md#our-own-files-on-a-host): no path of another kind."""

from pathlib import Path
import re
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
FOLDERS = ("orchestration", "scripts", "services", "iac")
# A folder or file of ours in one of a host's own places. Our drop-ins in another program's folder
# (/etc/sudoers.d/90-grumpylab-agent-rw) are that program's kind of file, and no part of this.
OURS = re.compile(r"(?<![\w.}/-])/(?:etc|usr(?:/local)?/[a-z]+|var/(?:lib|cache|log|spool|opt)|run|opt|srv|root)/grumpylab[\w./-]*")
PLACES = (
    "/etc/grumpylab/",
    "/usr/local/sbin/grumpylab-", "/usr/local/lib/grumpylab/", "/usr/local/libexec/grumpylab/",
    "/var/lib/grumpylab/", "/var/lib/grumpylab-",
    "/var/cache/grumpylab/",
    "/run/grumpylab-",
)
# What is in /etc/grumpylab, each a setting that Ansible writes, or a key for a tool of the host. Not here: anything that
# a tool writes while it runs (/var/lib/grumpylab), a program, and a file of a container (the pod layout).
SETTINGS = {
    "agent-host-status.json": "settings of the session status", "guardrail-check.json": "settings of the guardrail check",
    "sandbox-idle.json": "settings of the sandbox host's shutdown", "pod-layout.json": "settings of the pod layout",
    "pod-moves": "what may move into the pod layout and has no entry in it",
    "github-app": "settings of the GitHub App's helpers", "github-app-key": "the GitHub App's key",
    "agent-secrets": "settings of the secrets' fetch", "agent-secrets-token": "the token for the secrets' fetch, and its last day",
}
# Each with the reason, and gone with it.
EXCEPTIONS = {
    "/etc/grumpylab/operators": "the record's old place, read until every host is converged (core#556)",
    "/etc/grumpylab/operators-sshd.earlier": "the same",
    "/etc/grumpylab/podman": "containers' files; they move with core#464",
    "/etc/grumpylab/secrets-stand-in": "a rehearsal's stand-in, on sandbox guests only",
    "/usr/local/share/grumpylab-sandbox-ldap-ca.pem": "a throwaway CA, on sandbox guests only",
}


def problem(path: str) -> str:
    path = path.rstrip("./")
    if any(path == known or path.startswith((f"{known}/", f"{known}.")) for known in EXCEPTIONS):
        return ""
    if not f"{path}/".startswith(PLACES):
        return f"{path}: none of the places for our own files"
    if path.startswith("/etc/grumpylab/") and path.split("/")[3] not in SETTINGS:
        return f"{path}: is it a setting that Ansible writes, or a key? Then add it to SETTINGS. What a tool writes goes to /var/lib/grumpylab"
    return ""


class OwnPathTests(unittest.TestCase):
    def test_the_specification_names_the_same_places(self):
        text = (ROOT / "docs/specifications/technical-specification.md").read_text()
        section = text.split("#### Our own files on a host\n")[1].split("\n#### ")[0]
        named = {path for row in re.findall(r"^\| (`/.*?) \|", section, re.M) for path in re.findall(r"`([^`]+)`", row)}
        self.assertEqual(named, {place.rstrip("/").replace("grumpylab-", "grumpylab-<tool>").replace("sbin/grumpylab-<tool>", "sbin") for place in PLACES})

    def test_every_path_of_ours_is_in_its_place(self):
        found = {}
        # safe.directory: in CI's toolbox, root reads a checkout that another user owns.
        listed = subprocess.run(["git", "-c", f"safe.directory={ROOT}", "-C", str(ROOT), "ls-files", "--", *FOLDERS], capture_output=True, text=True, check=True)
        for name in listed.stdout.splitlines():
            path = ROOT / name
            if path.is_file() and not path.is_symlink():
                for match in OURS.findall(path.read_text(errors="replace")):
                    found.setdefault(match, name)
        self.assertGreater(len(found), 30)
        self.assertEqual([f"{name}: {why}" for path, name in sorted(found.items()) if (why := problem(path))], [])

    def test_a_path_of_another_kind_is_refused(self):
        for path in ("/opt/grumpylab/x", "/etc/grumpylab-new/x", "/var/log/grumpylab/x", "/usr/local/share/grumpylab/x", "/usr/local/bin/grumpylab-x", "/srv/grumpylab"):
            self.assertIn("none of the places", problem(path), path)
            self.assertEqual(OURS.findall(f"dest: {path}\n"), [path])
        for path in ("/etc/grumpylab/last-run", "/etc/grumpylab/state.json"):
            self.assertIn("goes to /var/lib/grumpylab", problem(path), path)
        for path in ("/etc/grumpylab", "/var/lib/grumpylab/state.json", "/run/grumpylab-x/y", "/etc/grumpylab/sandbox-idle.json."):
            self.assertEqual(problem(path), "", path)
        for path in ("/etc/sudoers.d/90-grumpylab-agent-rw", "/workspace/grumpylab", "{{ x }}/etc/grumpylab/y"):
            self.assertEqual(OURS.findall(path), [], path)


if __name__ == "__main__":
    unittest.main()
