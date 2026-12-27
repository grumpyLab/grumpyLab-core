#!/usr/bin/python
"""Write one file of a DNSSEC signing key, so that the key is nowhere else on the way.

Ansible's copy module puts what it writes into a temporary file first, on the controller and in the home of the login on the
host, and a run that is killed leaves it there. This module takes the content with its arguments, which go through the
connection's standard input (pipelining, ansible.cfg), and writes a new file beside the old one, with the owner and the mode
that the key gets. If it is killed, that file stays in the key's own folder, and the next run replaces it.
"""

import base64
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
    with os.fdopen(handle, "wb") as file:
        os.fchown(handle, user, group)
        os.fchmod(handle, mode)
        file.write(content)
        file.flush()
        os.fsync(handle)
    os.rename(beside, path)


def main():
    module = AnsibleModule(supports_check_mode=True, argument_spec={
        "path": {"type": "path", "required": True},
        "content": {"type": "str", "required": True, "no_log": True},  # in base64, as slurp gives it
        "owner": {"type": "str", "required": True},
        "group": {"type": "str", "required": True},
        "mode": {"type": "str", "required": True},
    })
    path = module.params["path"]
    wanted = (base64.b64decode(module.params["content"]), pwd.getpwnam(module.params["owner"]).pw_uid,
              grp.getgrnam(module.params["group"]).gr_gid, int(module.params["mode"], 8))
    try:
        changed = current(path) != wanted
        if changed and not module.check_mode:
            write(path, *wanted)
    except OSError as error:
        module.fail_json(msg=f"{path}: {error.strerror}")
    module.exit_json(changed=changed, path=path)


if __name__ == "__main__":
    main()
