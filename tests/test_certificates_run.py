# check-fast: slow (102 s)
"""scripts/certificates-run: the operator's certificate run, with stand-ins (grumpyLab-core#299).

The real script and real Git checkouts. The toolbox is a stand-in that answers as
make and the playbook do: it keeps a store and what each server serves in files, and
counts the requests. No CA, no DNS provider, no container and no host.
tests/test_certificates_bootstrap.py reads the real playbook's output with the same
functions, so that the stand-in's words can't drift from the real ones unnoticed.
"""

import fcntl
import os
from pathlib import Path
import pty
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/certificates-run"
REQUIREMENTS = "services/containers/bootstrap/podman-compose/requirements.txt"

# $LAB holds: store/<acme>/<name>, served/<name> (ours, temporary or none), requests, calls,
# and switches that make one thing go wrong.
TOOLBOX = r'''#!/usr/bin/env bash
# As in the real toolbox, a step goes on after Ctrl-C and after the window is closed.
trap '' INT HUP
if [[ "$1" == flock ]]; then exec python3 "$LAB/flock" "${@:2}" "$0"; fi
[[ "$1" != true ]] || exit 0
printf '%s\n' "$*" >> "$LAB/calls"
[[ ! -t 0 ]] || { echo "the toolbox got the terminal" >&2; exit 9; }
recap() { echo "localhost : ok=9 changed=$1 unreachable=0 failed=$2 skipped=0"; }
case "$1 $2" in
  "sh -c")
    [[ -e "$LAB/old-image" ]] && { echo "toolbox: warning: x runs an older image than y; run: make bootstrap-recreate" >&2; }
    echo "certbot 5.12.1"; cat "$GRUMPYLAB_CONFIG_DIR/core.ref"; exit ;;
  "python3 -c")
    printf 'dir-a-ldap\ndir-b-ldap\n'; exit ;;
  "make certificates-token-check")
    [[ -e "$LAB/no-token" ]] && { echo "Error loading operator environment: missing: CERT_GET_PUT_DNS_TOKEN" >&2; exit 2; }
    echo "The DNS token can be read."; exit ;;
  "make config-check") [[ ! -e "$LAB/bad-config" ]] || { echo "make: *** [config-check] Error 1"; exit 2; }; echo OK; exit ;;
  "make certificates-collection")
    echo "ansible-galaxy collection install --force -r \"${LAB_LIST:-/workspace/config/metadata/config/private/certificates-collection.yaml}\" -p x"
    echo "grumpylab.cert_get_put:0.1.0 was installed successfully"; exit ;;
  "make validate")
    [[ "$3" == SERVICE=identity ]] || exit 9
    tries="$(cat "$LAB/directory" 2>/dev/null || echo 0)"
    echo "TASK [Assert the servers hold the same changes] ****"
    if (( tries > 0 )); then
      echo $((tries - 1)) > "$LAB/directory"
      echo "fatal: [dir-b]: FAILED! =>"; echo "    msg: 'The servers differ: x'"; exit 2
    fi
    echo "ok: [dir-a]"; echo "ok: [dir-b]"; echo; echo "TASK [Assert the last backup is recent and private] ****"
    [[ ! -e "$LAB/no-backup" ]] || { echo "fatal: [dir-b]: FAILED! =>"; echo "    msg: No backup in the last 26 hours"; exit 2; }
    echo "ok: [dir-a]"; exit ;;
  "make certificates-check") echo "    msg: 'dir-a-ldap at /x: 89 days left (2027-03-22T00:00:00Z)'"; recap 0 0; exit ;;
  "make certificates-bootstrap") ;;
  *) echo "unexpected: $*" >&2; exit 9 ;;
esac
shift 2
CERTIFICATES_ONLY="" ANSIBLE_CHECK=""
for setting in "$@"; do export "$setting"; done
names="${CERTIFICATES_ONLY:-dir-a-ldap dir-b-ldap}"
due=""
if [[ $CERTIFICATES_ACME == production ]]; then
  for name in $names; do
    case "$(cat "$LAB/served/$name")" in
      ours) echo "    msg: '$name on ${name%-ldap}: not due'" ;;
      temporary) echo "    msg: '$name on ${name%-ldap}: the names changed'"; due="$due $name" ;;
      none) echo "    msg: '$name on ${name%-ldap}: there is no certificate yet'"; due="$due $name" ;;
      *) echo "    msg: '$name on ${name%-ldap}: PROBLEM: the installed certificate could not be read: x'"; recap 0 1; exit 2 ;;
    esac
  done
  [[ -n "$due" ]] || { echo "    msg: Nothing is due."; recap 0 0; exit; }
  echo "    msg: 'Due:$due'"
  names="$due"
fi
wanted=""
for name in $names; do [[ -e "$LAB/store/$CERTIFICATES_ACME/$name" ]] || wanted="$wanted $name"; done
[[ -n "$wanted" ]] || echo "    msg: Nothing is due."
echo "TASK [grumpylab.cert_get_put.get : Report that certbot failed] ****"; echo "skipping: [localhost]"
if [[ -n $ANSIBLE_CHECK ]]; then
  [[ -z "$wanted" ]] || echo "    msg: These certificates would be requested from the $CERTIFICATES_ACME environment."
  recap 1 0; exit
fi
[[ ! -e "$LAB/slow" ]] || sleep "$(cat "$LAB/slow")"
for ((i = 0; i < 600; i++)); do [[ -e "$LAB/held" ]] || break; sleep 0.1; done
for name in $wanted; do
  echo "$CERTIFICATES_ACME $name" >> "$LAB/requests"
  [[ ! -e "$LAB/dns-fails" ]] || { echo "    msg: '$name: certbot failed. Incorrect TXT record'"; recap 0 1; exit 2; }
  mkdir -p "$LAB/store/$CERTIFICATES_ACME"; touch "$LAB/store/$CERTIFICATES_ACME/$name"
done
if [[ $CERTIFICATES_ACME == production ]]; then
  [[ ! -e "$LAB/install-fails" ]] || { recap 1 1; exit 2; }
  for name in $names; do [[ -e "$LAB/not-served" ]] || echo ours > "$LAB/served/$name"; done
fi
[[ ! -e "$LAB/only-a-warning" ]] || echo "    msg: 'WARNING: dir-a-ldap: the request failed; the old certificate stays'"
recap 2 0
'''


# flock as the script uses it, on one file for all: macOS has none, and the tests run there too.
FLOCK = '''import fcntl, os, pathlib, subprocess, sys, time
words = sys.argv[1:]
wait, busy = 1e9, 1
while words[0].startswith("-"):
    option = words.pop(0)
    if option == "-n": wait = 0
    elif option == "-w": wait = float(words.pop(0))
    elif option == "-E": busy = int(words.pop(0))
    elif option != "-o": sys.exit("flock stand-in: " + option)
words.pop(0)
toolbox = words.pop() if words[-1].endswith("scripts/toolbox") else None
lab = pathlib.Path(__file__).parent
if wait == 0 and (lab / "slow-look").exists() and "certificates-bootstrap" in (lab / "calls").read_text():
    time.sleep(5)  # the look before a step, once the first one has run
lock = open(lab / "lock", "w")
end = time.monotonic() + wait
while True:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        break
    except OSError:
        if time.monotonic() >= end: sys.exit(busy)
        time.sleep(0.05)
if words == ["true"]: sys.exit(0)
sys.exit(subprocess.run([toolbox, *words] if toolbox else words, stdin=subprocess.DEVNULL).returncode)
'''


# Podman as the script asks it. $LAB/podman-state is the container's state, or "missing" or "no answer".
PODMAN = r'''#!/usr/bin/env bash
trap '' INT HUP
state="$(cat "$LAB/podman-state" 2>/dev/null || echo running)"
[[ "$state" != "no answer" ]] || { echo "Cannot connect to Podman" >&2; exit 125; }
case "$1" in
  container) [[ "$2" == exists && "$state" != missing ]] ;;
  inspect) echo "$state" ;;
  exec)
    [[ ! -e "$LAB/unreachable" ]] || exit 125
    [[ "$3" != flock ]] || exec python3 "$LAB/flock" "${@:4}" ;;
  *) echo "unexpected: podman $*" >&2; exit 9 ;;
esac
'''


def git(folder, *arguments):
    return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.net", "-C", str(folder), *arguments],
                          check=True, capture_output=True, text=True).stdout.strip()


class CertificatesRunTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.folder)
        self.lab = self.folder / "lab"
        (self.lab / "served").mkdir(parents=True)
        (self.lab / "flock").write_text(FLOCK)
        (self.folder / "bin").mkdir()
        (self.folder / "bin/podman").write_text(PODMAN)
        (self.folder / "bin/podman").chmod(0o755)
        for name in ("dir-a-ldap", "dir-b-ldap"):
            (self.lab / "served" / name).write_text("temporary\n")
        core = self.origin("core", {
            "scripts/certificates-run": SCRIPT.read_text(), "scripts/toolbox": TOOLBOX,
            REQUIREMENTS: (ROOT / REQUIREMENTS).read_text(),
            "Makefile": "bootstrap-recreate:\n\t@echo \"recreate $$GRUMPYLAB_CONFIG_HOST_DIR\" >> $(LAB)/calls; rm -f $(LAB)/old-image\n"})
        self.core = self.clone("core")
        self.origin("config", {
            "core.ref": core + "\n", "metadata/config/private/ldap/directory.yaml": "x: 1\n",
            "metadata/config/private/certificates-collection.yaml": "collections:\n  - name: x\n    version: " + "a1" * 20 + "\n"})
        self.config = self.clone("config")

    def origin(self, name, files):
        folder = self.folder / "origin" / name
        folder.mkdir(parents=True)
        git(folder, "init", "-q", "-b", "main")
        return self.commit(folder, files)

    def commit(self, folder, files):
        for path, text in files.items():
            target = folder / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
            if path.startswith("scripts/"):
                target.chmod(0o755)
        git(folder, "add", "-A")
        git(folder, "commit", "-q", "-m", "x")
        return git(folder, "rev-parse", "HEAD")

    def clone(self, name):
        target = self.folder / name
        subprocess.run(["git", "clone", "-q", str(self.folder / "origin" / name), str(target)], check=True, capture_output=True)
        return target

    def run_script(self, *answers, typed_ahead="", env=(), interrupt_at=None, before_answer=None, let_go_at=None):
        """Runs it at a terminal and answers each question in turn: (exit code, what it showed). A step that is held goes on when `let_go_at` is shown."""
        environment = {**os.environ, "PATH": f"{self.folder / 'bin'}:{os.environ['PATH']}", "LAB": str(self.lab), "TMPDIR": str(self.folder), "TERM": "dumb", "CERTIFICATES_RUN_RETRY_SECONDS": "0",
                       "GRUMPYLAB_AGENT_SECRETS_ROOT": str(self.folder / "no-agent"), **dict(env)}
        environment.pop("GRUMPYLAB_CONFIG_DIR", None)
        pid, terminal = pty.fork()
        if pid == 0:
            # A check started with & by a shell without job control ignores Ctrl-C, its children
            # with it, and bash can't turn that back on in a script.
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            os.execve(self.core / "scripts/certificates-run", ["certificates-run", str(self.config)], environment)
        shown, answers, answered = "", list(answers), 0
        if typed_ahead:
            os.write(terminal, typed_ahead.encode())
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            if not select.select([terminal], [], [], 0.2)[0]:
                continue
            try:
                data = os.read(terminal, 65536)
            except OSError:  # Linux: the other end closed
                break
            if not data:
                break
            shown += data.decode(errors="replace").replace("\r\n", "\n")
            if let_go_at and let_go_at in shown:
                (self.lab / "held").unlink(missing_ok=True)
            if interrupt_at and interrupt_at in shown:
                interrupt_at = None
                time.sleep(1)
                os.write(terminal, b"\x03")
                self.interrupted = time.monotonic()
            if len(re.findall(r"Type \w+ to go on", shown)) > answered and shown.endswith("stops: "):
                answered += 1
                if before_answer and answered == 1:
                    before_answer.wait()
                os.write(terminal, ((answers.pop(0) if answers else "no") + "\n").encode())
        else:
            os.kill(pid, 9)
        os.close(terminal)
        code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
        self.assertEqual(answers, [], shown[-3000:])
        return code, shown

    def requests(self):
        path = self.lab / "requests"
        return path.read_text().splitlines() if path.exists() else []

    def calls(self):
        return (self.lab / "calls").read_text().splitlines() if (self.lab / "calls").exists() else []

    ALL = ["staging dir-a-ldap", "staging dir-b-ldap", "production dir-a-ldap", "production dir-b-ldap"]

    def test_the_whole_run_and_a_second_one_that_requests_nothing(self):
        code, shown = self.run_script("request", "request")
        self.assertEqual(code, 0, shown[-3000:])
        self.assertIn("final check: 2 of 2 installed and served", shown)
        self.assertIn("both hold the same changes", shown)
        self.assertIn("DONE.", shown)
        self.assertEqual(self.requests(), self.ALL)
        # Results only: this goes into a chat.
        self.assertLess(len(shown.splitlines()), 45, shown)
        self.assertNotIn("msg:", shown)
        code, shown = self.run_script()
        self.assertEqual(code, 0, shown[-3000:])
        self.assertIn("dir-b-ldap: already served, nothing to do", shown)
        self.assertEqual(self.requests(), self.ALL)

    def test_only_the_word_goes_on(self):
        for answer in ("", "yes", "Request", "request now"):
            with self.subTest(answer=answer):
                code, shown = self.run_script(answer)
                self.assertEqual(code, 1)
                self.assertIn("Due: dir-a-ldap, on dir-a: the names changed", shown)
                self.assertIn("dir-a-ldap was not requested.", shown)
                self.assertEqual(self.requests(), self.ALL[:2])

    def test_a_word_typed_ahead_does_not_count(self):
        code, shown = self.run_script("no", typed_ahead="request\nrequest\n")
        self.assertEqual(code, 1, shown[-3000:])
        self.assertEqual(self.requests(), self.ALL[:2])

    def test_a_failed_install_goes_on_from_the_store_without_a_new_request(self):
        (self.lab / "install-fails").touch()
        code, shown = self.run_script("request")
        self.assertEqual(code, 1)
        self.assertIn("STOPPED at: dir-a-ldap, production request", shown)
        self.assertEqual(self.requests(), self.ALL[:3])
        (self.lab / "install-fails").unlink()
        code, shown = self.run_script("install", "request")
        self.assertEqual(code, 0, shown[-3000:])
        self.assertIn("NO new request", shown)
        self.assertEqual(self.requests(), self.ALL)

    def test_a_failed_challenge_stops_before_production(self):
        (self.lab / "dns-fails").touch()
        code, shown = self.run_script()
        self.assertEqual(code, 1)
        self.assertIn("STOPPED at: staging, real run", shown)
        self.assertIn("don't repeat it at once", shown)
        self.assertFalse([request for request in self.requests() if "production" in request])

    def test_a_warning_with_a_good_exit_code_stops_too(self):
        (self.lab / "only-a-warning").touch()
        code, shown = self.run_script()
        self.assertEqual(code, 1)
        self.assertIn("The staging run reports a problem.", shown)

    def test_a_server_without_its_service_stops_before_the_request(self):
        (self.lab / "served/dir-b-ldap").write_text("none\n")
        code, shown = self.run_script("request")
        self.assertEqual(code, 1)
        self.assertIn("converge that server first", shown)
        self.assertEqual(self.requests(), self.ALL[:3])

    def test_a_problem_on_the_first_server_leaves_the_second_alone(self):
        (self.lab / "served/dir-a-ldap").write_text("unreadable\n")
        code, shown = self.run_script()
        self.assertEqual(code, 1)
        self.assertIn("Nothing was requested.", shown)
        self.assertFalse([call for call in self.calls() if "dir-b-ldap" in call])

    def test_an_installed_certificate_that_is_not_served_stops(self):
        (self.lab / "not-served").touch()
        code, shown = self.run_script("request")
        self.assertEqual(code, 1)
        self.assertIn("doesn't serve it as expected", shown)
        self.assertEqual(self.requests(), self.ALL[:3])

    def test_no_token_stops_before_staging(self):
        (self.lab / "no-token").touch()
        code, shown = self.run_script()
        self.assertEqual(code, 1)
        self.assertIn("The DNS token can't be read.", shown)
        self.assertEqual(self.requests(), [])

    def test_an_old_toolbox_is_recreated_with_the_configuration_after_the_word(self):
        (self.lab / "old-image").touch()
        code, shown = self.run_script("no")
        self.assertEqual(code, 1)
        self.assertIn("The toolbox was not recreated.", shown)
        code, shown = self.run_script("recreate", "request", "request")
        self.assertEqual(code, 0, shown[-3000:])
        self.assertIn(f"recreate {self.config}", self.calls())

    def test_a_checkout_with_local_changes_or_on_another_branch_stops_and_is_left_alone(self):
        def state(folder):
            return [git(folder, *command) for command in
                    (("rev-parse", "HEAD"), ("rev-parse", "--abbrev-ref", "HEAD"), ("status", "--porcelain"), ("stash", "list"), ("diff",))]

        changes = {
            self.config: [("not main", lambda folder: git(folder, "switch", "-q", "-c", "work")),
                          ("has local changes", lambda folder: (folder / "core.ref").write_text("x\n")),
                          ("aren't on GitHub", lambda folder: self.commit(folder, {"own": "x\n"}))],
            # The core may be on any branch, or on none, but everything in it is committed.
            self.core: [("has local changes", lambda folder: (folder / "Makefile").write_text("x\n")),
                        ("has local changes", lambda folder: (folder / "new-role").write_text("x\n"))],
        }
        for folder in (self.config, self.core):
            for text, change in changes[folder]:
                with self.subTest(folder=folder.name, text=text):
                    for name in ("core", "config"):
                        shutil.rmtree(self.folder / name)
                        self.clone(name)
                    change(folder)
                    before = state(folder)
                    code, shown = self.run_script()
                    self.assertEqual(code, 1)
                    self.assertIn(text, shown)
                    self.assertEqual(self.calls(), [])
                    self.assertEqual(state(folder), before)

    def test_config_check_that_fails_stops(self):
        (self.lab / "bad-config").touch()
        code, shown = self.run_script()
        self.assertEqual(code, 1)
        self.assertIn("config-check fails with this core.", shown)

    def test_a_core_at_another_commit_stops_and_says_how_to_go_on(self):
        tested = git(self.core, "rev-parse", "HEAD")
        newer = self.commit(self.core, {"note": "x\n"})
        code, shown = self.run_script()
        self.assertEqual(code, 1)
        self.assertIn(f"The core is at {newer}, but the configuration was tested with {tested} (core.ref).", shown)
        self.assertEqual((self.calls(), git(self.core, "rev-parse", "HEAD")), ([], newer))
        self.assertEqual(git(self.core, "rev-parse", "--abbrev-ref", "HEAD"), "main")
        # The first line it names is enough, and the run doesn't move the core again.
        line = re.search(r"Use the tested one: +(git .+)", shown)[1]
        subprocess.run(["bash", "-c", line], check=True, capture_output=True)
        code, shown = self.run_script("no")
        self.assertIn(f"core: at core.ref, {tested[:7]}", shown)
        self.assertIn("make config-check", self.calls())
        self.assertEqual(git(self.core, "rev-parse", "HEAD"), tested)

    def test_a_named_commit_runs_and_reaches_make(self):
        tested = git(self.core, "rev-parse", "HEAD")
        newer = self.commit(self.core, {"note": "x\n"})
        for wrong in (tested, newer[:12]):
            code, shown = self.run_script(env={"CORE_COMMIT": wrong}.items())
            self.assertEqual(code, 1)
            self.assertIn(f"CORE_COMMIT names {wrong}, but the core is at {newer}", shown)
        self.assertEqual(self.calls(), [])
        code, shown = self.run_script("request", "request", env={"CORE_COMMIT": newer}.items())
        self.assertEqual(code, 0, shown[-3000:])
        self.assertRegex(shown, r"core: at \w{7}, not at core.ref \w{7}, because CORE_COMMIT names it\n      \+ \w+ x\n")
        requests = [call for call in self.calls() if "certificates-bootstrap" in call]
        self.assertTrue(requests)
        for call in requests:
            self.assertIn(f"CORE_COMMIT={newer}", call)

    def test_a_core_without_core_ref_stops(self):
        self.commit(self.folder / "origin/config", {"core.ref": "0" * 40 + "\n"})
        code, shown = self.run_script()
        self.assertEqual(code, 1)
        self.assertIn("doesn't have the configuration's core.ref", shown)
        self.assertEqual(self.calls(), [])

    def test_an_old_copy_of_github_does_not_pass(self):
        # Without GitHub nothing says that origin/main is still right.
        shutil.move(self.folder / "origin/config", self.folder / "away")
        code, shown = self.run_script()
        self.assertEqual(code, 1)
        self.assertIn("The configuration could not be fetched.", shown)
        self.assertEqual(self.calls(), [])

    def test_another_collection_than_the_pinned_one_stops(self):
        code, shown = self.run_script(env={"LAB_LIST": "orchestration/ansible/requirements.yml"}.items())
        self.assertEqual(code, 1)
        self.assertIn("isn't the configuration's pinned one", shown)
        self.commit(self.folder / "origin/config", {
            "metadata/config/private/certificates-collection.yaml": "collections:\n  - name: x\n    version: main\n"})
        code, shown = self.run_script()
        self.assertEqual(code, 1)
        self.assertIn("doesn't pin the collection at a commit", shown)
        self.assertEqual(self.requests(), [])

    def test_the_second_server_that_is_still_copying_is_waited_for(self):
        (self.lab / "directory").write_text("3\n")
        code, shown = self.run_script("request", "request")
        self.assertEqual(code, 0, shown[-3000:])
        self.assertEqual(self.calls().count("make validate SERVICE=identity"), 4)

    def test_servers_that_stay_different_are_reported(self):
        (self.lab / "directory").write_text("99\n")
        code, shown = self.run_script("request", "request")
        self.assertEqual(code, 1)
        self.assertIn("final check: 2 of 2", shown)
        self.assertIn("the directory servers still differ", shown)
        self.assertEqual(self.calls().count("make validate SERVICE=identity"), 6)

    def test_another_failed_identity_check_is_told_apart(self):
        (self.lab / "no-backup").touch()
        code, shown = self.run_script("request", "request")
        self.assertEqual(code, 1)
        self.assertIn("both hold the same changes", shown)
        self.assertIn("No backup in the last 26 hours", shown)
        self.assertIn("systemctl start grumpylab-ldap-backup", shown)
        self.assertIn("Starting this script again doesn't help before that.", shown)
        self.assertNotIn("Then start this script again", shown)

    def test_ctrl_c_answers_at_once_and_the_next_run_waits_for_the_step(self):
        waits = "another certificate step is running in the toolbox; waiting for it"
        (self.lab / "held").touch()  # the step ends when the second run waits for it, however slow this machine is (#511)
        code, shown = self.run_script(interrupt_at="staging: requesting")
        self.assertEqual(code, 130, shown[-3000:])
        self.assertIn("Interrupted at: staging, real run", shown)
        self.assertIn("Ctrl-C does not stop it", shown)
        self.assertEqual(self.requests(), [])  # the step is still held
        code, shown = self.run_script("no", let_go_at=waits)
        self.assertIn(waits, shown)
        self.assertEqual(self.requests(), self.ALL[:2])

    def test_ctrl_c_does_not_wait_for_the_look_at_the_lock(self):
        """bash may drop a Ctrl-C that comes as a command in the foreground ends (#360)."""
        (self.lab / "slow-look").touch()
        code, shown = self.run_script(interrupt_at="staging: requesting")
        self.assertEqual(code, 130, shown[-3000:])
        self.assertLess(time.monotonic() - self.interrupted, 3)
        self.assertEqual(self.requests(), [])

    def test_two_runs_at_once_request_each_certificate_once(self):
        (self.lab / "slow").write_text("1\n")
        both_asked = threading.Barrier(2, timeout=80)
        results = []

        def run(delay):
            time.sleep(delay)
            results.append(self.run_script("request", "no", before_answer=both_asked))

        runs = [threading.Thread(target=run, args=(delay,)) for delay in (0, 2)]
        for one in runs:
            one.start()
        for one in runs:
            one.join()
        self.assertEqual(len(results), 2)
        self.assertEqual(sorted(self.requests()), sorted(self.ALL[:3]), results)
        for code, shown in results:
            self.assertIn("OK    dir-a-ldap: installed and served", shown)
            self.assertIn("dir-b-ldap was not requested.", shown)

    def test_a_step_that_never_ends_stops_the_next_run_before_it_changes_anything(self):
        old = git(self.core, "rev-parse", "HEAD")
        self.commit(self.folder / "origin/core", {"note": "x\n"})
        with open(self.lab / "lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            code, shown = self.run_script(env={"CERTIFICATES_RUN_LOCK_SECONDS": "1"}.items())
        self.assertEqual(code, 1)
        self.assertIn("Another certificate step has been running in the toolbox for too long.", shown)
        self.assertEqual(git(self.core, "rev-parse", "HEAD"), old)
        self.assertEqual(self.requests(), [])

    def test_an_unknown_toolbox_stops_before_anything_changes(self):
        old = git(self.core, "rev-parse", "HEAD")
        self.commit(self.folder / "origin/core", {"note": "x\n"})
        cases = {"no answer": "Podman doesn't answer", "paused": 'the toolbox container is "paused"',
                 "stopping": 'the toolbox container is "stopping"'}
        for state, text in cases.items():
            with self.subTest(state=state):
                (self.lab / "podman-state").write_text(state)
                code, shown = self.run_script()
                self.assertEqual(code, 1)
                self.assertIn(f"Can't tell whether a certificate step is running: {text}", shown)
                self.assertEqual((self.calls(), git(self.core, "rev-parse", "HEAD")), ([], old))
        (self.lab / "podman-state").write_text("running")
        (self.lab / "unreachable").touch()
        code, shown = self.run_script()
        self.assertEqual(code, 1)
        self.assertIn("The toolbox is running but can't be reached", shown)
        self.assertEqual((self.calls(), git(self.core, "rev-parse", "HEAD")), ([], old))

    def test_without_a_running_toolbox_it_goes_on_to_the_toolbox_check(self):
        for state in ("missing", "exited", "created"):
            with self.subTest(state=state):
                (self.lab / "podman-state").write_text(state)
                (self.lab / "old-image").touch()
                code, shown = self.run_script("no")  # the question whether to recreate it
                self.assertEqual(code, 1)
                self.assertIn("The toolbox was not recreated.", shown)
                self.assertIn("OK    configuration: main", shown)

    def test_the_log_is_private(self):
        _, shown = self.run_script("no")
        folder = Path(re.search(r"Full output of each step: (\S+)", shown).group(1))
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        for log in folder.iterdir():
            self.assertEqual(log.stat().st_mode & 0o777, 0o600)

    def test_an_agent_host_is_refused_first(self):
        (self.folder / "agent/secrets").mkdir(parents=True)
        code, shown = self.run_script(env={"GRUMPYLAB_AGENT_SECRETS_ROOT": str(self.folder / "agent")}.items())
        self.assertEqual(code, 1)
        self.assertIn("This is an agent host.", shown)
        self.assertEqual(self.calls(), [])

    def test_without_a_terminal_it_is_refused(self):
        run = subprocess.run([self.core / "scripts/certificates-run", self.config], input="request\n", text=True, capture_output=True,
                             env={**os.environ, "LAB": str(self.lab), "GRUMPYLAB_AGENT_SECRETS_ROOT": str(self.folder / "no-agent")})
        self.assertEqual(run.returncode, 1)
        self.assertIn("needs a person at a terminal", run.stdout)
        self.assertEqual(self.calls(), [])


class ScriptTests(unittest.TestCase):
    def test_it_never_names_a_way_to_a_secrets_value(self):
        text = SCRIPT.read_text()
        self.assertNotIn("CERT_GET_PUT_DNS_TOKEN", text)
        self.assertNotIn("BWS_ACCESS_TOKEN", text)
        self.assertNotIn("privkey", text)
        # What it runs has the folder in double quotes; what it tells the operator to run, in single ones.
        self.assertNotRegex(text, r'git -C "\$\w+" (reset|stash|checkout|clean|switch|restore)\b')
        self.assertNotRegex(text, r"set -[a-z]*x|\bprintenv\b")

    def test_it_keeps_to_what_macos_has(self):
        """bash 3.2 and BSD tools: not run there, so at least nothing known to be missing."""
        text = SCRIPT.read_text()
        self.assertNotIn(r"\|", text)  # GNU only in basic patterns; use -E
        self.assertNotRegex(text, r"\b(mapfile|readarray|declare -A|readlink -f|realpath|grep -P|sed -i|date -d|timeout)\b")
        self.assertNotRegex(text, r"\$\{\w+(,,|\^\^|@)|&>>|\|&|read -t 0\b(?!\")")

    def test_the_token_check_shows_no_value(self):
        makefile = (ROOT / "Makefile").read_text()
        self.assertIn("certificates-token-check: private export GRUMPYLAB_SECRETS = CERT_GET_PUT_DNS_TOKEN\n", makefile)
        body = re.search(r"^certificates-token-check:\n((?:\t[^\n]*\n)+)", makefile, re.M).group(1)
        self.assertEqual(body.count("$$CERT_GET_PUT_DNS_TOKEN"), 1)
        self.assertIn('[[ -n "$$CERT_GET_PUT_DNS_TOKEN" ]]', body)


if __name__ == "__main__":
    unittest.main()
