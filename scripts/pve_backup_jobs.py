"""What it takes to give a Proxmox node the backup jobs of the configuration (scripts/pve-backup-jobs).

  pve-backup-jobs NODE [--file FILE] < live.json

Reads what the node has as JSON on standard input, {"jobs": [...], "vms": [...]}, as
`pvesh get /cluster/backup` and `pvesh get /cluster/resources --type vm` give it, and
compares the jobs with metadata/config/private/proxmox/backup-jobs.yaml. Prints JSON:

  commands  the pvesh calls that create or change jobs, each with why
  refuse    why nothing may be changed: a job names a VM that the node doesn't have, or a
            permanent VM that is backed up today would be in no job afterwards
  left      jobs that only the node has. They are never removed: that is done by hand

It connects to nothing. orchestration/ansible/playbooks/set-proxmox-backup-jobs.yml
runs the commands (docs/technical-specification.md#backup-jobs).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from checkout_paths import tree
from pve_backup_check import JOBS, CheckError, drift, load, vmids


def options(job: dict) -> list[str]:
    """The job's settings as pvesh options: the ones pve-backup-check compares."""
    values = {
        "vmid": ",".join(str(vm) for vm in job["vms"]),
        "schedule": job["schedule"],
        "storage": job["storage"],
        "mode": job.get("mode"),
        "compress": job.get("compress"),
        "enabled": "1" if job.get("enabled", True) else "0",
        "prune-backups": f"keep-last={job['keep_last']}",
    }
    return [part for key, value in values.items() if value is not None for part in (f"--{key}", str(value))]


def plan(node: str, wanted: dict, live: list[dict], vms: list[dict]) -> dict:
    jobs = wanted["nodes"].get(node)
    if not jobs:
        raise CheckError(f"no backup job is configured for {node}")
    live = [job for job in live if not job.get("node") or job.get("node") == node]
    # Another job type (a replication or realm sync) is not in /cluster/backup, so every entry is a vzdump job.
    ids = {job.get("id") for job in live}
    configured = {job["id"] for job in jobs}
    commands = []
    for job in jobs:
        differences = drift(node, [job], [entry for entry in live if entry.get("id") == job["id"]])
        if not differences:
            continue
        if job["id"] in ids:
            argv = ["pvesh", "set", f"/cluster/backup/{job['id']}", *options(job)]
        else:
            argv = ["pvesh", "create", "/cluster/backup", "--id", job["id"], "--node", node, *options(job)]
            if job.get("comment"):
                argv += ["--comment", job["comment"]]
        commands.append({"argv": argv, "why": differences})
    left = [job for job in live if job.get("id") not in configured]

    exists = {int(vm["vmid"]) for vm in vms if vm.get("node", node) == node}
    templates = {int(vm["vmid"]) for vm in vms if int(vm.get("template") or 0)}
    refuse = [f"job {job['id']} names VM {vm}, which {node} doesn't have"
              for job in jobs for vm in job["vms"] if vm not in exists]
    # A job that is switched off backs up nothing, so it counts as none.
    today = {vm for job in live if int(job.get("enabled", 1)) for vm in vmids(job.get("vmid"))}
    after = {vm for job in jobs if job.get("enabled", True) for vm in job["vms"]}
    after |= {vm for job in left if int(job.get("enabled", 1)) for vm in vmids(job.get("vmid"))}
    for vm in sorted((today - after) & exists - templates - set(wanted["not_permanent"].get(node, {}))):
        refuse.append(f"VM {vm} is backed up today and would be in no job afterwards; "
                      "put it in a job, or list it under not_permanent with its reason")
    return {"commands": commands, "refuse": refuse, "left": [str(job.get("id")) for job in left]}


def main(argv: list[str], *, stdin=None, out=print) -> int:
    parser = argparse.ArgumentParser(prog="pve-backup-jobs", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("node")
    parser.add_argument("--file", type=Path, help="another job file than the configuration's")
    args = parser.parse_args(argv)
    try:
        data = json.load(stdin or sys.stdin)
        result = plan(args.node, load(args.file or tree() / JOBS), data["jobs"], data["vms"])
    except (CheckError, KeyError, TypeError, ValueError) as exc:
        print(f"pve-backup-jobs: {exc if isinstance(exc, CheckError) else f'cannot read the node: {exc!r}'}", file=sys.stderr)
        return 2
    out(json.dumps(result))
    return 0
