"""Which containers of other accounts than root's a Podman host has, for validate-podman-services.yml
(docs/specifications/technical-specification.md#the-pod-layout). It runs as root on the host and prints JSON:

  found    [{account, name, state}]: running ones, from the processes that hold them, and those in an account's own list
  unknown  [{account, why}]: whose list nobody could look at. That isn't "none"

It starts nothing as another account and changes nothing. In a home it reads one kind of file only, Podman's list of the account's
containers, and of that only the names. A home can lie on network storage: each look has a limit, and all of them together too.
"""

import glob
import json
import os
import pwd
import select
import signal
import sys
import time

SECONDS, TOGETHER = 5, 60
LISTS = ".local/share/containers/storage/*-containers/containers.json"  # the star is the storage driver, mostly overlay
NO_SHELL = ("/nologin", "/false", "/sync")
PROC, SUBUID, RUN_USER, LINGER = "/proc", "/etc/subuid", "/run/user", "/var/lib/systemd/linger"


def limited(work, seconds):
    """(the result, why there is none) of a look in a process of its own. One that waits for silent storage is left behind: it can't be ended."""
    read_end, write_end = os.pipe()
    child = os.fork()
    if not child:
        try:
            os.close(read_end)
            try:
                said = [work(), ""]
            except OSError as error:
                said = [None, error.strerror or type(error).__name__]
            except ValueError:
                said = [None, "its list can't be read"]
            with os.fdopen(write_end, "w") as out:
                json.dump(said, out)
        finally:
            os._exit(0)
    os.close(write_end)
    text, until = b"", time.monotonic() + seconds
    with os.fdopen(read_end, "rb", buffering=0) as answer:
        while select.select([answer], [], [], max(0, until - time.monotonic()))[0]:
            if not (part := answer.read(65536)):
                break
            text += part
        else:
            os.kill(child, signal.SIGKILL)
            os.waitpid(child, os.WNOHANG)
            return None, f"no answer within {seconds} seconds"
    os.waitpid(child, 0)
    try:
        return tuple(json.loads(text))
    except ValueError:
        return None, "the look broke off"


def listed(home):
    """The names in the account's lists; None if the home itself isn't there."""
    os.stat(home)
    names = []
    # Not glob for the first step: it says nothing of a folder that it may not enter.
    storage = os.path.join(home, os.path.dirname(os.path.dirname(LISTS)))
    try:
        os.listdir(storage)
    except (FileNotFoundError, NotADirectoryError):
        return []
    for path in sorted(glob.glob(os.path.join(glob.escape(home), LISTS))):
        with open(path) as file:
            names += [str((one.get("names") or [one.get("id", "")[:12]])[0]) for one in json.load(file) or []]
    return names


def running():
    """[(uid, name)] of every container that runs and isn't root's: each has a conmon, which belongs to the account that started it."""
    found = []
    for name in os.listdir(PROC):
        if not name.isdigit():
            continue
        try:
            uid = os.stat(f"{PROC}/{name}").st_uid
            with open(f"{PROC}/{name}/comm") as file:
                if not uid or file.read().strip() != "conmon":
                    continue
            with open(f"{PROC}/{name}/cmdline") as file:
                words = file.read().split("\0")
        except OSError:  # it has ended meanwhile
            continue
        given = dict(zip(words, words[1:]))
        found.append((uid, given.get("-n") or given.get("--name") or given.get("-c", "")[:12] or "without a name"))
    return found


def names_in(folder):
    try:
        return os.listdir(folder)
    except OSError:
        return []


def accounts(also):
    """{uid: (name, home, whether it could start a container)}: the host's own, and those of a directory that this host has seen."""
    known = {entry.pw_uid: entry for entry in pwd.getpwall()}
    for uid in {*also, *(int(name) for name in names_in(RUN_USER) if name.isdigit())} - set(known):
        try:
            known[uid] = pwd.getpwuid(uid)
        except KeyError:
            continue
    for name in names_in(LINGER):
        try:
            entry = pwd.getpwnam(name)
        except KeyError:
            continue
        known.setdefault(entry.pw_uid, entry)
    try:
        with open(SUBUID) as file:
            ranges = {line.split(":")[0] for line in file}
    except OSError:
        ranges = set()
    return {uid: (entry.pw_name, entry.pw_dir, entry.pw_name in ranges or not entry.pw_shell.endswith(NO_SHELL)) for uid, entry in known.items() if uid}


def look():
    active = running()
    known, until = accounts(uid for uid, _ in active), time.monotonic() + TOGETHER
    found = [{"account": known.get(uid, (str(uid),))[0], "name": name, "state": "running"} for uid, name in active]
    there, unknown, homes = {(one["account"], one["name"]) for one in found}, [], {}
    for name, home, could in sorted(known.values()):
        if not home or home == "/":
            continue
        if home not in homes:
            left = until - time.monotonic()
            homes[home] = limited(lambda home=home: listed(home), min(SECONDS, left)) if left > 0 else (None, f"not looked at, because the others took {TOGETHER} seconds")
        names, why = homes[home]
        if names is None:
            # Most accounts of the system have no home, and start nothing.
            if could or why != "No such file or directory":
                unknown.append({"account": name, "why": f"{home}: {why}"})
            continue
        found += [{"account": name, "name": one, "state": "stopped"} for one in names if (name, one) not in there]
    return {"found": sorted(found, key=lambda one: (one["account"], one["name"])), "unknown": unknown}


if __name__ == "__main__":
    json.dump(look(), sys.stdout)
