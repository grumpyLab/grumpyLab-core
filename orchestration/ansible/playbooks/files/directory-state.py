"""What an LDAP server's directory holds, for the bring-up from scratch (identity-bring-up.yml). It runs as root on the server, also
on one without OpenLDAP, changes nothing, and prints JSON without a name or a value of any entry:

  entries  how many there are, in all databases together
  people   how many of them are in ou=People
  csn      the marks of the last change that each server made (contextCSN), sorted
  note     what the bring-up's own loading left there ({time, csn, entries, people, export}), or null
  why      why nobody knows, or "". Then the other three say nothing: it isn't "empty"

Empty is a server without slapd or without a configuration for it, and with no file where a database would lie. With a configuration
it is one whose every database was read and has no entry. Anything else that can't be read is said, with slapcat's own words.
"""

import base64
import json
import os
import re
import shutil
import subprocess
import sys

CONFIGURATIONS = ("/etc/ldap/slapd.d", "/etc/ldap/slapd.conf")
DATABASES, FILE, NOTE = "/var/lib/ldap", "data.mdb", "/var/lib/grumpylab-ldap-bring-up.json"
SECONDS = 60


class Unknown(Exception):
    """Why nobody knows what this server holds."""


def note():
    try:
        with open(NOTE) as file:
            found = json.load(file)
    except FileNotFoundError:
        return None
    return {"time": str(found["time"]), "csn": sorted(map(str, found["csn"])), "entries": int(found["entries"]), "people": int(found["people"]), "export": str(found.get("export", ""))}


def read(program, number):
    """The lines of one database, or of slapd's configuration (0)."""
    try:
        done = subprocess.run([program, "-n", str(number), "-o", "ldif-wrap=no"], capture_output=True, timeout=SECONDS, check=False)
    except subprocess.TimeoutExpired:
        raise Unknown(f"slapcat gave no answer within {SECONDS} seconds for database {number}") from None
    if done.returncode:
        said = " ".join(done.stderr.decode(errors="replace").split())[-300:]
        raise Unknown(f"slapcat can't read {'the configuration of slapd' if not number else f'database {number}'} (it ended with {done.returncode}): {said or 'it gave no reason'}")
    return done.stdout.splitlines()


def databases(lines):
    """[(number, folder)] of the databases with files, from slapd's configuration."""
    found, number = [], None
    for line in lines:
        if not line:
            number = None
        elif named := re.match(rb"olcDatabase: \{(-?\d+)\}", line):
            number = int(named[1])
        elif line.startswith(b"olcDbDirectory:"):
            encoded = line.startswith(b"olcDbDirectory::")
            if number is None or encoded:
                raise Unknown("slapd's configuration names a database in a form that this look doesn't know")
            found.append((number, line.partition(b":")[2].strip().decode()))
    return found


def in_people(line):
    """Whether this line is the DN of somebody in ou=People."""
    dn = base64.b64decode(line[4:].strip()) if line.startswith(b"dn::") else line[3:]
    return b",ou=people," in b",".join(part.strip() for part in dn.lower().split(b","))


def left_files(folder, known=()):
    """A database file that no configuration names."""
    path = os.path.join(folder, FILE)
    if folder not in known and os.path.lexists(path):
        raise Unknown(f"{path} is there, and no configuration of slapd names it")


def state():
    empty = {"entries": 0, "people": 0, "csn": [], "note": None, "why": ""}
    program = shutil.which("slapcat", path="/usr/sbin:/usr/bin:/sbin:/bin")
    if program is None or not any(map(os.path.lexists, CONFIGURATIONS)):
        left_files(DATABASES)
        return {**empty, "note": note()}
    found = databases(read(program, 0))
    left_files(DATABASES, [os.path.normpath(folder) for _, folder in found])
    entries, people, marks = 0, 0, []
    for number, folder in found:
        path = os.path.join(folder, FILE)
        # A loading that was killed leaves a file of root's, and slapd, which has an account of its own, can't start with it.
        if os.path.lexists(path) and os.stat(path).st_uid != os.stat(folder).st_uid:
            raise Unknown(f"{path} doesn't belong to slapd's account, so slapd can't open it. A loading was probably killed: "
                          "see \"A bring-up that was killed\" in docs/runbooks/converge-identity-server.md")
        lines = read(program, number)
        names = [line for line in lines if line.startswith(b"dn:")]
        entries, people = entries + len(names), people + sum(map(in_people, names))
        marks += [line.partition(b":")[2].strip().decode() for line in lines if line.startswith(b"contextCSN:")]
    return {"entries": entries, "people": people, "csn": sorted(marks), "note": note(), "why": ""}


if __name__ == "__main__":
    try:
        answer = state()
    except Unknown as error:
        answer = {"entries": 0, "people": 0, "csn": [], "note": None, "why": str(error)}
    except (OSError, ValueError, KeyError, TypeError) as error:
        answer = {"entries": 0, "people": 0, "csn": [], "note": None, "why": f"{type(error).__name__} while reading it"}
    json.dump(answer, sys.stdout)
