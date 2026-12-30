#!/usr/bin/env python3
"""Two hosts and one note, over real NFS (test-pod-layout-shares.yml). On a sandbox guest only, as root.

  test-pod-layout-two-hosts.py SERVER_FOLDER MOUNT_A MOUNT_B

Both mounts are of the same share, each with a cache of its own, as two hosts have. The installed program runs on each as another host:
at the same moment, and with one of them cut off at every step and at any moment. What the note says is read on the server itself. A host
that was told yes, or that finds its name there, may start the service: so there is never more than one, and a name never goes again."""

import contextlib
import copy
import importlib.machinery
import importlib.util
import io
import os
from pathlib import Path
import random
import signal
import sys
import time

server, mounts = Path(sys.argv[1]), {"host-a": sys.argv[2], "host-b": sys.argv[3]}
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("pod_layout", "/usr/local/sbin/pod-layout")
PL = importlib.util.module_from_spec(importlib.util.spec_from_loader("pod_layout", loader))
loader.exec_module(PL)
UID, ROUNDS = 70511, 100
CASES = (("no note", None), ("an empty note", ""), ("no folder", "no folder"))
number = 0


def prepare(text):
    """A service of its own for each round, made on the server: no host has anything of it in its cache."""
    global number
    number += 1
    folder = server / f"round{number}"
    if text != "no folder":
        folder.mkdir()
        if text is not None:
            (folder / "holder").write_text(text)
            os.chown(folder / "holder", UID, UID)
        os.chown(folder, UID, UID)
        folder.chmod(0o711)
    return folder.name


def take(name, service, text):
    """The program as this host runs it; its exit code."""
    PL.PLACES["pods"] = mounts[name]
    PL.HELD = Path(f"/run/rehearsal-{name}")
    host = PL.Host.__new__(PL.Host)
    host.name, host.shares = name, ["pods"]
    host.services = {service: {"name": "", "unit": service, "uid": UID, "note": True, "timer": False, "parts": {"data": "pods"}, "no_copy": False, "reasons": {}, "twice_is_harmless": False}}
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return PL.main(["take", service, *(["--empty"] if text == "no folder" else [])], host)


def started(name, service, text, before=lambda: None):
    child = os.fork()
    if child == 0:
        code = 99
        with contextlib.suppress(BaseException):
            os.setpgid(0, 0)
            before()
            code = take(name, service, text)
        os._exit(code)
    return child


def ended(child):
    status = os.waitpid(child, 0)[1]
    return -1 if os.WIFSIGNALED(status) else os.WEXITSTATUS(status)


def on_the_server(service):
    note = server / service / "holder"
    return note.read_text().strip() if note.exists() else ""


def check(right, what):
    if not right:
        print(f"FAILED: {what}", file=sys.stderr)
        sys.exit(1)


def together():
    for words, text in CASES:
        yes = 0
        for _ in range(ROUNDS):
            service = prepare(text)
            ready, go = os.pipe()

            def wait(ready=ready, go=go):
                os.close(go)
                os.read(ready, 1)
            children = {name: started(name, service, text, wait) for name in mounts}
            os.close(ready)
            time.sleep(0.01)
            os.close(go)
            codes = {name: ended(child) for name, child in children.items()}
            holder = on_the_server(service)
            check(holder in mounts, f"{words}: the note names {holder or 'nobody'}, and the hosts were told {codes}")
            check(all(code != 0 for name, code in codes.items() if name != holder), f"{words}: the note names {holder}, and the hosts were told {codes}")
            check(99 not in codes.values(), f"{words}: a host ended with an error of Python's")
            check(os.listdir(server / service) == ["holder"], f"{words}: something is left: {os.listdir(server / service)}")
            check(not list(server.glob(f".{service}.*")), f"{words}: a half folder is left")
            yes += codes[holder] == 0
        print(f"ok: {words}: two hosts at the same moment, {ROUNDS} times: one name each time, and nobody else was told yes ({yes} winners were)")


def after_a_cut(words, service, text):
    """The other host comes next, and then the first one again."""
    was = on_the_server(service)
    check(was in ("", "host-a"), f"{words}: after the cut the note names {was}")
    code = ended(started("host-b", service, "" if (server / service).exists() else text))
    now = on_the_server(service)
    check(now == (was or "host-b") and (code == 0) == (now == "host-b"), f"{words}: the note named {was or 'nobody'}, then host-b was told {code}, and it names {now or 'nobody'}")
    code = ended(started("host-a", service, ""))
    check(on_the_server(service) == now and (code == 0) == (now == "host-a"), f"{words}: the note named {now}, then host-a was told {code}, and it names {on_the_server(service)}")
    return bool(was)


def at_each_step():
    """The process that writes, as the service's account, is killed just before and just after each of its steps. The command around it
    goes on, and may say yes only if the note is there."""
    names = ("open", "fsync", "link", "unlink", "rename", "mkdir", "listdir")
    real, real_write = {name: getattr(os, name) for name in names}, os.write
    for words, text in CASES:
        for after in (False, True):
            step, kept = 0, 0
            while True:
                step += 1
                service, count = prepare(text), [0]
                heard, tell = os.pipe()

                def kill(tell=tell):
                    real_write(tell, b"x")
                    os.kill(os.getpid(), signal.SIGKILL)

                def cut(step=step, count=count, after=after, kill=kill):
                    def wrap(function):
                        def wrapped(*arguments, **options):
                            if os.getuid() != UID:  # only what the service's account does on the share
                                return function(*arguments, **options)
                            count[0] += 1
                            if count[0] == step and not after:
                                kill()
                            done = function(*arguments, **options)
                            if count[0] == step:
                                kill()
                            return done
                        return wrapped
                    for name in names:
                        setattr(os, name, wrap(real[name]))
                code = ended(started("host-a", service, text, cut))
                os.close(tell)
                there_was_one = bool(os.read(heard, 1))
                os.close(heard)
                if not there_was_one:
                    break
                check((code == 0) == (on_the_server(service) == "host-a"), f"{words}: cut at step {step}, host-a was told {code}, and the note names {on_the_server(service) or 'nobody'}")
                kept += after_a_cut(f"{words}, cut {'after' if after else 'before'} step {step}", service, text)
            check(step > 5, f"{words}: that was not every step")
            print(f"ok: {words}: cut off {'after' if after else 'before'} each of {step - 1} steps; {kept} times the name was there, and it stayed")


def at_any_moment():
    for words, text in CASES:
        kept = cuts = 0
        for _ in range(ROUNDS):
            service = prepare(text)
            child = started("host-a", service, text)
            time.sleep(random.uniform(0, 0.06))
            with contextlib.suppress(ProcessLookupError):
                os.killpg(child, signal.SIGKILL)
            cuts += ended(child) == -1
            time.sleep(0.05)  # what the kernel had sent already
            kept += after_a_cut(f"{words}, cut at any moment", service, text)
        check(cuts > ROUNDS // 10, f"{words}: only {cuts} of {ROUNDS} were cut off")
        print(f"ok: {words}: cut off at any moment, {cuts} of {ROUNDS} times; {kept} times the name was there, and it stayed")


together()
at_each_step()
at_any_moment()
