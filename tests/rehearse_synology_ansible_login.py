#!/usr/bin/env python3
"""Runs scripts/synology-ansible-login in a container that plays a Synology NAS. By hand, where Podman is:

    python3 tests/rehearse_synology_ansible_login.py
    REHEARSAL_BASE=<an image with another sudo> python3 tests/rehearse_synology_ansible_login.py

sudo and the SSH server are real, so the login is really tried. DSM's own programs are stand-ins, written after what
people report of the real ones: an account's shell comes with the administrators' group, a home is open for everybody,
--memberadd ends with 1 although it worked. What the real ones do beyond that, only a real NAS shows.
"""
import os
from pathlib import Path
import pty
import select
import subprocess
import sys
import tempfile
import time
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/synology-ansible-login"
IMAGE, NAME = "localhost/synology-login-rehearsal", "synology-login-rehearsal"
# Another base brings another sudo. DSM 7.4 has 1.9.5p2, as Debian 11 had (its packages: snapshot.debian.org).
BASE = os.environ.get("REHEARSAL_BASE", "docker.io/library/debian:trixie-slim")
CONTAINERFILE = f"FROM {BASE}\n" + """\
RUN apt-get update -q && apt-get install -y -q --no-install-recommends openssh-server openssh-client sudo jq diffutils gawk >/dev/null
RUN mkdir -p /run/sshd /usr/syno/sbin /usr/syno/bin /volume1/homes /volume1/@fake_home_link /var/services /etc.defaults \\
      /var/packages/Python3.9/target/usr/bin \\
 && ln -s /volume1/homes /var/services/homes \\
 && printf 'majorversion="7"\\nproductversion="7.4.1"\\nbuildnumber="90080"\\nsmallfixnumber="2"\\n' > /etc.defaults/VERSION \\
 && printf 'package="Python3.9"\\nversion="3.9.22-0015"\\nmaintainer="Python Software Foundation"\\ndistributor="Synology Inc."\\n' > /var/packages/Python3.9/INFO \\
 && printf '#!/bin/sh\\necho Python 3.9.14\\n' > /var/packages/Python3.9/target/usr/bin/python3.9 \\
 && chmod 755 /var/packages/Python3.9/target/usr/bin/python3.9 \\
 && groupadd -g 1101 administrators && useradd -u 1024 -G administrators -s /bin/sh admin && useradd -u 1026 -G administrators -s /bin/sh anna \\
 && useradd -u 1027 -s /usr/sbin/nologin ben \\
 && printf 'Defaults syslog=authpriv\\nroot ALL=(ALL) ALL\\n%administrators ALL=(ALL) ALL\\n#includedir /etc/sudoers.d\\n' > /etc/sudoers && rm -f /etc/sudoers.d/README \\
 && mv /usr/sbin/visudo /usr/sbin/visudo.real
COPY synouser synogroup /usr/syno/sbin/
COPY synowebapi /usr/syno/bin/
RUN chmod 755 /usr/syno/sbin/synouser /usr/syno/sbin/synogroup /usr/syno/bin/synowebapi && ssh-keygen -A >/dev/null
# DSM has no getent, so the script may not find one either. Only the stand-ins know where it is.
RUN mv /usr/bin/getent /usr/lib/getent-of-the-stand-ins
CMD ["/usr/sbin/sshd", "-D", "-e"]
"""
SYNOUSER = r"""#!/bin/bash
echo "synouser $1 $2" >> /run/calls
case "$1" in
  --help) echo "--add [username pwd \"full name\" expired{0|1} mail privilege]"; echo "--get username"; echo "--del username1 username2 ..." ;;
  --add) [ ! -e /run/no-add ] || exit 1
    [ $# = 7 ] || exit 1
    full="$4"; [ ! -e /run/no-name ] || full=""
    useradd -M -N -d "/var/services/homes/$2" -c "$full" -s /usr/sbin/nologin "$2" && echo "$2:$3" | chpasswd
    mkdir -p "/var/services/homes/$2" && chown "$2" "/var/services/homes/$2" && chmod 777 "/var/services/homes/$2" ;;
  --get) line="$([ "$2" = "$(cat /run/in-a-directory 2>/dev/null)" ] && echo "$2:x:2000001:1:From a directory::/bin/sh" || /usr/lib/getent-of-the-stand-ins passwd "$2")" || { echo "SynoErr=[user_db_get.c]"; exit 1; }
    IFS=: read -r name _ uid _ full _ shell <<< "$line"
    printf 'User Name   : [%s]\nUser uid    : [%s]\nFullname    : [%s]\nUser Shell  : [%s]\n' "$name" "$uid" "$full" "$shell"
    [ ! -e /run/wordy ] || seq 1 200000 ;;  # a reader that stops early ends this with an error
  --del) [ ! -e /run/slow-del ] || sleep 4; userdel "$2" 2>/dev/null; [ -e /run/homes-stay ] || rm -rf "/var/services/homes/$2" ;;
esac
"""
SYNOGROUP = r"""#!/bin/bash
echo "synogroup $*" >> /run/calls
case "$1" in
  --help) echo "--member groupname [username1 username2 ...]"; [ -e /run/old ] || echo "--memberadd groupname username1 ..." ;;
  --get) echo "Group Name: [$2]"; echo "Group Members:"; n=0; for one in $(/usr/lib/getent-of-the-stand-ins group "$2" | cut -d: -f4 | tr , ' '); do echo "$n:[$one]"; n=$((n + 1)); done ;;
  --memberadd) [ ! -e /run/no-member ] || exit 0
    [ ! -e /run/slow ] || sleep 20
    [ ! -e /run/loses-anna ] || gpasswd -d anna "$2" >/dev/null
    usermod -aG "$2" "$3" && usermod -s /bin/sh "$3"; exit 1 ;;
  --member) echo "the list was replaced" >> /run/calls ;;
esac
"""
SYNOWEBAPI = """#!/bin/sh
echo '{"success": true, "data": {"certificates": [{"desc": "", "is_default": true, "valid_till": "Jan 1 00:00:00 2039 GMT", "subject": {"common_name": "synology.com"}, "services": [{"display_name": "DSM Desktop Service"}], "secret": "never shown"}]}}'
"""


def podman(*arguments, ok=True, **options):
    done = subprocess.run(["podman", *arguments], capture_output=True, text=True, **options)
    if ok and done.returncode:
        raise AssertionError(f"podman {arguments[:3]}: {done.stdout}{done.stderr}")
    return done


class Rehearsal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as folder:
            for name, text in (("Containerfile", CONTAINERFILE), ("synouser", SYNOUSER), ("synogroup", SYNOGROUP), ("synowebapi", SYNOWEBAPI)):
                Path(folder, name).write_text(text)
            podman("build", "--quiet", "--tag", IMAGE, folder)

    def setUp(self):
        podman("rm", "--force", "--time", "0", NAME, ok=False)
        podman("run", "--detach", "--name", NAME, "--volume", f"{SCRIPT}:/script:ro,z", IMAGE)
        self.addCleanup(podman, "rm", "--force", "--time", "0", NAME, ok=False)
        self.inside("ssh-keygen -q -t ed25519 -N '' -f /root/key; ssh-keygen -q -t ed25519 -N '' -f /root/other")
        self.key = self.inside("cat /root/key.pub")
        self.before = self.state()

    def inside(self, command, ok=True):
        return podman("exec", NAME, "bash", "-c", command, ok=ok).stdout.strip()

    def state(self):
        """Every account, group, home and sudo file; a new account's leftovers in the subordinate numbers don't count."""
        return self.inside("cat /etc/passwd /etc/shadow /etc/group; cat /etc/sudoers; find /etc/sudoers.d /volume1 -printf '%p %U %G %m %l\n' | sort; cat /etc/sudoers.d/* 2>/dev/null; md5sum /etc/ssh/sshd_config")

    def new_password(self):
        """As the operator does it in Control Panel."""
        self.inside("echo deploy:$(head -c 30 /dev/urandom | base64) | chpasswd")

    def script(self, mode, *more, answer="deploy", stop_after=(), passwords=("new",)):
        """In a terminal, as a person has it. `passwords` is what they do at each question for a new one: "new" sets one and
        says done, "old" says done without it, anything else is typed. A Ctrl-C comes after each text of `stop_after`."""
        stop_after, passwords = list(stop_after), list(passwords)
        arguments = [mode, "--login", "deploy", *more]
        ours, theirs = pty.openpty()
        run = subprocess.Popen(["podman", "exec", "--interactive", "--tty", NAME, "bash", "/script", *arguments], stdin=theirs, stdout=theirs, stderr=theirs)
        os.close(theirs)
        said, asked = b"", False
        while True:
            if not select.select([ours], [], [], 60)[0]:
                run.kill()
                raise AssertionError(f"it hangs after: {said.decode()}")
            try:
                part = os.read(ours, 4096)
            except OSError:  # the other end is closed
                break
            if not part:
                break
            said += part
            if not asked and b"to go on: " in said:
                os.write(ours, f"{answer}\n".encode())
                asked = True
            if said.endswith(b"takes the account away): ") and passwords:
                step = passwords.pop(0)
                if step == "new":
                    self.new_password()
                os.write(ours, f"{'done' if step in ('new', 'old') else step}\n".encode())
            if stop_after and stop_after[0] in said:
                os.write(ours, b"\x03")  # Ctrl-C
                stop_after.pop(0)
        os.close(ours)
        return run.wait(timeout=60), said.decode().replace("\r", "")

    def run_it(self, *more, **options):
        return self.script("run", "--from", "127.0.0.1", "--key", self.key, *more, **options)

    def login(self, key="key", source="127.0.0.1", command="sudo -n id -u"):
        return self.inside(f"ssh -i /root/{key} -b {source} -o IdentitiesOnly=yes -o BatchMode=yes -o LogLevel=ERROR -o StrictHostKeyChecking=accept-new deploy@127.0.0.1 '{command}' 2>&1", ok=False)

    def test_look_changes_nothing(self):
        code, said = self.script("look", "--from", "127.0.0.1")
        self.assertEqual(code, 0, said)
        for text in ("DSM 7.4.1, build 90080, Update 2", "administrators: admin anna", "deploy isn't there yet", "Python 3.9.14", "version 3.9.22-0015, developer (maintainer) 'Python Software Foundation', publisher (distributor) 'Synology Inc.'", "for synology.com, until Jan 1 00:00:00 2039 GMT, the default; used by: DSM Desktop Service",
                     "Everything is as expected; nothing was changed."):
            self.assertIn(text, said)
        self.assertNotIn("never shown", said)
        self.assertEqual(self.state(), self.before)
        # And over SSH: from which address the session comes, for --from.
        self.inside("mkdir -p -m 700 /root/.ssh; cp /root/key.pub /root/.ssh/authorized_keys")
        said = self.inside("ssh -i /root/key -b 127.0.0.7 -o BatchMode=yes -o LogLevel=ERROR -o StrictHostKeyChecking=accept-new root@127.0.0.1 bash /script look --login deploy")
        self.assertIn("this session comes from: 127.0.0.7 ", said)

    def test_run_then_again_then_back(self):
        code, said = self.run_it()
        self.assertEqual(code, 0, said)
        self.assertIn("the same processes as before", said)
        self.assertEqual(self.login(), "0")
        self.assertIn("Permission denied", self.login(key="other"))
        self.assertIn("Permission denied", self.login(source="127.0.0.9"))
        self.assertEqual(self.inside("id -nG anna; id -nG admin; grep ^administrators: /etc/group | cut -d: -f4"), "anna administrators\nadmin administrators\nadmin,anna,deploy")
        self.assertNotIn("the list was replaced", self.inside("cat /run/calls"))
        complete = self.state()
        code, said = self.run_it()
        self.assertEqual((code, self.state()), (0, complete), said)
        self.assertIn("complete already", said)
        code, said = self.script("back")
        self.assertEqual((code, self.state()), (0, self.before), said)
        code, said = self.script("back")
        self.assertIn("nothing of this script", said)

    def test_no_rights_before_a_new_password(self):
        """The first one can be read from the process list, so nothing hangs on it."""
        code, said = self.run_it(passwords=["old", "old", "no"])
        self.assertEqual((code, self.state()), (1, self.before), said)
        self.assertEqual(said.count("The password is still the first one."), 2)
        self.assertIn("no new password was set", said)
        self.assertNotIn("is an administrator", said)
        self.assertNotIn("the key is in place", said)
        self.assertNotIn("aB3-", said + self.inside("cat /run/calls; ls -R /tmp /root"))
        code, said = self.run_it(passwords=["old", "new"])
        self.assertEqual((code, self.login()), (0, "0"), said)
        self.assertLess(said.index("the password is a new one"), said.index("is an administrator"))

    def test_a_run_that_was_killed_before_the_password_asks_for_a_new_one(self):
        self.inside("useradd -M -N -u 1050 -d /var/services/homes/deploy -c 'Ansible login by grumpyLab' -s /usr/sbin/nologin deploy; echo deploy:first | chpasswd; mkdir -m 777 /volume1/homes/deploy; chown deploy /volume1/homes/deploy")
        code, said = self.run_it()
        self.assertEqual((code, self.login()), (0, "0"), said)
        self.assertIn("NOW IN DSM", said)

    def test_after_an_update_took_the_sudo_line(self):
        self.run_it()
        complete = self.state()
        self.inside("rm /etc/sudoers.d/grumpylab-deploy")
        self.assertNotEqual(self.login(), "0")
        code, said = self.run_it()
        self.assertEqual((code, self.state(), self.login()), (0, complete, "0"), said)

    def test_what_is_not_as_expected_stops_it(self):
        for change, text in (
                ("useradd -u 1050 deploy", "an account deploy already (number 1050)"),
                ("groupadd deploy", "a group with the name deploy"),
                ("mkdir /volume1/homes/deploy", "is there already"),
                ("sed -i 's/7.4.1/7.5/' /etc.defaults/VERSION", "DSM is '7.5'"),
                ("echo deploy > /run/in-a-directory", "an account deploy already (from a directory)"),
                ("echo 'deploy ALL=(ALL) ALL' > /etc/sudoers.d/mine", "a line for deploy already"),
                ("sed -i /includedir/d /etc/sudoers", "doesn't read /etc/sudoers.d"),
                ("rm -r /var/packages/Python3.9", "Package Center"),
                ("sed -i 's/^distributor=.*/distributor=\"Somebody\"/' /var/packages/Python3.9/INFO", "is 'Somebody', and not Synology"),
                ("sed -i /^distributor=/d /var/packages/Python3.9/INFO", "is 'not named', and not Synology"),
                ("sed -i 's/^distributor=.*/distributor=\"Not Synology Inc.\"/; s/^maintainer=.*/maintainer=\"Synology Inc.\"/' /var/packages/Python3.9/INFO", "is 'Not Synology Inc.', and not Synology"),
                ("rm /var/packages/Python3.9/INFO", "is 'not named', and not Synology"),
                ("ln -sfn /volume1/@fake_home_link /var/services/homes", "no homes"),
                ("touch /run/old", "doesn't know --memberadd"),
                ("echo 'PubkeyAuthentication no' >> /etc/ssh/sshd_config", "takes no keys"),
                ("echo 'AllowUsers anna' >> /etc/ssh/sshd_config", "a list of who may log in")):
            with self.subTest(change=change):
                self.setUp()
                self.inside(change)
                before = self.state()
                code, said = self.run_it()
                self.assertEqual((code, self.state()), (1, before), said)
                self.assertIn(text, said)
                self.assertIn("nothing was changed", said)

    def test_a_no_changes_nothing(self):
        code, said = self.run_it(answer="yes")
        self.assertEqual((code, self.state()), (1, self.before), said)

    def test_a_step_that_fails_takes_all_of_it_back(self):
        for change, text in (
                ("touch /run/no-add", "didn't make the account"),
                ("touch /run/no-member", "exactly one member more"),
                ("touch /run/no-name", "but without the full name"),
                ("echo '%administrators ALL=(ALL) ALL' > /etc/sudoers.d/zz-later", "in spite of the line"),
                ("mv /usr/sbin/visudo.real /usr/sbin/visudo; printf '#!/bin/sh\\nexit 1\\n' > /usr/sbin/visudo; chmod 755 /usr/sbin/visudo", "visudo refuses")):
            with self.subTest(change=change):
                self.setUp()
                self.inside(change, ok=False)
                before = self.state()
                code, said = self.run_it()
                self.assertEqual((code, self.state()), (1, before), said)
                self.assertIn(text, said)

    def test_ctrl_c_takes_it_back(self):
        self.inside("touch /run/slow")
        code, said = self.run_it(stop_after=[b"the key is in place"])
        self.assertEqual((code, self.state()), (1, self.before), said)
        self.assertIn("it was interrupted", said)

    def test_a_second_ctrl_c_does_not_stop_the_cleaning(self):
        self.inside("touch /run/slow /run/slow-del")
        code, said = self.run_it(stop_after=[b"the key is in place", b"What this run made goes again"])
        self.assertEqual((code, self.state()), (1, self.before), said)
        self.inside("rm /run/slow")
        self.assertEqual(self.run_it()[0], 0)
        code, said = self.script("back", stop_after=[b"removed the sudo line"])
        self.assertEqual((code, self.state()), (0, self.before), said)

    def test_a_line_that_a_killed_run_left_beside_its_place(self):
        self.inside("echo 'deploy ALL=(ALL) NOPASSWD: ALL' > /etc/sudoers.d/.grumpylab-deploy.new")
        code, said = self.run_it()
        self.assertEqual((code, self.login()), (0, "0"), said)
        self.assertEqual(self.inside("ls -A /etc/sudoers.d"), "grumpylab-deploy")
        self.inside("mv /etc/sudoers.d/grumpylab-deploy /etc/sudoers.d/.grumpylab-deploy.new")
        self.assertEqual(self.script("back")[0], 0)
        self.assertEqual(self.state(), self.before)

    def test_a_line_that_fails_goes_also_when_the_account_was_there_before(self):
        self.run_it()
        self.inside("rm /etc/sudoers.d/grumpylab-deploy; echo '%administrators ALL=(ALL) ALL' > /etc/sudoers.d/zz-later")
        before = self.state()
        code, said = self.run_it()
        self.assertEqual((code, self.state()), (1, before), said)
        self.assertIn("The account was there before this run, so it stays", said)

    def test_a_sudo_that_only_complains_counts_as_refusing(self):
        self.inside("mv /usr/bin/sudo /usr/bin/sudo.real; printf '#!/bin/bash\\n[ ! -e /etc/sudoers.d/grumpylab-deploy ] || echo \"grumpylab-deploy:1: syntax error\" >&2\\nexec /usr/bin/sudo.real \"$@\"\\n' > /usr/bin/sudo; chmod 755 /usr/bin/sudo")
        code, said = self.run_it()
        self.assertEqual((code, self.state()), (1, self.before), said)
        self.assertIn("sudo doesn't like the new line: grumpylab-deploy:1: syntax error", said)

    def test_programs_that_say_much(self):
        self.inside("touch /run/wordy")
        code, said = self.run_it()
        self.assertEqual((code, self.login()), (0, "0"), said)
        code, said = self.script("back")
        self.assertEqual((code, self.state()), (0, self.before), said)

    def test_what_somebody_changed_by_hand_is_named(self):
        self.run_it()
        self.inside("echo 'ssh-ed25519 AAAAsomebodys anna@desk' >> /volume1/homes/deploy/.ssh/authorized_keys")
        before = self.state()
        code, said = self.run_it()
        self.assertEqual((code, self.state()), (1, before), said)
        self.assertIn("keys that this script didn't write", said)
        self.inside("echo 'anna ALL=(ALL) NOPASSWD: ALL' >> /etc/sudoers.d/grumpylab-deploy")
        before = self.state()
        for mode in (self.run_it, lambda: self.script("back")):
            code, said = mode()
            self.assertEqual((code, self.state()), (1, before), said)
        self.assertIn("has more in it than this script's line", said)
        self.inside("sed -i /anna/d /etc/sudoers.d/grumpylab-deploy")
        code, said = self.script("back")
        self.assertEqual((code, self.state()), (0, self.before), said)
        self.assertIn("These keys were added by somebody else. They go with the account:\n  anna@desk", said)

    def test_another_address_replaces_our_own_line(self):
        self.run_it()
        code, said = self.script("run", "--from", "127.0.0.1,127.0.0.9", "--key", self.key)
        self.assertEqual((code, self.login(source="127.0.0.9")), (0, "0"), said)

    def test_two_windows(self):
        """One hangs in the wait. Whoever comes from another window is refused, until that one has ended and cleaned up."""
        first = subprocess.Popen(["podman", "exec", NAME, "bash", "-c", "(sleep 3; echo deploy; sleep 300) | script -qc \"bash /script run --login deploy --from 127.0.0.1 --key '" + self.key + "'\" /dev/null"],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        said = ""
        while "takes the account away" not in said:
            part = first.stdout.read(1)
            self.assertTrue(part, said)
            said += part
        number = self.inside("cat /run/grumpylab-synology-login").split()[0]
        waiting = self.state()
        for mode in (self.run_it, lambda: self.script("back")):
            code, answer = mode()
            self.assertEqual((code, self.state()), (1, waiting), answer)
            self.assertIn(f"another run is at work, process {number}", answer)
        self.assertEqual(self.script("look", "--from", "127.0.0.1")[0], 0)  # it only looks
        self.inside(f"kill {number}")
        for _ in range(50):
            if self.inside("ls /run/grumpylab-synology-login 2>/dev/null", ok=False) == "":
                break
            time.sleep(0.2)
        self.assertEqual(self.state(), self.before)
        code, answer = self.run_it()
        self.assertEqual((code, self.login()), (0, "0"), answer)
        first.kill()
        first.communicate()

    def test_a_note_that_a_killed_run_left_does_not_block(self):
        """Its number may belong to nobody, or to another process by now: here to the container's first one."""
        for note in ("999999 1", "1 1", "", "nonsense"):
            with self.subTest(note=note):
                self.setUp()
                self.inside(f"echo '{note}' > /run/grumpylab-synology-login")
                code, said = self.run_it()
                self.assertEqual((code, self.login()), (0, "0"), said)
                self.assertEqual(self.inside("ls /run | grep grumpylab", ok=False), "")
                self.inside(f"echo '{note}' > /run/grumpylab-synology-login")
                self.assertEqual((self.script("back")[0], self.state()), (0, self.before))
        self.run_it(answer="no")
        self.assertEqual(self.inside("ls /run | grep grumpylab", ok=False), "")

    def test_a_keys_comment_does_not_matter(self):
        kind, body = self.key.split()[:2]
        for comment in (" ansible of the lab, made 2026", ""):
            code, said = self.script("run", "--from", "127.0.0.1", "--key", f"{kind} {body}{comment}")
            self.assertEqual((code, self.login()), (0, "0"), said)

    def test_a_lost_administrator_is_named(self):
        self.inside("touch /run/loses-anna")
        code, said = self.run_it()
        self.assertEqual(code, 1)
        self.assertIn("ADMINISTRATORS ARE MISSING NOW. Before: admin anna. Now: admin deploy", said)
        self.assertEqual(self.inside("id deploy 2>&1", ok=False), "id: 'deploy': no such user")

    def test_with_visudo(self):
        self.inside("mv /usr/sbin/visudo.real /usr/sbin/visudo")
        code, said = self.run_it()
        self.assertEqual((code, self.login()), (0, "0"), said)

    def test_a_sudo_that_refuses_the_new_file_loses_it_at_once(self):
        """As if the line were wrong for this NAS's sudo: it works again right afterwards."""
        self.inside("mv /usr/bin/sudo /usr/bin/sudo.real; printf '#!/bin/bash\\n[ ! -e /etc/sudoers.d/grumpylab-deploy ] || exit 1\\nexec /usr/bin/sudo.real \"$@\"\\n' > /usr/bin/sudo; chmod 755 /usr/bin/sudo")
        code, said = self.run_it()
        self.assertEqual((code, self.state()), (1, self.before), said)
        self.assertIn("the new sudo line is out again", said)

    def test_a_home_with_something_in_it_stays(self):
        self.run_it()
        self.inside("touch /run/homes-stay /volume1/homes/deploy/notes")
        code, said = self.script("back")
        self.assertEqual(code, 0, said)
        self.assertIn("isn't empty and stays", said)
        self.assertEqual(self.inside("ls -A /volume1/homes/deploy"), "notes")

    def test_back_leaves_an_account_of_somebody_else(self):
        self.inside("useradd -u 1050 deploy; echo 'deploy ALL=(ALL) NOPASSWD: ALL' > /etc/sudoers.d/grumpylab-deploy")
        before = self.state()
        code, said = self.script("back")
        self.assertEqual((code, self.state()), (1, before), said)

    def test_wrong_arguments(self):
        for more in (["--from", "192.0.2.0/24"], ["--from", "192.0.2.1 "], ["--key", "-----BEGIN"], ["--key", f'command="x" {self.key}'], ["--key", self.key + "\nssh-ed25519 x"], ["--dsm"]):
            code, said = self.run_it(*more)
            self.assertIn(code, (1, 2), said)
        self.assertEqual(self.state(), self.before)


if __name__ == "__main__":
    sys.exit(unittest.main(verbosity=2))
