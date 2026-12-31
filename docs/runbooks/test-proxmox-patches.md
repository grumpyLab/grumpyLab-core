# Test Proxmox VE Updates

**Kind:** runbook  
**Audience:** Operator  
**Last updated:** 2026-12-23  
**Status:** Active runbook  
**Scope:** Installing a tested set of Proxmox VE updates on the real nodes, and what to do when the weekly test or an install fails

The updates are tested on the sandbox host first, usually by an agent. What the test proves, which set a node may get and how the install works: [technical specification, the weekly patch test](../specifications/technical-specification.md#patch-test). Names here are those of the [example lab](../example-lab.yaml).

## Before you start

- **A set has passed.** The newest file in the configuration's `metadata/config/private/proxmox/patch-sets/` says `result: passed`, and the time in `production_from` is over: 7 days after the test, or 24 hours for an urgent security fix.
- **Is a test due?** `make sandbox-list` says so. You can run it yourself with `scripts/toolbox make sandbox-host-patch-test`, and with `PATCH_TEST_ARGS=--urgent` for an urgent security fix. Commit the record it writes in a pull request.
- **An elevated-access grant is open on the node,** for the check after the reboot: `make agent-access-sudo-grant` ([rule](../specifications/access-specification.md#elevated-access)).

<a id="what-the-real-nodes-take-from-it"></a>
## Update the nodes (Tier 3, monthly)

One node at a time, and each needs its own approval. Start with the node whose guests matter least, and end with the one that has the most critical guests: in the example lab `node03`, `node02`, `node01`.

1. **Check the backups:** every VM on the node has a recent, complete one.
2. **Before a node that runs a firewall of the pair,** check which firewall is active.
3. **See what the node would take.** This changes nothing but the package lists:

   ```bash
   scripts/toolbox python3 scripts/proxmox-patch-apply node03 --check
   ```

4. **Install it.** It asks for the node's name:

   ```bash
   scripts/toolbox python3 scripts/proxmox-patch-apply node03
   ```

5. **Reboot the node.** The command doesn't.
6. **Check the node:** `make ansible-validate-proxmox PROXMOX_LIMIT=node03` passes, and its guests run.
7. **Go on to the next node** only when both are right.

## When it fails

| What failed | What to do |
|---|---|
| The test, because of something else, such as a download | Run it again. It replaces the day's record |
| The test, and the sandbox host is broken | Commit the record and [rebuild the host](agent-sandbox.md#rebuild-the-sandbox-host). Don't repair it by hand. The nodes stay on the last set that passed |
| The install says that the node differs from the set | Don't go on to the next node. Read which packages differ |
| The install did not finish | Read the output, then run it with `--check` |
| `--check` lists a package as waiting | Its exact version is no longer in Debian's package source. It waits for the next set |
