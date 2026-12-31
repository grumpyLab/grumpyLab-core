"""Which containers of other accounts than root's a Podman host has, for validate-podman-services.yml
(docs/specifications/technical-specification.md#the-pod-layout). It runs as root on the host, with the folders that hold homes
(podman_home_folders), and prints JSON:

  found    [{account, name, state}]: running ones, from the processes that hold them, and those in an account's own list
  unknown  [{account, why}]: whose list nobody could look at. That isn't "none"

It starts nothing as another account and changes nothing. In a home it reads one kind of file only, Podman's lists of the account's
containers, and of those only the names. A home can lie on network storage: each look has a limit, and all of them together too.
"""

import errno
import json
import os
import pwd
import select
import signal
import stat
import sys
import time

SECONDS, TOGETHER = 5, 60
STORAGE = ".local/share/containers/storage"
LISTS = ("containers.json", "volatile-containers.json")  # the second one has those that were started with --rm
HOMES, NOT_THERE = "/home", os.strerror(errno.ENOENT)
NO_SHELL = ("/nologin", "/false", "/sync")
PROC, SUBUID, RUN_USER, LINGER = "/proc", "/etc/subuid", "/run/user", "/var/lib/systemd/linger"


def limited(work, seconds):
    """(the result, why there is none) of a look in a process of its own. One that waits for silent storage is left behind: it can't be ended."""
    read_end, write_end = os.pipe()
    child = os.fork()
    if not child:
        try:
            os.close(read_end)
            # One that is left behind would hold the output open, and Ansible waits until everybody has closed that.
            nowhere = os.open(os.devnull, os.O_RDWR)
            for number in range(3):
                os.dup2(nowhere, number)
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
    """(the names in the account's lists, why one of them couldn't be read, which folder it is). An error if the home itself isn't there."""
    there = os.stat(home)
    names, why, itself = [], "", [there.st_dev, there.st_ino]
    storage = os.path.join(home, STORAGE)
    try:
        folders = [name for name in sorted(os.listdir(storage)) if name.endswith("-containers")]  # before it the storage driver, mostly overlay
    except (FileNotFoundError, NotADirectoryError):
        return names, why, itself
    for path in (os.path.join(storage, folder, name) for folder in folders for name in LISTS):
        try:
            with open(path) as file:
                names += [str((one.get("names") or [one.get("id", "")[:12]])[0]) for one in json.load(file) or []]
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as error:
            why = error.strerror or type(error).__name__
        except (ValueError, AttributeError, TypeError):
            why = "its list can't be read"
    return names, why, itself


def homes_in(folder):
    """([(account, home)] of the homes that are there, by their owners, [(home, why nobody knows whose it is)]). So an account of a
    directory is found that isn't logged in, and nobody has to ask the directory for all its accounts."""
    found, closed = [], []
    for name in sorted(os.listdir(folder)):
        home = os.path.join(folder, name)
        try:
            there = os.lstat(home)
            if stat.S_ISLNK(there.st_mode):
                there = os.stat(home)
        except FileNotFoundError:
            continue
        except OSError as error:  # such as a link that leads to itself
            closed.append((home, error.strerror or type(error).__name__))
            continue
        if there.st_uid and stat.S_ISDIR(there.st_mode):
            try:
                found.append((pwd.getpwuid(there.st_uid).pw_name, home))
            except KeyError:
                found.append((str(there.st_uid), home))
    return found, closed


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


def look(folders=()):
    active = running()
    known, until = accounts(uid for uid, _ in active), time.monotonic() + TOGETHER
    found = [{"account": known.get(uid, (str(uid),))[0], "name": name, "state": "running"} for uid, name in active]
    there, unknown, homes = {(one["account"], one["name"]) for one in found}, [], {}

    def within(work):
        left = until - time.monotonic()
        return limited(work, min(SECONDS, left)) if left > 0 else (None, f"not looked at, because the others took {TOGETHER} seconds")

    look_at = [(name, home, could) for name, home, could in sorted(known.values()) if home and home != "/"]
    named, seen = {home.rstrip("/") for _, home, _ in look_at}, set()
    given = {os.path.normpath(folder) for folder in folders}
    for folder in sorted(given | {HOMES, *(os.path.dirname(home.rstrip("/")) for _, home, could in look_at if could)} - {"/"}):
        answer, why = within(lambda folder=folder: homes_in(folder))
        more, closed = answer or ([], [])
        # One that a setting names has to be there. The others are only likely places.
        if why and (folder in given or why != NOT_THERE):
            unknown.append({"account": "whoever has a home there and isn't logged in", "why": f"{folder}: {why}"})
        unknown += [{"account": "whoever has this home", "why": f"{home}: {why}"} for home, why in closed if home not in named]
        look_at += [(name, home, None) for name, home in more if home not in named]
    for name, home, could in look_at:
        if home not in homes:
            homes[home] = within(lambda home=home: listed(home))
        answer, why = homes[home]
        names, why, itself = answer or ([], why, None)
        if could is None and itself and tuple(itself) in seen:  # by another name, and that one is reported
            continue
        seen.add(tuple(itself or ()))
        # Most accounts of the system have no home, and start nothing.
        if why and (could is not False or why != NOT_THERE):
            unknown.append({"account": name, "why": f"{home}: {why}"})
        found += [{"account": name, "name": one, "state": "stopped"} for one in names if (name, one) not in there]
    return {"found": sorted(found, key=lambda one: (one["account"], one["name"])), "unknown": unknown}


if __name__ == "__main__":
    json.dump(look(sys.argv[1:]), sys.stdout)
