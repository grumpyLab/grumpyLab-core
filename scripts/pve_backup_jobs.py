"""What it takes to give a Proxmox node the backup jobs of the configuration (scripts/pve-backup-jobs).

  pve-backup-jobs NODE [--file FILE] < live.json

Reads what the node has as JSON on standard input, {"jobs": [...], "vms": [...], "storages": [...]},
as `pvesh get` gives /cluster/backup, /cluster/resources --type vm and /nodes/NODE/storage, and
compares the jobs with metadata/config/private/proxmox/backup-jobs.yaml. Prints JSON:

  add        the pvesh calls that create jobs or change them without a VM losing one, each with why
  take_out   the calls that take a VM out of a job or switch a job off. They may run only when every
             call in add has worked: then a run that stops halfway leaves a VM in two jobs, never in none
  refuse     why nothing may be changed: a job names a VM or a storage that the node doesn't have, or
             a setting Proxmox doesn't know, or a permanent VM that is backed up today would be in no
             job afterwards
  schedules  each configured schedule, for Proxmox to check before the first change
  left       jobs that only the node has. They are never removed: that is done by hand
  no_job     permanent VMs that are in no job afterwards

It connects to nothing. orchestration/ansible/playbooks/set-proxmox-backup-jobs.yml
runs the calls (docs/specifications/technical-specification.md#backup-jobs).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys

from checkout_paths import tree
from pve_backup_check import JOBS, CheckError, drift, load, vmids


MODES = {"snapshot", "suspend", "stop"}
COMPRESSIONS = {"0", "1", "gzip", "lzo", "zstd"}
# Proxmox creates a job with a longer ID, but then refuses to delete it.
JOB_ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]{1,49}")


def options(job: dict, vms: list[int] | None = None) -> list[str]:
    """The job's settings as pvesh options: the ones pve-backup-check compares."""
    values = {
        "vmid": ",".join(str(vm) for vm in (job["vms"] if vms is None else vms)),
        "schedule": job["schedule"],
        "storage": job["storage"],
        "mode": job.get("mode"),
        "compress": job.get("compress"),
        "enabled": "1" if job.get("enabled", True) else "0",
        "prune-backups": f"keep-last={job['keep_last']}",
    }
    return [part for key, value in values.items() if value is not None for part in (f"--{key}", str(value))]


def yes(value) -> bool:
    return str(value if value is not None else 0) in ("1", "True", "true")


def covered(job: dict, vms: list[dict]) -> set[int]:
    """The VMs a live job backs up: its list, or every VM on the node, or a pool's, less the excluded ones."""
    if not yes(job.get("enabled", 1)):
        return set()  # switched off, it backs up nothing
    if yes(job.get("all")):
        found = {int(vm["vmid"]) for vm in vms}
    elif job.get("pool"):
        found = {int(vm["vmid"]) for vm in vms if vm.get("pool") == job["pool"]}
    else:
        return set(vmids(job.get("vmid")))
    return found - set(vmids(job.get("exclude")))


def wrong_settings(node: str, job: dict, storages: list[dict]) -> list[str]:
    found = []
    if not JOB_ID.fullmatch(str(job["id"])):
        found.append(f"job {job['id']}: an ID is a letter, then letters, digits, - and _, 50 characters at most")
    storage = next((entry for entry in storages if entry.get("storage") == job["storage"]), None)
    if storage is None:
        found.append(f"job {job['id']} names the storage {job['storage']}, which {node} doesn't have")
    elif not yes(storage.get("enabled", 1)) or not yes(storage.get("active", 1)):
        found.append(f"job {job['id']}: the storage {job['storage']} is switched off or not reachable on {node}")
    elif "backup" not in str(storage.get("content") or "").split(","):
        found.append(f"job {job['id']}: the storage {job['storage']} is not meant for backups on {node}")
    for key, allowed in (("mode", MODES), ("compress", COMPRESSIONS)):
        if job.get(key) is not None and str(job[key]) not in allowed:
            found.append(f"job {job['id']}: {key} {job[key]!r} is none of {', '.join(sorted(allowed))}")
    if not isinstance(job["keep_last"], int) or isinstance(job["keep_last"], bool) or job["keep_last"] < 1:
        found.append(f"job {job['id']}: keep_last {job['keep_last']!r} is no number from 1 up")
    if not job["vms"]:
        found.append(f"job {job['id']} names no VM")
    return found


def plan(node: str, wanted: dict, live: list[dict], vms: list[dict], storages: list[dict]) -> dict:
    jobs = wanted["nodes"].get(node)
    if not jobs:
        raise CheckError(f"no backup job is configured for {node}")
    live = [job for job in live if not job.get("node") or job.get("node") == node]
    vms = [vm for vm in vms if vm.get("node", node) == node]
    # Another job type (a replication or realm sync) is not in /cluster/backup, so every entry is a vzdump job.
    by_id = {job.get("id"): job for job in live}
    add, take_out = [], []
    for job in jobs:
        have = by_id.get(job["id"])
        differences = drift(node, [job], [have] if have else [])
        if not differences:
            continue
        if have is None:
            argv = ["pvesh", "create", "/cluster/backup", "--id", job["id"], "--node", node, *options(job)]
            if job.get("comment"):
                argv += ["--comment", job["comment"]]
            add.append({"argv": argv, "why": differences})
            continue
        path = f"/cluster/backup/{job['id']}"
        for key in ("all", "pool"):
            if have.get(key):
                what = "every VM on the node" if key == "all" else f"the pool {have[key]}"
                differences.append(f"NARROWED {node}: job {job['id']} covers {what} today, a VM made later "
                                   "included; afterwards only the listed ones")
        now = covered(have, vms)
        extra = now - set(job["vms"]) if job.get("enabled", True) else now
        if not extra:
            add.append({"argv": ["pvesh", "set", path, *options(job)], "why": differences})
            continue
        # First everything but the loss: the job keeps its VMs, and runs, until every other job has what it needs.
        first = {**job, "enabled": True}
        add.append({"argv": ["pvesh", "set", path, *options(first, sorted(now | set(job["vms"])))], "why": differences})
        gone = "switched off" if not job.get("enabled", True) else f"without {', '.join(map(str, sorted(extra)))}"
        take_out.append({"argv": ["pvesh", "set", path, *options(job)], "why": [f"LAST {node}: job {job['id']} {gone}"]})
    left = [job for job in live if job.get("id") not in {job["id"] for job in jobs}]

    exists = {int(vm["vmid"]) for vm in vms}
    permanent = (exists - {int(vm["vmid"]) for vm in vms if yes(vm.get("template"))}
                 - set(wanted["not_permanent"].get(node, {})))
    refuse = [problem for job in jobs for problem in wrong_settings(node, job, storages)]
    refuse += [f"job {job['id']} names VM {vm}, which {node} doesn't have"
               for job in jobs for vm in job["vms"] if vm not in exists]
    today = {vm for job in live for vm in covered(job, vms)}
    after = {vm for job in jobs if job.get("enabled", True) for vm in job["vms"]}
    after |= {vm for job in left for vm in covered(job, vms)}
    for vm in sorted((today - after) & permanent):
        refuse.append(f"VM {vm} is backed up today and would be in no job afterwards; "
                      "put it in a job, or list it under not_permanent with its reason")
    names = {int(vm["vmid"]): vm.get("name") for vm in vms}
    return {"add": add, "take_out": take_out, "refuse": refuse,
            "schedules": sorted({str(job["schedule"]) for job in jobs}),
            "left": [str(job.get("id")) for job in left],
            "no_job": [f"{vm} ({names[vm]})" if names.get(vm) else str(vm) for vm in sorted(permanent - after)]}


def main(argv: list[str], *, stdin=None, out=print) -> int:
    parser = argparse.ArgumentParser(prog="pve-backup-jobs", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("node")
    parser.add_argument("--file", type=Path, help="another job file than the configuration's")
    args = parser.parse_args(argv)
    try:
        data = json.load(stdin or sys.stdin)
        result = plan(args.node, load(args.file or tree() / JOBS), data["jobs"], data["vms"], data["storages"])
    except (CheckError, KeyError, TypeError, ValueError) as exc:
        print(f"pve-backup-jobs: {exc if isinstance(exc, CheckError) else f'cannot read the node: {exc!r}'}", file=sys.stderr)
        return 2
    out(json.dumps(result))
    return 0
