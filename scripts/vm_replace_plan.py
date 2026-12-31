#!/usr/bin/env python3
"""Plan the replacement of one VM of the private Terraform root, and of nothing else.

  make tf-plan-private REPLACE_VM=NAME

It applies nothing. The saved plan is the one that `make tf-apply-private` shows and applies, so it is kept only when it
replaces this VM and changes nothing besides; otherwise it is deleted, and every other change is named.

It plans twice (scripts/private-tf): the first plan finds the VM's address by its name, and shows whether something else
is pending. What a plan holds is read here and never printed: only addresses and actions are.
"""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))

from checkout_paths import ConfigError, core_dir_from, require_live, tree  # noqa: E402

CORE = Path(__file__).resolve().parents[1]
ROOT = "iac/terraform/environments/private"
VM = "proxmox_virtual_environment_vm"
NAME = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
NOTHING = ({"no-op"}, {"read"})


class Refused(Exception):
    """Why there is no plan to apply."""


def changes(plan: dict) -> list[dict]:
    """[{address, type, actions, before}] of everything the plan names; what it can't be read from is no plan without changes."""
    found = plan.get("resource_changes")
    if not isinstance(found, list) or plan.get("errored"):
        raise Refused("the plan can't be read")
    try:
        return [{"address": one["address"], "type": one["type"], "actions": set(one["change"]["actions"]), "before": one["change"].get("before") or {}} for one in found]
    except (KeyError, TypeError) as error:
        raise Refused("the plan can't be read") from error


def said(found: list[dict]) -> str:
    return "; ".join(f"{one['address']}: {' and '.join(sorted(one['actions']))}" for one in found)


def others(plan: dict, address: str = "") -> list[dict]:
    """What the plan changes besides this address. An action that a provider runs changes something too, and names no resource."""
    asked = [{"address": str(one.get("address")), "actions": {"an action of the provider"}} for one in plan.get("action_invocations") or []]
    return [one for one in changes(plan) if one["address"] != address and one["actions"] not in NOTHING] + asked


def address_of(plan: dict, name: str) -> str:
    """The Terraform address of the VM that exists under this name."""
    found = [one for one in changes(plan) if one["type"] == VM and one["before"].get("name") == name]
    if len(found) != 1:
        raise Refused(f"Terraform knows {len(found) or 'no'} VM{'s' if len(found) > 1 else ''} called {name}" + (f": {', '.join(one['address'] for one in found)}" if found else ""))
    if found[0]["before"].get("protection"):
        raise Refused(f"{name} is protected, so Proxmox would refuse to delete it. Take its protection off first, in a change of its own")
    return found[0]["address"]


def check(plan: dict, address: str) -> None:
    """Raises Refused unless the plan replaces this one address and changes nothing else."""
    if more := others(plan, address):
        raise Refused(f"the plan touches more than this VM: {said(more)}")
    mine = [one for one in changes(plan) if one["address"] == address]
    if len(mine) != 1 or mine[0]["actions"] != {"create", "delete"}:
        raise Refused(f"the plan doesn't replace {address}")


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


def replace(name: str, saved: Path, terraform) -> str:
    """Leaves a plan at `saved` that replaces this VM alone, or none. Returns the VM's address."""
    saved.unlink(missing_ok=True)  # an earlier one, which nobody shall apply for this one
    with tempfile.TemporaryDirectory(prefix="vm-replace-") as folder:
        first = str(Path(folder, "first.tfplan"))
        terraform.plan(first)
        found = terraform.read(first)
        address = address_of(found, name)
        if pending := others(found):
            raise Refused(f"something else is pending; apply or take it back first: {said(pending)}")
    good = False
    try:
        terraform.plan(str(saved), f"-replace={address}")
        check(terraform.read(str(saved)), address)
        good = True
    finally:
        if not good:
            saved.unlink(missing_ok=True)
    return address


def main(argv: list[str], environment=os.environ, terraform=None) -> int:
    name = environment.get("REPLACE_VM", "")
    try:
        if len(argv) != 1:
            raise Refused("usage: make tf-plan-private REPLACE_VM=NAME")
        if not argv[0].endswith(".tfplan"):  # an earlier file of this name is deleted
            raise Refused("the saved plan's name ends in .tfplan (PRIVATE_TF_PLAN)")
        if not NAME.fullmatch(name):
            raise Refused("REPLACE_VM is the name of one VM, as in its description under hosts/")
        # Terraform adds them to its commands by itself, so the plan could be another one than the one that was asked for.
        if added := sorted(key for key in environment if key.startswith("TF_CLI_ARGS")):
            raise Refused(f"{', '.join(added)} is set; take it out")
        terraform = terraform or Terraform()
        saved = Path(terraform.root, argv[0])
        address = replace(name, saved, terraform)
    except (Refused, ConfigError) as error:
        print(f"vm-replace-plan: no plan to apply: {error}", file=sys.stderr)
        return 1
    print(f"\nThe saved plan replaces {address} and changes nothing else. The VM and everything on its disk are deleted when it is applied: make tf-apply-private (Tier 3).")
    return 0


if __name__ == "__main__":
    with contextlib.suppress(BrokenPipeError):
        raise SystemExit(main(sys.argv[1:]))
