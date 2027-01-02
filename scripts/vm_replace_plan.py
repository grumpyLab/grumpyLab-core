#!/usr/bin/env python3
"""Plan the replacement of one VM of the private Terraform root, and of nothing else.

  make tf-plan-private REPLACE_VM=NAME

It applies nothing. The saved plan is the one that `make tf-apply-private` shows and applies. An earlier one is deleted first,
and the new one gets to that place only when it replaces this VM and changes nothing besides. Otherwise every other change is named.

It plans twice (scripts/private-tf): the first plan finds the VM's address by its name, and shows whether something else
is pending. What a plan holds is read here and never printed: only addresses and actions are.

After an apply that broke off, the first plan is enough: the VM is missing and is only created, or it is marked as tainted and
Terraform replaces it by itself. Nothing else may be in that plan either.
"""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from checkout_paths import ConfigError, core_dir_from, require_live, tree  # noqa: E402

CORE = Path(__file__).resolve().parents[1]
ROOT = "iac/terraform/environments/private"
VM = "proxmox_virtual_environment_vm"
NAME = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
NOTHING = ({"no-op"}, {"read"})
MISSING = "Terraform has no VM of this name, as after an apply that broke off once the old one was deleted"
TAINTED = "Terraform has marked this VM as tainted, as after an apply that broke off while it was made"


class Refused(Exception):
    """Why there is no plan to apply."""


def actions(change: dict) -> set[str]:
    """What the plan does to one thing. Terraform calls an import "no-op", although it takes something that is there into its care."""
    found = set(change["actions"])
    return (found - {"no-op"}) | {"import"} if change.get("importing") else found


def changes(plan: dict) -> list[dict]:
    """[{address, type, actions, before, after, why}] of everything the plan names; what it can't be read from is no plan without changes."""
    found = plan.get("resource_changes")
    if not isinstance(found, list) or plan.get("errored"):
        raise Refused("the plan can't be read")
    try:
        return [{"address": one["address"], "type": one["type"], "before": one["change"].get("before") or {}, "after": one["change"].get("after") or {},
                 "actions": actions(one["change"]), "why": one.get("action_reason")}
                for one in found]
    except (KeyError, TypeError) as error:
        raise Refused("the plan can't be read") from error


def said(found: list[dict]) -> str:
    return "; ".join(f"{one['address']}: {' and '.join(sorted(one['actions']))}" for one in found)


def others(plan: dict, address: str = "") -> list[dict]:
    """What the plan changes besides this address. An action that a provider runs changes something too, and names no resource."""
    asked = [{"address": str(one.get("address")), "actions": {"an action of the provider"}} for one in plan.get("action_invocations") or []]
    return [one for one in changes(plan) if one["address"] != address and one["actions"] not in NOTHING] + asked


def records(plan: dict) -> list[str]:
    """What changes in Terraform's own notes alone, and on no machine: another address for the same thing, and outputs."""
    moved = [f"{one['address']} was {one['previous_address']}" for one in plan.get("resource_changes") or [] if one.get("previous_address")]
    return moved + [f"the output {name}" for name, one in sorted((plan.get("output_changes") or {}).items()) if set(one.get("actions") or []) not in NOTHING]


def beside(saved: Path) -> Path:
    """Where a plan is until it has been checked: in the same folder, with an ending that Git and the guard know as a plan's."""
    return saved.with_name(f"{saved.name.removesuffix('.tfplan')}.unchecked.tfplan")


def address_of(plan: dict, name: str) -> str:
    """The Terraform address of the VM that exists under this name."""
    found = [one for one in changes(plan) if one["type"] == VM and one["before"].get("name") == name]
    if len(found) != 1:
        raise Refused(f"Terraform knows {len(found) or 'no'} VM{'s' if len(found) > 1 else ''} called {name}" + (f": {', '.join(one['address'] for one in found)}" if found else ""))
    if found[0]["before"].get("protection"):
        raise Refused(f"{name} is protected, so Proxmox would refuse to delete it. Take its protection off first, in a change of its own")
    return found[0]["address"]


def broken_off(plan: dict, name: str) -> tuple[str, str]:
    """The VM's address, and what an apply that broke off left of it. Both are empty when it stands, and isn't marked."""
    vms = [one for one in changes(plan) if one["type"] == VM]
    there = [one for one in vms if one["before"].get("name") == name]
    made = [one for one in vms if one["after"].get("name") == name and one["actions"] == {"create"}]
    if not there and len(made) == 1:
        return made[0]["address"], MISSING
    if len(there) == 1 and there[0]["actions"] == {"create", "delete"} and there[0]["why"] == "replace_because_tainted":
        return address_of(plan, name), TAINTED
    return "", ""


def check(plan: dict, address: str, wanted: frozenset = frozenset({"create", "delete"})) -> None:
    """Raises Refused unless the plan does this to this one address, and changes nothing else."""
    if more := others(plan, address):
        raise Refused(f"the plan touches more than this VM: {said(more)}")
    mine = [one for one in changes(plan) if one["address"] == address]
    if len(mine) != 1 or mine[0]["actions"] != wanted:
        raise Refused(f"the plan doesn't {'replace' if 'delete' in wanted else 'only create'} {address}")


class Terraform:
    """The two commands that this needs. The tests replace it."""

    def __init__(self):
        root = tree()
        require_live(root)
        self.root = root / ROOT
        self.environment = {**os.environ, "TF_VAR_core_dir": core_dir_from(self.root)}

    def plan(self, path: str, *more: str) -> None:
        if subprocess.run([sys.executable, str(CORE / "scripts/private-tf"), "plan", *more, f"-out={path}"], check=False).returncode:
            raise Refused("Terraform made no plan; the reason is above")

    def read(self, path: str) -> dict:
        shown = subprocess.run(["terraform", f"-chdir={self.root}", "show", "-json", path], env=self.environment, capture_output=True, text=True, check=False)
        try:
            found = json.loads(shown.stdout) if not shown.returncode else None
        except json.JSONDecodeError:
            found = None
        if not isinstance(found, dict):
            raise Refused("the plan can't be read")  # not what Terraform says: it may quote the plan
        return found


def replace(name: str, saved: Path, terraform) -> tuple[str, list[str], str]:
    """Leaves a plan at `saved` that replaces this VM alone. Returns the VM's address, what else the plan records, and what an
    apply that broke off left.

    Each plan is written and read under another name first, beside the place where an apply looks. So a run that is killed at any
    moment leaves nothing there that nobody has checked."""
    unchecked = beside(saved)
    try:
        terraform.plan(str(unchecked))
        found = terraform.read(str(unchecked))
        address, left = broken_off(found, name)
        if left:
            plan = found
            check(plan, address, frozenset({"create"} if left == MISSING else {"create", "delete"}))
        else:
            address = address_of(found, name)
            if pending := others(found):
                raise Refused(f"something else is pending; apply or take it back first: {said(pending)}")
            unchecked.unlink()
            terraform.plan(str(unchecked), f"-replace={address}")
            plan = terraform.read(str(unchecked))
            check(plan, address)
        os.replace(unchecked, saved)
        return address, records(plan), left
    finally:
        unchecked.unlink(missing_ok=True)


def main(argv: list[str], environment=os.environ, terraform=None) -> int:
    name = environment.get("REPLACE_VM", "")
    try:
        if len(argv) != 1:
            raise Refused("usage: make tf-plan-private REPLACE_VM=NAME")
        if not argv[0].endswith(".tfplan"):  # an earlier file of this name is deleted
            raise Refused("the saved plan's name ends in .tfplan (PRIVATE_TF_PLAN)")
        terraform = terraform or Terraform()
        saved = Path(terraform.root, argv[0])
        # First of all: whatever is refused below, nobody shall apply an earlier plan for this one.
        for path in (saved, beside(saved)):
            path.unlink(missing_ok=True)
        if not NAME.fullmatch(name):
            raise Refused("REPLACE_VM is the name of one VM, as in its description under hosts/")
        # Terraform adds them to its commands by itself, so the plan could be another one than the one that was asked for.
        if added := sorted(key for key in environment if key.startswith("TF_CLI_ARGS")):
            raise Refused(f"{', '.join(added)} is set; take it out")
        address, noted, left = replace(name, saved, terraform)
    except (Refused, ConfigError) as error:
        print(f"vm-replace-plan: no plan to apply: {error}", file=sys.stderr)
        return 1
    if noted:
        print(f"\nOnly in Terraform's own notes, the plan also changes: {'; '.join(noted)}.")
    if left:
        print(f"\n{left}.")
    if left == MISSING:
        print(f"The saved plan creates {address} and changes nothing else, and it deletes nothing: make tf-apply-private (Tier 3).")
        return 0
    print(f"\nThe saved plan replaces {address} and changes nothing else. The VM and everything on its disk are deleted when it is applied: make tf-apply-private (Tier 3).")
    return 0


if __name__ == "__main__":
    with contextlib.suppress(BrokenPipeError):
        raise SystemExit(main(sys.argv[1:]))
