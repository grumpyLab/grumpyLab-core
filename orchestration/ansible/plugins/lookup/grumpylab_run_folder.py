"""Lookup plugin: a private folder of this Ansible run, for its shared SSH connections.

    ansible_control_path_dir: "{{ lookup('grumpylab_run_folder') }}"

Ansible keeps an SSH connection open for a minute and shares it, by default with
every run of the same login. The host's key is checked only when a connection is
opened, so a run that checks keys strictly keeps its connections to itself
(docs/specifications/technical-specification.md#ssh-host-keys-in-ansible-runs). The folder is the one that
Ansible makes for each run, mode 0700, and removes at its end; all tasks and
workers of a run get the same one. Only when that path is too long for a socket is it
a short one in /tmp, also mode 0700. No part of a run knows that it is the last to use
it, so the short one stays, empty once ssh has closed its connections after a minute.
"""

from __future__ import annotations

DOCUMENTATION = """
name: grumpylab_run_folder
short_description: A private folder of this Ansible run
description: Returns the folder that Ansible made for this run, or a short one of its own when that path is too long for a socket.
options: {}
"""

import hashlib  # noqa: E402
import os  # noqa: E402
import stat  # noqa: E402

from ansible import constants as C  # noqa: E402
from ansible.errors import AnsibleError  # noqa: E402
from ansible.plugins.lookup import LookupBase  # noqa: E402

# A socket's path has at most 107 characters on Linux and 103 on macOS. Ansible adds
# "/" and 10 characters, and ssh a "." and 16 more while it opens the connection.
MAX_FOLDER = 103 - 28


def run_folder(own: str, short: str = "/tmp") -> str:
    if len(os.fsencode(own)) <= MAX_FOLDER:
        return own
    # The run's name holds random characters, so nobody can guess this one.
    folder = f"{short}/ansible-{hashlib.sha256(own.encode()).hexdigest()[:20]}"
    try:
        os.mkdir(folder, 0o700)
    except FileExistsError:
        pass
    found = os.lstat(folder)
    if not stat.S_ISDIR(found.st_mode) or found.st_uid != os.geteuid() or stat.S_IMODE(found.st_mode) != 0o700:
        raise AnsibleError(f"{folder} is not a private folder of this login")
    return folder


class LookupModule(LookupBase):
    def run(self, terms, variables=None, **kwargs):
        # Not lookup('config', ...), which makes a new folder at each call.
        return [run_folder(C.DEFAULT_LOCAL_TMP)]
