"""What an LDAP server's directory holds, for the bring-up from scratch (identity-bring-up.yml). It runs as root on the server, also
on one without OpenLDAP, changes nothing, and prints JSON without a name or a value of any entry:

  entries  how many there are; 0 on a server that has never had a directory
  csn      the marks of the last change that each server made (contextCSN), sorted
  note     what the bring-up's own loading left there ({time, csn}), or null
  why      why nobody knows, or "". Then the other three say nothing: it isn't "empty"
"""

import json
import os
import shutil
import subprocess
import sys

DATABASE, NOTE = "/var/lib/ldap/data.mdb", "/var/lib/grumpylab-ldap-bring-up.json"
SECONDS = 60


def unknown(why):
    return {"entries": 0, "csn": [], "note": None, "why": why}


def note():
    try:
        with open(NOTE) as file:
            found = json.load(file)
    except FileNotFoundError:
        return None
    return {"time": str(found["time"]), "csn": sorted(map(str, found["csn"]))}


def state():
    there = os.path.lexists(DATABASE)
    program = shutil.which("slapcat", path="/usr/sbin:/usr/bin:/sbin:/bin")
    if program is None:
        return unknown(f"{DATABASE} is there, but OpenLDAP isn't installed") if there else {**unknown(""), "note": note()}
    try:
        done = subprocess.run([program, "-n", "1", "-o", "ldif-wrap=no"], capture_output=True, timeout=SECONDS, check=False)
    except subprocess.TimeoutExpired:
        return unknown(f"slapcat gave no answer within {SECONDS} seconds")
    lines = done.stdout.splitlines()
    if done.returncode and (there or lines):
        return unknown(f"slapcat can't read the directory (it ended with {done.returncode})")
    return {"entries": sum(line.startswith(b"dn:") for line in lines), "note": note(), "why": "",
            "csn": sorted(line.partition(b":")[2].strip().decode() for line in lines if line.startswith(b"contextCSN:"))}


if __name__ == "__main__":
    try:
        found = state()
    except (OSError, ValueError, KeyError, TypeError) as error:
        found = unknown(f"{type(error).__name__} while reading it")
    json.dump(found, sys.stdout)
