# Test Proxmox VE Updates

**Kind:** runbook (in review)  
**Status:** Written 2026-12-12, not yet run in full  
**Intended path:** `docs/runbooks/test-proxmox-patches.md`  
**Last updated:** 2026-12-14  
**Audience:** Agents, operators  
**Scope:** The weekly update test on the sandbox host, its record, and what the real Proxmox nodes take from it. Patching those nodes is not part of it

The test runs weekly; the rules are in the [technical specification](../technical-specification.md#patch-test).

## Run the test

Once a week, and at once for an urgent security fix. `make sandbox-list` says when it is due. Nothing starts it by itself yet.

```bash
scripts/toolbox make sandbox-host-patch-test
```

For an urgent security fix:

```bash
scripts/toolbox make sandbox-host-patch-test PATCH_TEST_ARGS=--urgent
```

It is Tier 2, needs no confirmation, and takes longer than a foreground command may run, so start it in the background. It starts the host if that is off.

| Step | What it proves |
|---|---|
| `check` | Nobody uses the host, and its outer firewall is as configured. Otherwise nothing starts |
| `update` | Every package updates, the host reboots, and Proxmox VE answers again |
| `converge` | Our configuration still applies, and a second run changes nothing |
| `template` | A template can be built, tested and promoted |
| `validate` | The [checks of a real node](../../orchestration/ansible/playbooks/validate-proxmox.yml) pass, the services run, the newest kernel is the running one, and a template survives a dump and a restore, as in replication |
| `guest` | A guest can be created, used and removed |

**Other sessions:** from the update until the reboot the host takes no new commands. `sandbox-up` in another session waits up to 10 minutes.

## The record

The test writes one file per day to the configuration's `metadata/config/private/proxmox/patch-sets/`. **Commit it in a pull request,** also after a failure.

| Field | Meaning |
|---|---|
| `result`, `failed_step` | `passed`, or `failed` and where |
| `production_from` | Real nodes may get this set from then on: 7 days after the test, 24 hours if urgent |
| `pveversion` | Proxmox VE and the running kernel |
| `changed` | What is different from the last set that passed |
| `packages` | Every installed package with its exact version |

## When it fails

1. Read the output. If the cause was something else, such as a download that failed, run the test again. It replaces the day's record.
2. If the update broke the host, commit the record and [rebuild the host](../agent-sandbox.md#rebuild-the-sandbox-host). Don't repair it by hand.
3. Real nodes stay on the last set that passed.

A [reset](../agent-sandbox.md#reset-and-rebuild) also brings the old packages back. Run the test again after one.

## What the real nodes take from it

`scripts/proxmox-patch-apply` installs a set on one node. Run it with `--check` first: it reads the node and shows what it would take, and changes nothing but the package lists.

```bash
scripts/toolbox python3 scripts/proxmox-patch-apply <node> --check
scripts/toolbox python3 scripts/proxmox-patch-apply <node>             # Tier 3: installs
scripts/toolbox python3 scripts/proxmox-patch-apply --sandbox --check  # the sandbox host, Tier 2
```

- **Which set:** the newest one with `result: passed` whose `production_from` is over. Never a newer version than in that set.
- **How:** for each package that the node has, the version from `packages`, as in `apt-get install <name>=<version>`, with `--no-remove` and no downgrade. A package that the set doesn't have is reported, not updated. One that is already newer on the node is reported and left alone.
- **Approval:** on a real node it asks for the node's name at the terminal before it installs, so it runs only with a person there. `--check` and `--sandbox` don't ask.
- **Afterwards** it reads the node again. Any package that differs from the set, a new dependency included, fails the run: don't go on to the next node. It doesn't reboot.
- **Order:** one node at a time, each its own Tier 3 approval, with a reboot and checks in between: the node whose guests matter least first, and the one with the most critical guests last (in the [example lab](../example-lab.yaml) `node03`, `node02`, `node01`). Before a node that runs a firewall of the pair, check which one is active.
- **Before each node:** recent, complete backups of its VMs.
- **How often:** monthly.

**What the test can't show:** the sandbox host is a VM. Problems with real hardware, drivers, network cards and disks appear only on the real nodes, so the first node is a test too.

**Old versions can be gone.** Proxmox's package source keeps them. Debian's keeps only the newest of each release, so after 7 days an exact Debian version may no longer be there. Until a mirror or snapshot source is chosen, such a package waits for the next set: the command lists it as waiting.
