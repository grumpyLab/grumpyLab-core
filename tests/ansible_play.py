"""Check Templar-rendered test expressions against a real ansible-playbook run (core#99).

Templar called directly is not what a play does: a regex back-reference
('\\1') once passed a unit test that way and failed in a real play. A test
module renders with a Recorder: each render is Templar's, as fast as before,
and is recorded. At the end of the module, check() renders every recorded
expression again as a task argument of one play, run with `-c local`
against one host per case with the case's variables as host variables, and
fails on any case whose result differs or that fails only in the play.
Nothing leaves this machine.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

AVAILABLE = shutil.which("ansible-playbook") is not None

try:
    from ansible.parsing.dataloader import DataLoader
    from ansible.template import Templar, trust_as_template
except ImportError:  # pragma: no cover - the toolbox has ansible-core 2.19+
    Templar = None


def trusted(value):
    """Mark repo strings as templates, as Ansible does for playbook content."""
    if isinstance(value, str):
        return trust_as_template(value)
    if isinstance(value, dict):
        return {k: trusted(v) for k, v in value.items()}
    if isinstance(value, list):
        return [trusted(v) for v in value]
    return value


def templar_render(variables: dict, expression):
    return Templar(loader=DataLoader(), variables=trusted(variables)).template(trusted(expression))


def templar_condition(variables: dict, condition: str) -> bool:
    """A condition as `when` and `assert`'s `that` read it, which differs from {{ }}:
    there '\\x41' turns into an escape the pattern sees, in {{ }} it stays two backslashes."""
    return Templar(loader=DataLoader(), variables=trusted(variables)).evaluate_conditional(trusted(condition))


class Condition(str):
    """An expression play_render evaluates as a condition (`when`), not inside {{ }}."""


def _plain(value):
    """What the test compares: JSON's view of a result, as the play hands it back."""
    return json.loads(json.dumps(value, default=str))


def play_render(cases: list[tuple[dict, object]]) -> list[tuple[bool, object]]:
    """(ok, result or Ansible's message) for each (variables, expression), in one play per batch.

    inventory_hostname in the variables names the case's host; cases with the
    same name go into separate runs.
    """
    batches: list[list[int]] = []
    for index, (variables, _) in enumerate(cases):
        name = variables.get("inventory_hostname")
        for batch in batches:
            if name is None or all(cases[i][0].get("inventory_hostname") != name for i in batch):
                batch.append(index)
                break
        else:
            batches.append([index])
    results: list[tuple[bool, object]] = [(False, "not run")] * len(cases)
    for batch in batches:
        for index, outcome in zip(batch, _run([cases[i] for i in batch])):
            results[index] = outcome
    return results


def _run(cases: list[tuple[dict, object]]) -> list[tuple[bool, object]]:
    hosts: dict[str, dict] = {}
    groups: dict[str, dict] = {}
    names = []
    for number, (variables, _) in enumerate(cases):
        variables = dict(variables)
        name = variables.pop("inventory_hostname", f"case{number}")
        names.append(name)
        # A play gets facts from a module, never from variables: render_facts hands them over.
        facts = variables.pop("ansible_facts", {})
        # group_names comes from the inventory's groups, never from variables.
        for group in variables.pop("group_names", []):
            groups.setdefault(group, {"hosts": {}})["hosts"][name] = {}
        hosts[name] = {**variables, "ansible_connection": "local", "render_case": number, "render_facts": facts}
    with tempfile.TemporaryDirectory(prefix="ansible-render-") as tmp:
        folder = Path(tmp)
        # One play per case, limited to its own host: a case's tasks never run, even as
        # skipped, on the other hosts, so the run grows with the number of cases, not its square.
        facts = {"name": "Facts", "render_facts": {"facts": "{{ render_facts }}"}}
        give_back = {"name": "Return", "ansible.builtin.copy": {
            "content": "{{ {'ok': rendered_value is defined, 'value': rendered_value | default(None), "
                       "'error': (lookup('ansible.builtin.vars', 'render_' ~ render_case).msg | default(''))}"
                       " | to_json }}",
            "dest": f"{folder}/{{{{ render_case }}}}.json", "mode": "0600"}}
        plays = []
        for number, (_, expression) in enumerate(cases):
            if isinstance(expression, Condition):
                # True when the condition holds; false only when it was evaluated and didn't, so an
                # error still leaves no value and reports its message.
                tasks = [{"name": f"Condition case {number}", "ansible.builtin.set_fact": {"rendered_value": True},
                          "when": f"({expression})", "ignore_errors": True, "register": f"render_{number}"},
                         {"name": f"Condition case {number} is false", "ansible.builtin.set_fact": {"rendered_value": False},
                          "when": f"render_{number} is skipped"}]
            else:
                tasks = [{"name": f"Render case {number}", "ansible.builtin.set_fact": {"rendered_value": expression},
                          "ignore_errors": True, "register": f"render_{number}"}]
            plays.append({"name": f"Case {number}", "hosts": names[number], "gather_facts": False,
                          "tasks": [facts, *tasks, give_back]})
        (folder / "library").mkdir()
        (folder / "library/render_facts.py").write_text(FACTS_MODULE)
        (folder / "play.yml").write_text(json.dumps(plays))
        (folder / "inventory.json").write_text(json.dumps({"all": {"hosts": hosts, "children": groups}}))
        (folder / "ansible.cfg").write_text("[defaults]\nretry_files_enabled = False\n")
        run = subprocess.run(
            ["ansible-playbook", "-i", str(folder / "inventory.json"), str(folder / "play.yml")],
            cwd=folder, capture_output=True, text=True,
            env={**os.environ, "ANSIBLE_CONFIG": str(folder / "ansible.cfg"), "ANSIBLE_NOCOLOR": "1",
                 "ANSIBLE_LOCAL_TEMP": str(folder / "tmp"), "ANSIBLE_HOME": str(folder / "home")})
        outcomes = []
        for number, name in enumerate(names):
            path = folder / f"{number}.json"
            if not path.exists():
                shown = " ".join((run.stdout + run.stderr).split())[-600:]
                outcomes.append((False, f"no result for {name}: {shown}"))
                continue
            data = json.loads(path.read_text())
            outcomes.append((True, data["value"]) if data["ok"] else (False, data["error"] or "failed in the play"))
        return outcomes


FACTS_MODULE = """\
from ansible.module_utils.basic import AnsibleModule

module = AnsibleModule(argument_spec={"facts": {"type": "dict", "default": {}}})
module.exit_json(changed=False, ansible_facts=module.params["facts"])
"""


class Recorder:
    """render() is Templar's and recorded; check() replays every case through a real play."""

    def __init__(self):
        self.cases: list[tuple[dict, object, object]] = []

    def render(self, variables: dict, expression):
        result = templar_render(variables, expression)
        self.cases.append((dict(variables), expression, _plain(result)))
        return result

    def condition(self, variables: dict, condition: str) -> bool:
        """Like render(), for a condition as `when` and `that` read it."""
        result = templar_condition(variables, condition)
        self.cases.append((dict(variables), Condition(condition), _plain(result)))
        return result

    def check(self) -> None:
        if not self.cases or not AVAILABLE:
            return
        problems = []
        for (variables, expression, expected), (ok, got) in zip(
                self.cases, play_render([(v, e) for v, e, _ in self.cases])):
            if not ok:
                problems.append(f"{expression!r} failed in a real play: {got}")
            elif got != expected:
                problems.append(f"{expression!r}: Templar gave {expected!r}, a real play {got!r}")
        if problems:
            raise AssertionError("Expressions a play renders differently (core#99):\n" + "\n".join(problems))
