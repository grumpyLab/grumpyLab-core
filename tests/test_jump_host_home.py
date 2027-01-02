"""The jump host script keeps the agents' keys out of their reach (config-private#336, #378).

scripts/bootstrap-agent-jump-host.sh runs as root. The agent account owns its home,
so root never writes through it, and a symlink there stops the run. The keys and
their sources go to a root-owned file that sshd reads for that account alone,
through a drop-in checked with `sshd -t` before the reload. The script's functions
are sourced and run in a scratch folder as the current user: `as_agent`, `chown`,
`sshd` and `systemctl` are replaced, since the real ones need root.
"""

import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/bootstrap-agent-jump-host.sh"
INCLUDE = "Include /etc/ssh/sshd_config.d/*.conf\n"


class JumpHostTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.tmp)], check=False)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.elsewhere = self.tmp / "elsewhere"
        self.elsewhere.mkdir()
        (self.elsewhere / "authorized_keys").write_text("root's own\n")
        self.keys = self.tmp / "authorized_keys.d"
        self.dropins = self.tmp / "sshd_config.d"
        self.dropins.mkdir()
        self.dropin = self.dropins / "10-grumpylab-agent-agent-ro.conf"
        self.sshd_config = self.tmp / "sshd_config"
        self.sshd_config.write_text(INCLUDE)
        self.log = self.tmp / "calls.log"

    def run_script(self, body: str, uid: int | None = None, dry_run: int = 0, sshd_ok: bool = True,
                   home: Path | None = None) -> subprocess.CompletedProcess:
        uid = os.getuid() if uid is None else uid
        log = shlex.quote(str(self.log))
        program = f"""
set -euo pipefail
source {shlex.quote(str(SCRIPT))}
as_agent() {{ "$@"; }}
chown() {{ :; }}
sshd() {{ echo "sshd $*" >> {log}; {'true' if sshd_ok else 'false'}; }}
systemctl() {{ echo "systemctl $*" >> {log}; }}
usermod() {{ echo "usermod $*" >> {log}; }}
files_passwd() {{ echo "agent-ro:x:{uid}:{os.getgid()}::{home or self.home}:/bin/bash"; }}
HOME_DIR={shlex.quote(str(home or self.home))}
AGENT_USER=agent-ro AGENT_UID={uid} AGENT_GID={os.getgid()} DRY_RUN={dry_run}
ROOT_KEYS_DIR={shlex.quote(str(self.keys))}
SSHD_CONFIG={shlex.quote(str(self.sshd_config))}
SSHD_DROPIN={shlex.quote(str(self.dropin))}
{body}
"""
        return subprocess.run(["bash", "-c", program], capture_output=True, text=True, check=False)

    def calls(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []


class AgentHomeTests(JumpHostTestCase):
    def test_a_symlinked_ssh_folder_stops_the_run_and_changes_nothing(self):
        (self.home / ".ssh").symlink_to(self.elsewhere)
        result = self.run_script('check_agent_home; install_root_keys "key"')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(".ssh is a symlink; nothing was changed", result.stderr)
        self.assertEqual((self.elsewhere / "authorized_keys").read_text(), "root's own\n")
        self.assertFalse(self.keys.exists())

    def test_a_symlinked_home_stops_the_run(self):
        link = self.tmp / "linked-home"
        link.symlink_to(self.elsewhere)
        result = self.run_script("check_agent_home", home=link)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("linked-home is a symlink", result.stderr)

    def test_a_folder_of_another_owner_stops_the_run(self):
        (self.home / ".ssh").mkdir()
        result = self.run_script("check_agent_home", uid=os.getuid() + 4242)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("is not owned by UID", result.stderr)

    def test_a_file_where_the_folder_belongs_stops_the_run(self):
        (self.home / ".ssh").write_text("not a folder\n")
        result = self.run_script("check_agent_home")
        self.assertIn(".ssh is not a directory", result.stderr)


class RootOwnedKeyTests(JumpHostTestCase):
    def test_the_keys_go_to_a_root_file_and_sshd_reads_it_for_the_account_alone(self):
        result = self.run_script('install_root_keys "from=\\"192.0.2.10/32\\" ssh-ed25519 AAAA agent-ro"')
        self.assertEqual(result.returncode, 0, result.stderr)
        keys = self.keys / "agent-ro"
        self.assertEqual(keys.read_text(), 'from="192.0.2.10/32" ssh-ed25519 AAAA agent-ro\n')
        self.assertEqual(keys.stat().st_mode & 0o777, 0o644)
        self.assertEqual(self.keys.stat().st_mode & 0o777, 0o755)
        dropin = self.dropin.read_text()
        self.assertIn("Match User agent-ro\n", dropin)
        self.assertIn(f"AuthorizedKeysFile {self.keys}/%u\n", dropin)
        self.assertEqual(self.calls(), ["sshd -t", "systemctl reload ssh"])
        self.assertFalse((self.home / ".ssh").exists())

    def test_an_old_key_file_in_the_home_stays_untouched(self):
        (self.home / ".ssh").mkdir(mode=0o700)
        (self.home / ".ssh/authorized_keys").write_text("old\n")
        result = self.run_script('check_agent_home; install_root_keys "new"')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.home / ".ssh/authorized_keys").read_text(), "old\n")

    def test_a_refused_configuration_leaves_sshd_as_it_was(self):
        result = self.run_script('install_root_keys "new"', sshd_ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("sshd -t refused the configuration", result.stderr)
        self.assertFalse(self.dropin.exists())
        self.assertNotIn("systemctl reload ssh", self.calls())

    def test_a_refused_change_restores_the_previous_drop_in(self):
        self.dropin.write_text("# the working one\n")
        result = self.run_script('install_root_keys "new"', sshd_ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.dropin.read_text(), "# the working one\n")

    def test_without_the_drop_in_folder_included_nothing_changes(self):
        self.sshd_config.write_text("PermitRootLogin no\n")
        result = self.run_script('install_root_keys "new"')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not include /etc/ssh/sshd_config.d/*.conf", result.stderr)
        self.assertFalse(self.keys.exists())
        self.assertFalse(self.dropin.exists())

    def test_a_symlinked_key_folder_stops_the_run(self):
        self.keys.symlink_to(self.elsewhere)
        result = self.run_script('install_root_keys "new"')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("authorized_keys.d is a symlink", result.stderr)
        self.assertEqual((self.elsewhere / "authorized_keys").read_text(), "root's own\n")

    def test_a_dry_run_writes_nothing(self):
        result = self.run_script('install_root_keys "new"', dry_run=1)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("[dry-run] write", result.stdout)
        self.assertFalse(self.dropin.exists())
        self.assertFalse((self.keys / "agent-ro").exists())
        self.assertEqual(self.calls(), [])


class LogGroupTests(JumpHostTestCase):
    def test_only_agent_ro_joins_the_log_groups_that_the_host_has(self):
        for role, calls in (("rw", []), ("ro", ["usermod --append --groups adm agent-ro"])):
            self.run_script(f'files_group() {{ [[ "$1" != adm ]] || echo adm:x:4:; }}; AGENT_ROLE={role}; add_log_groups')
            self.assertEqual(self.calls(), calls)


class DisableTests(JumpHostTestCase):
    def test_disabling_locks_the_account_and_removes_its_keys(self):
        self.keys.mkdir()
        (self.keys / "agent-ro").write_text("key\n")
        self.dropin.write_text("# drop-in\n")
        (self.home / ".ssh").mkdir(mode=0o700)
        (self.home / ".ssh/authorized_keys").write_text("old\n")
        result = self.run_script("disable_account")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls(), ["usermod --expiredate 1 --shell /usr/sbin/nologin agent-ro"])
        self.assertFalse((self.keys / "agent-ro").exists())
        self.assertFalse((self.home / ".ssh/authorized_keys").exists())
        # The drop-in stays, so an old file in the home is not read again.
        self.assertTrue(self.dropin.exists())

    def test_a_symlinked_ssh_folder_cannot_stop_the_disabling(self):
        self.keys.mkdir()
        (self.keys / "agent-ro").write_text("key\n")
        (self.home / ".ssh").symlink_to(self.elsewhere)
        result = self.run_script("disable_account")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls(), ["usermod --expiredate 1 --shell /usr/sbin/nologin agent-ro"])
        self.assertFalse((self.keys / "agent-ro").exists())
        self.assertIn("was left in place", result.stderr)
        self.assertEqual((self.elsewhere / "authorized_keys").read_text(), "root's own\n")


class PipedRunTests(unittest.TestCase):
    """The whole script over `bash -s`, as the runbook runs it over ssh. A preview (--dry-run) with stand-ins; nothing is written."""

    NAME = "bootstrap-agent-jump-host.sh"

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.tmp / "bin").mkdir()
        for name in ("sshd", "systemctl", "visudo", "getent"):
            (self.tmp / "bin" / name).write_text("#!/bin/sh\nexit 0\n")
            (self.tmp / "bin" / name).chmod(0o755)
        (self.tmp / "sshd_config").write_text(INCLUDE)
        (self.tmp / "homes").mkdir()
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "test", "-f", str(self.tmp / "key")], check=True)

    def piped(self, *arguments: str) -> subprocess.CompletedProcess:
        text = SCRIPT.read_text()
        # It asks for root and reads the machine's own sshd_config; a preview changes nothing, so the test needs neither.
        for old, new in (("[[ $EUID -eq 0 ]]", "[[ 0 -eq 0 ]]"), ('SSHD_CONFIG="/etc/ssh/sshd_config"', f'SSHD_CONFIG="{self.tmp}/sshd_config"')):
            self.assertEqual(text.count(old), 1)
            text = text.replace(old, new)
        return subprocess.run(["bash", "-s", "--", *arguments], input=text, capture_output=True, text=True, check=False, cwd=self.tmp,
                              env={**os.environ, "PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}"})

    def setup_run(self) -> subprocess.CompletedProcess:
        return self.piped("--role", "rw", "--user", "agent-test", "--uid", "70999", "--skip-ldap-check", "--pubkey", str(self.tmp / "key.pub"),
                          "--source", "192.0.2.10/32", "--home-base", str(self.tmp / "homes"), "--sudo-hours", "1", "--dry-run")

    def test_it_runs_to_its_summary_and_writes_nothing(self):
        result = self.setup_run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"[{self.NAME}] Summary", result.stdout)
        self.assertEqual(list((self.tmp / "homes").iterdir()), [])

    def test_messages_commands_and_files_carry_its_own_name(self):
        result = self.setup_run()
        said = result.stdout + result.stderr
        self.assertNotRegex(said, r"\[bash\]|sudo bash|grumpyLab bash")
        for option in ("--revoke-sudo", "--disable"):
            self.assertRegex(result.stdout, rf"run this script again, the way you ran it now, with:\n(.*\n)?.*:  +--role rw {option} --user agent-test\n")
        # After a piped run the script isn't on the host, so no line may offer it as a command there.
        self.assertNotIn(f"sudo {self.NAME}", said)
        # The key file, sshd's drop-in, the timer's two units and the sudo grant.
        self.assertEqual(result.stdout.count(f"# Managed by grumpyLab {self.NAME}"), 5, result.stdout)
        self.assertIn(f"Usage: {self.NAME} --role", self.piped("--help").stdout)
        refused = self.piped("--nonsense")
        self.assertEqual(refused.returncode, 1)
        self.assertIn(f"[{self.NAME}] ERROR: unknown option: --nonsense", refused.stderr)

    def test_run_as_a_file_it_says_the_same(self):
        result = subprocess.run(["bash", str(SCRIPT), "--help"], capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout, self.piped("--help").stdout)


class ScriptTextTests(unittest.TestCase):
    def test_a_new_home_is_filled_by_root_before_the_account_owns_it(self):
        text = SCRIPT.read_text()
        order = ['run install -d -m 0700 -o root -g root "$HOME_DIR"', 'run cp -a /etc/skel/. "$HOME_DIR/"',
                 'run chown -R "$AGENT_UID:$AGENT_GID" "$HOME_DIR"']
        positions = [text.index(step) for step in order]
        self.assertEqual(positions, sorted(positions))

    def test_root_writes_nothing_in_the_home(self):
        text = SCRIPT.read_text()
        self.assertNotIn('put_file "$HOME_DIR/', text)
        self.assertNotIn("put_agent_file", text)
        self.assertIn('run as_agent rm -f "$HOME_DIR/.ssh/authorized_keys"', text)

    def test_the_key_path_is_the_agent_access_roles(self):
        # The same file as the agent_access role writes on every other host (config-private#340).
        self.assertIn('ROOT_KEYS_DIR="/etc/ssh/authorized_keys.d"', SCRIPT.read_text())


if __name__ == "__main__":
    unittest.main()
