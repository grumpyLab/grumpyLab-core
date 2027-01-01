# Converge the DHCP Servers

**Kind:** runbook  
**Audience:** Operators  
**Last updated:** 2026-12-31

The DHCP servers are the hosts in the inventory group `dhcp_servers`. Each one's range and reservations come from the configuration, by hostname or label ([the role](../../orchestration/ansible/roles/udhcpd_server/README.md)). Converging them is Tier 3.

Run from the core, with `GRUMPYLAB_CONFIG_DIR` naming the configuration.

1. Preview, which changes nothing and shows the rendered files:
   ```bash
   scripts/toolbox make dhcp-server-converge ANSIBLE_CHECK=1
   ```
2. Converge one server, and do step 3 for it before you take the next one:
   ```bash
   scripts/toolbox make dhcp-server-converge LIMIT=<host>
   ```
3. Check on that server: `systemctl is-active udhcpd` prints `active`. A client gets a lease from the server's range, and the server logs it.

**If a step fails:** the role stops before it installs anything when the ranges or reservations are wrong; the message names the server. Fix the configuration and run step 1 again.

**To go back** on one server: `sudo systemctl disable --now udhcpd` there.
