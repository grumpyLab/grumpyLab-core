"""Check the Proxmox backup jobs and the age of every VM's newest backup (scripts/pve-backup-check).

  pve-backup-check [NODE ...]

Reads, as the Tier 1 identity (agent-ro, PVEAuditor), each node's backup jobs,
its VMs, its vzdump tasks with their logs and its qmdestroy and qmrestore tasks, and compares them with
metadata/config/private/proxmox/backup-jobs.yaml (docs/specifications/technical-specification.md#backup-jobs):

  STALE       a VM in a job whose newest finished backup is older than the job's max_age_days,
              or that has none although the task history reaches back that far
  NOT ITS OWN a VM in a job whose newest finished backup is of an earlier VM with the same number
  CAN'T TELL  a VM in a job with no finished backup in a task history shorter than max_age_days
  NO JOB      a permanent VM in no job: not a template and not listed in not_permanent for its node
  LISTED      a not_permanent entry whose VM doesn't exist on its node, or is in a job, so the list stays true
  DRIFT       a live job that differs from the configuration, or one that only one side has

The age comes from the tasks, not from the storage: PVEAuditor can't list backup
volumes (Proxmox shows one only with Datastore.Allocate on the storage, or
Datastore.AllocateSpace there and VM.Backup on its VM), so the storage's list is
empty for this identity. Sys.Audit, which PVEAuditor has, reads every task and its
log, where "Finished Backup of VM N" marks a backup that ended.

A backup is of an earlier VM when its number was destroyed after it and not
restored since. The times in a VM's own `meta` setting can't tell that: a clone
copies `ctime` from its template, and `rtime` is new after a restore, and at the
first change of a VM that is older than that field. A VM whose configuration was
removed by hand leaves no such task and isn't noticed.

It first lists the newest finished backup of every VM in a job, with its time.

It only reads, and prints names, numbers and dates. Exit 0: nothing found. 1: a
finding. 2: the configuration or a node could not be read.
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from pathlib import Path
from typing import Callable, Iterable

import yaml

from checkout_paths import tree
from proxmox_config import TIER1_IDENTITY, Config, ConfigError, node_api
from pve_api import ApiError

JOBS = Path("metadata/config/private/proxmox/backup-jobs.yaml")
PAGE = 500
FINISHED = re.compile(r"Finished Backup of VM (\d+)\b")
STORAGE = re.compile(r"starting new backup job: vzdump .*?--storage[ =](\S+)")


class CheckError(ValueError):
    pass


def load(path: Path) -> dict:
    """The jobs by node, with the defaults filled in, and the VMs that aren't permanent."""
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise CheckError(f"{path}: {exc}") from None
    defaults = data.get("defaults") or {}
    nodes: dict[str, list[dict]] = {}
    seen: set[str] = set()
    for index, raw in enumerate(data.get("jobs") or []):
        job = {**defaults, **raw}
        missing = [key for key in ("node", "id", "schedule", "vms", "keep_last", "max_age_days", "storage") if key not in job]
        if missing:
            raise CheckError(f"{path}: jobs[{index}] lacks {', '.join(missing)}")
        if job["id"] in seen:
            raise CheckError(f"{path}: job {job['id']} is listed twice")
        seen.add(job["id"])
        job["vms"] = sorted(int(vm) for vm in job["vms"])
        nodes.setdefault(job["node"], []).append(job)
    not_permanent: dict[str, dict[int, str]] = {}
    for index, entry in enumerate(data.get("not_permanent") or []):
        missing = [key for key in ("node", "vmid", "reason") if not (entry or {}).get(key)]
        if missing:
            raise CheckError(f"{path}: not_permanent[{index}] lacks {', '.join(missing)}")
        listed = not_permanent.setdefault(entry["node"], {})
        if int(entry["vmid"]) in listed:
            raise CheckError(f"{path}: not_permanent lists {entry['node']} {entry['vmid']} twice")
        listed[int(entry["vmid"])] = entry["reason"]
    return {"nodes": nodes, "not_permanent": not_permanent}


def prune(value) -> str:
    """prune-backups as one comparable text: "keep-last=2", whether the API sends text or a mapping."""
    if isinstance(value, dict):
        parts = [f"{key}={value[key]}" for key in sorted(value)]
    else:
        parts = sorted(part.strip() for part in str(value or "").split(",") if part.strip())
    return ",".join(parts)


def vmids(value) -> list[int]:
    return sorted(int(vm) for vm in str(value or "").split(",") if vm.strip())


def drift(node: str, wanted: list[dict], live: list[dict]) -> list[str]:
    """Each difference between the configured jobs of a node and its live jobs."""
    found = []
    live_by_id = {job.get("id"): job for job in live}
    for job in wanted:
        have = live_by_id.pop(job["id"], None)
        if have is None:
            found.append(f"DRIFT {node}: job {job['id']} is configured but not on the node")
            continue
        pairs = [
            ("vms", job["vms"], vmids(have.get("vmid"))),
            ("storage", job["storage"], have.get("storage")),
            ("mode", job.get("mode"), have.get("mode")),
            ("compress", job.get("compress"), have.get("compress")),
            ("enabled", bool(job.get("enabled", True)), bool(int(have.get("enabled", 1)))),
            ("keep", f"keep-last={job['keep_last']}", prune(have.get("prune-backups"))),
            ("schedule", job["schedule"], have.get("schedule")),
        ]
        for what, want, got in pairs:
            if want != got:
                found.append(f"DRIFT {node}: job {job['id']} {what} is {got!r}, configured {want!r}")
    for job_id in sorted(live_by_id, key=str):
        found.append(f"DRIFT {node}: job {job_id} is on the node but not configured")
    return found


def pages(get: Callable[[dict], list], params: dict) -> list:
    """Every entry of a list the API hands out in pages of start and limit."""
    entries: list = []
    while True:
        page = get({**params, "start": len(entries), "limit": PAGE}) or []
        entries += page
        if len(page) < PAGE:
            return entries


def finished_backups(log: list[dict]) -> tuple[str | None, set[int]]:
    """The storage a vzdump task wrote to, if its log names it, and the VMs whose backup finished."""
    storage, vms = None, set()
    for line in log:
        text = str(line.get("t", ""))
        if storage is None and (match := STORAGE.search(text)):
            storage = match.group(1)
        if match := FINISHED.search(text):
            vms.add(int(match.group(1)))
    return storage, vms


def task_history(api, node: str, since: int) -> tuple[int | None, dict[tuple[str | None, int], int]]:
    """The start of the oldest vzdump task the node remembers (None for none), and for each
    (storage, VM) the end of the newest task since `since` in which that VM's backup finished.
    A task whose log names no storage is keyed with None."""
    tasks = pages(lambda p: api.get(f"/nodes/{node}/tasks", p), {"typefilter": "vzdump", "source": "archive"})
    oldest = min((int(task["starttime"]) for task in tasks if task.get("starttime")), default=None)
    newest: dict[tuple[str | None, int], int] = {}
    for task in tasks:
        if int(task.get("starttime", 0)) < since or not task.get("upid"):
            continue
        ended = int(task.get("endtime") or task["starttime"])
        log = pages(lambda p: api.get(f"/nodes/{node}/tasks/{task['upid']}/log", p), {})
        storage, vms = finished_backups(log)
        for vm in vms:
            newest[(storage, vm)] = max(newest.get((storage, vm), 0), ended)
    return oldest, newest


def replaced(api, node: str) -> dict[int, int]:
    """For each VM number that was destroyed and not restored since, when the last destroy started."""
    last: dict[str, dict[int, int]] = {}
    for kind in ("qmdestroy", "qmrestore"):
        last[kind] = {}
        for task in pages(lambda p: api.get(f"/nodes/{node}/tasks", p), {"typefilter": kind, "source": "archive"}):
            # A task that ended with warnings did its work; any other status is an error.
            if str(task.get("status", "")).startswith(("OK", "WARNINGS")) and str(task.get("id", "")).isdigit():
                vmid = int(task["id"])
                last[kind][vmid] = max(last[kind].get(vmid, 0), int(task.get("starttime", 0)))
    return {vm: at for vm, at in last["qmdestroy"].items() if at > last["qmrestore"].get(vm, 0)}


def day(seconds: int) -> str:
    return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).strftime("%Y-%m-%d")


def freshness(node: str, jobs: list[dict], vms: list[dict], oldest: int | None,
              newest: dict[tuple[str | None, int], int], gone: dict[int, int], not_permanent: dict[int, str],
              now: dt.datetime) -> tuple[list[str], list[str]]:
    """The newest backup of each VM in a job, and the findings: STALE, NOT ITS OWN or CAN'T TELL for
    a VM in a job without a recent enough finished backup of its own; NO JOB for a permanent VM in
    none; LISTED for a not_permanent entry of this node that is gone or in a job.
    A task without a storage in its log counts for every storage. `gone` is from replaced()."""
    dates, found = [], []
    in_job: dict[int, dict] = {}
    for job in jobs:
        for vm in job["vms"]:
            in_job.setdefault(vm, job)
    names = {int(vm["vmid"]): vm.get("name", "") for vm in vms}
    for vm, job in sorted(in_job.items()):
        label = f"{vm} ({names[vm]})" if names.get(vm) else str(vm)
        limit = dt.timedelta(days=job["max_age_days"])
        ended = max(newest.get((job["storage"], vm), 0), newest.get((None, vm), 0))
        at = dt.datetime.fromtimestamp(ended, dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if ended else "none found"
        dates.append(f"BACKUP {node}: {label} {at}")
        if ended and ended <= gone.get(vm, 0):
            found.append(f"NOT ITS OWN {node}: {label} has no finished backup of its own: the newest, of {day(ended)}, "
                         f"is of the VM {vm} that was destroyed on {day(gone[vm])} (job {job['id']})")
        elif ended:
            age = now - dt.datetime.fromtimestamp(ended, dt.timezone.utc)
            if age > limit:
                found.append(f"STALE {node}: {label}'s newest finished backup is {age / dt.timedelta(days=1):.1f} days old, "
                             f"more than {job['max_age_days']} (job {job['id']})")
        elif oldest is not None and now - dt.datetime.fromtimestamp(oldest, dt.timezone.utc) >= limit:
            found.append(f"STALE {node}: {label} has no finished backup to {job['storage']} "
                         f"in the last {job['max_age_days']} days (job {job['id']})")
        else:
            history = f"reaches back only to {day(oldest)}" if oldest is not None else "is empty"
            found.append(f"CAN'T TELL {node}: {label} has no finished backup, and the task history {history}, "
                         f"less than {job['max_age_days']} days (job {job['id']})")
    for vm in sorted(vms, key=lambda vm: int(vm["vmid"])):
        vmid = int(vm["vmid"])
        if vmid in in_job or vmid in not_permanent or int(vm.get("template", 0)):
            continue
        found.append(f"NO JOB {node}: {vmid} ({vm.get('name', '')}) is in no backup job and not listed as not permanent")
    for vmid in sorted(not_permanent):
        if vmid in in_job:
            found.append(f"LISTED {node}: {vmid} is listed as not permanent but is in job {in_job[vmid]['id']}")
        elif vmid not in names:
            found.append(f"LISTED {node}: {vmid} is listed as not permanent but no longer exists on the node")
    return dates, found


def check_node(api, node: str, jobs: list[dict], not_permanent: dict[int, str],
               now: dt.datetime) -> tuple[list[str], list[str]]:
    live = [job for job in api.get("/cluster/backup") or [] if not job.get("node") or job.get("node") == node]
    vms = api.get(f"/nodes/{node}/qemu") or []
    window = max(job["max_age_days"] for job in jobs)
    oldest, newest = task_history(api, node, int((now - dt.timedelta(days=window)).timestamp()))
    dates, found = freshness(node, jobs, vms, oldest, newest, replaced(api, node), not_permanent, now)
    return dates, drift(node, jobs, live) + found


def main(argv: list[str], *, config: Config | None = None, api_factory: Callable | None = None,
         jobs_file: Path | None = None, now: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.timezone.utc),
         out=print, err=None) -> int:
    err = err or (lambda message: print(message, file=sys.stderr))
    parser = argparse.ArgumentParser(prog="pve-backup-check", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("nodes", nargs="*", help="nodes to check (default: every node with a job)")
    args = parser.parse_args(argv)
    try:
        wanted = load(jobs_file or tree() / JOBS)
        nodes: Iterable[str] = args.nodes or sorted(wanted["nodes"])
        unknown = [node for node in nodes if node not in wanted["nodes"]]
        if unknown:
            raise CheckError(f"no job is configured for {', '.join(unknown)}")
        config = config if config is not None or api_factory else Config()
        factory = api_factory or (lambda node: node_api(config, node, TIER1_IDENTITY))
        dates, found = [], []
        for node in nodes:
            listed, wrong = check_node(factory(node), node, wanted["nodes"][node], wanted["not_permanent"].get(node, {}), now())
            dates += listed
            found += wrong
    except (CheckError, ConfigError, ApiError, OSError) as exc:
        err(f"pve-backup-check: {exc}")
        return 2
    for line in dates + found:
        out(line)
    if not found:
        out(f"Every job matches the configuration and every backup is fresh ({', '.join(nodes)}).")
    return 1 if found else 0
