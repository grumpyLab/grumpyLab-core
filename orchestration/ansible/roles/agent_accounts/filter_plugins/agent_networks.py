"""Faults in a list of addresses that sshd's from= is to take (the agent_accounts role).

sshd reads one wrong entry as a reason to refuse the key from everywhere, also from the good
addresses beside it. And Jinja joins a bare string letter by letter: from="1,9,2,.,0".
scripts/agent_access_config.py checks the same in the configuration; tests hold both together.
"""

import ipaddress
import re

# Python also takes a netmask (/255.255.255.0) and a zone (%eth0) for a network; sshd doesn't.
SSHD_NETWORK = re.compile(r"[0-9A-Fa-f:.]+(/(0|[1-9][0-9]{0,2}))?")


def network_faults(value, prefix=False):
    """What is wrong with a list of networks; an empty list means nothing. `prefix`: each needs its /N."""
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        return ["not a list (write [192.0.2.10/32], with brackets)"]
    if not value:
        return ["empty"]
    faults = []
    for entry in value:
        try:
            if not SSHD_NETWORK.fullmatch(str(entry)):
                raise ValueError
            ipaddress.ip_network(str(entry))  # strict: 192.0.2.10/24 has host bits set
        except ValueError:
            faults.append(f"{entry} is not a network")
            continue
        if prefix and "/" not in str(entry):
            faults.append(f"{entry} needs a prefix, such as /32")
    return faults


class FilterModule:
    def filters(self):
        return {"network_faults": network_faults}
