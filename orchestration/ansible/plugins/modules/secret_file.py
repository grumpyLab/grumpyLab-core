#!/usr/bin/python
"""Write a file that holds a secret, so that the secret is nowhere else on the way.

Ansible's copy and template put what they write into a temporary file first, on the controller and in the home of the login
on the host, and a run that is killed leaves it there. This module takes the content with its arguments, which go through
the connection's standard input (pipelining, ansible.cfg), and writes a new file beside the old one, with the owner and the
mode that the file gets. If it is killed, that file stays in the secret's own folder, and the next run replaces it.

    - name: Write the key
      secret_file:
        path: /etc/service/key
        content: "{{ lookup('ansible.builtin.template', 'key.j2') | b64encode }}"
        owner: root
        group: root
        mode: "0600"
      no_log: true

The folder must be there. A link at the path is refused, never followed or replaced. Without an owner or a group the file
keeps the one it has, and a new one belongs to the login. A task still needs no_log: a template's error can show a value.
"""

import base64
import binascii
import grp
import os
import pwd
import stat

from ansible.module_utils.basic import AnsibleModule


def current(path):
    """(content, user, group, mode) of a plain file, or None."""
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    with os.fdopen(handle, "rb") as file:
        found = os.fstat(handle)
        return file.read(), found.st_uid, found.st_gid, stat.S_IMODE(found.st_mode)


def write(path, content, user, group, mode):
    folder, name = os.path.split(path)
    beside = os.path.join(folder, f".{name}.part")
    try:
        os.unlink(beside)
    except FileNotFoundError:
        pass
    handle = os.open(beside, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(handle, "wb") as file:
            os.fchown(handle, user, group)
            os.fchmod(handle, mode)
            file.write(content)
            file.flush()
            os.fsync(handle)
        os.rename(beside, path)
    except OSError:
        os.unlink(beside)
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
    })
    path, owner, group = (module.params[key] for key in ("path", "owner", "group"))
    try:
        content = base64.b64decode(module.params["content"], validate=True)
    except (binascii.Error, ValueError):
        module.fail_json(msg=f"{path}: the content must be given in base64 (b64encode)")
    try:
        there = current(path)
        user = number(owner, lambda name: pwd.getpwnam(name).pw_uid) if owner else there[1] if there else os.geteuid()
        members = number(group, lambda name: grp.getgrnam(name).gr_gid) if group else there[2] if there else os.getegid()
        wanted = (content, user, members, int(module.params["mode"], 8))
        changed = there != wanted
        if changed and not module.check_mode:
            write(path, *wanted)
    except KeyError:
        # A preview comes here before the run that makes the account.
        if module.check_mode:
            module.exit_json(changed=True, path=path)
        module.fail_json(msg=f"{path}: no such user or group on this host: {owner}, {group}")
    except OSError as error:
        module.fail_json(msg=f"{path}: {error.strerror}")
    module.exit_json(changed=changed, path=path)


if __name__ == "__main__":
    main()
