#!/usr/bin/python
"""Write a file that holds a secret, so that the secret is nowhere else on the way.

Ansible's copy and template put what they write into a temporary file first, on the controller and in the home of the login
on the host, and a run that is killed leaves it there. This module takes the content with its arguments, which go through
the connection's standard input (pipelining, ansible.cfg), and writes a new file beside the old one, with the owner and the
mode that the file gets. If it is killed, that file stays in the secret's own folder. The next run removes it, whether or
not the secret itself has changed, and a preview names it: both count as a change.

    - name: Write the key
      secret_file:
        path: /etc/service/key
        content: "{{ lookup('ansible.builtin.template', 'key.j2') | b64encode }}"
        owner: root
        group: root
        mode: "0600"
      no_log: true

- mode: four digits in quotes, the first a 0. Without quotes YAML reads 0640 as another number, 416. It gives others
  nothing; readable_by_others: true allows them to read, for a file beside the secret that is none, such as a public key.
- The folder must be there. What is at the path must be a plain file: a link, a pipe or a device is refused, a link neither
  followed nor replaced. A folder on the way that is a link is followed, as copy does.
- Without an owner or a group the file keeps the one it has, and a new one belongs to the login.
- A task still needs no_log: a template's error can show a value.
"""

import base64
import binascii
import errno
import grp
import os
import pwd
import re
import stat

from ansible.module_utils.basic import AnsibleModule


class Refused(Exception):
    """What is at the path, or what was asked for, isn't written over or done. The message has no content."""


def permissions(mode, readable_by_others):
    """The mode as a number."""
    if not re.fullmatch(r"0[0-7]{3}", mode):
        raise Refused(f"the mode must be four digits in quotes, the first a 0, such as '0600', and not {mode}. Without quotes YAML reads "
                      "0640 as another number")
    if mode[3] != "0" and not (readable_by_others and mode[3] == "4"):
        raise Refused(f"the mode {mode} gives rights to every account. For a file that is no secret, readable_by_others allows them to read it")
    return int(mode, 8)


def current(path):
    """(content, user, group, mode) of a plain file, or None."""
    try:
        # O_NONBLOCK: opening a pipe that nobody writes to would wait for ever.
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise Refused("it is a link, which is neither followed nor replaced") from None
        if error.errno == errno.ENXIO:
            raise Refused("it isn't a plain file") from None
        raise
    try:
        found = os.fstat(handle)
        if not stat.S_ISREG(found.st_mode):
            raise Refused("it isn't a plain file")
        with os.fdopen(handle, "rb", closefd=False) as file:
            return file.read(), found.st_uid, found.st_gid, stat.S_IMODE(found.st_mode)
    finally:
        os.close(handle)


def beside(path):
    """Where the new file is written, and what a killed run leaves."""
    folder, name = os.path.split(path)
    return os.path.join(folder, f".{name}.part")


def write(path, content, user, group, mode):
    part = beside(path)
    handle = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(handle, "wb") as file:
            os.fchown(handle, user, group)
            os.fchmod(handle, mode)
            file.write(content)
            file.flush()
            os.fsync(handle)
        os.rename(part, path)
    except OSError:
        os.unlink(part)
        raise


def number(name, find):
    """The number of a user or a group, which may be given as a number that has no name on this host."""
    return int(name) if name.isdigit() else find(name)


def main():
    module = AnsibleModule(supports_check_mode=True, argument_spec={
        "path": {"type": "path", "required": True},
        "content": {"type": "str", "required": True, "no_log": True},  # in base64, as slurp gives it
        "owner": {"type": "str"},
        "group": {"type": "str"},
        "mode": {"type": "str", "required": True},
        "readable_by_others": {"type": "bool", "default": False},
    })
    path, owner, group = (module.params[key] for key in ("path", "owner", "group"))
    try:
        content = base64.b64decode(module.params["content"], validate=True)
    except (binascii.Error, ValueError):
        module.fail_json(msg=f"{path}: the content must be given in base64 (b64encode)")
    try:
        # Before anything that can stop the run: what is left may hold a secret, whatever becomes of the file.
        left = os.path.lexists(beside(path))
        if left:
            if not module.check_mode:
                os.unlink(beside(path))
            # A warning is shown in spite of no_log, and it has no content.
            module.warn(f"{beside(path)}: left by a run that was killed, and may hold the secret; "
                        f"{'a run removes it' if module.check_mode else 'it was removed'}")
        mode = permissions(module.params["mode"], module.params["readable_by_others"])
        there = current(path)
        user = number(owner, lambda name: pwd.getpwnam(name).pw_uid) if owner else there[1] if there else os.geteuid()
        members = number(group, lambda name: grp.getgrnam(name).gr_gid) if group else there[2] if there else os.getegid()
        wanted = (content, user, members, mode)
        if there != wanted and not module.check_mode:
            write(path, *wanted)
    except Refused as refused:
        module.fail_json(msg=f"{path}: {refused}")
    except KeyError:
        # A preview comes here before the run that makes the account.
        if module.check_mode:
            module.exit_json(changed=True, path=path)
        module.fail_json(msg=f"{path}: no such user or group on this host: {owner}, {group}")
    except OSError as error:
        module.fail_json(msg=f"{error.filename or path}: {error.strerror}")
    module.exit_json(changed=left or there != wanted, path=path)


if __name__ == "__main__":
    main()
