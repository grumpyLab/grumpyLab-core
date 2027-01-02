#!/usr/bin/python
"""Whether a service has read its files since they last changed. It changes nothing itself, and a preview looks too.

A role writes a file and notes the restart with `notify`, which Ansible runs later. A run that stops in between loses it: the next one
finds the file as it should be and notes nothing. This task after the files notes it then. In a run that wrote them it notes the same
handler once more, which still runs once.

    - name: Look whether sshguard has read its files
      unread_files:
        unit: sshguard
        files: [/etc/sshguard/whitelist]
      notify: Restart sshguard

- files: what the service reads. One that isn't there counts as read. A folder is newer when a file came into it or left it.
- unit: compared with its last start, or with reload: true also with its last reload through systemd. A unit that doesn't run has nothing
  to read again.
- than: for what no unit's start shows: files that are made from `files`. The newest counts. Without any, everything is unread.
"""

import datetime
import os

from ansible.module_utils.basic import AnsibleModule


def since(text):
    """systemd's "Fri 2027-01-01 21:47:15.123456 UTC" in seconds."""
    moment = datetime.datetime.strptime(" ".join(text.split()[1:3]), "%Y-%m-%d %H:%M:%S.%f")
    return moment.replace(tzinfo=datetime.timezone.utc).timestamp()


def main():
    module = AnsibleModule(supports_check_mode=True, required_one_of=[("unit", "than")], argument_spec={
        "files": {"type": "list", "elements": "path", "required": True}, "unit": {"type": "str"},
        "reload": {"type": "bool", "default": False}, "than": {"type": "list", "elements": "path", "default": []}})
    unit, than = module.params["unit"], [path for path in module.params["than"] if os.path.exists(path)]
    read = [os.stat(path).st_mtime for path in than]
    if unit:
        since_when = "StateChangeTimestamp" if module.params["reload"] else "ActiveEnterTimestamp"
        _, out, _ = module.run_command(["systemctl", "show", "--timestamp=us+utc", "-p", "ActiveState", "-p", since_when, unit], check_rc=True)
        now = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
        if now.get("ActiveState") in ("active", "reloading"):
            read.append(since(now[since_when]))
        elif not read:
            module.exit_json(changed=False, unread=[])
    unread = [path for path in module.params["files"] if os.path.exists(path) and os.stat(path).st_mtime > max(read, default=0)]
    module.exit_json(changed=bool(unread), unread=unread)


if __name__ == "__main__":
    main()
