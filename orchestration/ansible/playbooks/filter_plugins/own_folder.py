"""Whether a file lies in a folder of its own, which a task may close for everybody but root.

playbooks/tasks/certificates-dns-token.yml sets the folder of its file to 0700. For a file directly in /etc that would close
/etc for every login and service of the host. The task asks here before it changes anything, and scripts/config_check.py asks
the same of the configuration.
"""

from __future__ import annotations

from pathlib import PurePosixPath
import re

# Folders below the first level that others need too. The first level, such as /etc, /opt and /srv, is always shared.
SHARED = re.compile(r"/(home/[^/]+|usr/.*|etc/(cron\.\w+|default|pam\.d|profile\.d|ssh|ssl(/\w+)?|sudoers\.d|systemd(/.*)?|containers(/.*)?)"
                    r"|run/(lock|systemd|user)|var/(cache|lib|lock|log|mail|run|spool|tmp|www)|dev/shm)")


def shared_folder(file: str) -> str:
    """The shared folder that the file lies in, or an empty text when it has a folder of its own."""
    path = PurePosixPath(str(file))
    if not path.is_absolute() or ".." in path.parts:
        return "an unclear place"
    folder = "/" + str(path.parent).lstrip("/")
    return folder if len(path.parent.parts) <= 2 or SHARED.fullmatch(folder) else ""


class FilterModule:
    def filters(self):
        return {"shared_folder": shared_folder}
