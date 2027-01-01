"""Vars plugin: the settings of the configuration tree, for every play, the more specific value over the broader one.

The group `all` gets the shared settings and the scope's over them, each group its own file, each host its own file
(docs/specifications/data-specification.md#inheritance-and-override-order). Which files these are, scripts/settings_files.py says.

ansible.cfg enables it, with the order in which a group wins over the shared settings. A file that a playbook loads itself would
win over everything here, so none does (docs/specifications/ansible-specification.md#settings).
"""

from __future__ import annotations

DOCUMENTATION = """
name: grumpylab_settings
short_description: The settings of the grumpyLab configuration tree
description: Gives each group and host its settings from the folder that GRUMPYLAB_CONFIG_DIR names.
options:
  scope:
    description: The scope of the inventory's hosts. No variable sets it, so that an exported one can't take a run's settings away.
    choices: [private, public, hybrid]
    default: private
    type: str
    ini:
      - section: grumpylab_settings
        key: scope
"""

from pathlib import Path  # noqa: E402
import sys  # noqa: E402

from ansible.errors import AnsibleParserError  # noqa: E402
from ansible.inventory.group import Group  # noqa: E402
from ansible.inventory.host import Host  # noqa: E402
from ansible.plugins.vars import BaseVarsPlugin  # noqa: E402
from ansible.utils.vars import combine_vars  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from grumpylab_paths import offline, tree  # noqa: E402  (it puts scripts/ in the path too)
import settings_files  # noqa: E402


class VarsModule(BaseVarsPlugin):
    REQUIRES_ENABLED = True
    is_stateless = True
    _files: dict = {}

    def _settings_files(self, scope: str, entity) -> list[Path]:
        kind = "hosts" if isinstance(entity, Host) else "groups"
        key = (scope, kind, entity.name)
        if key not in self._files:
            config = Path(tree().config)
            if kind == "groups" and entity.name == "all":
                self._require_needed(config, entity)
                found = settings_files.files(config, "shared") + settings_files.files(config, scope)
            else:
                own = settings_files.own_file(config, scope, kind, entity.name)
                found = [own] if own else []
            self._files[key] = found
        return self._files[key]

    @staticmethod
    def _require_needed(config: Path, everybody: Group) -> None:
        """Stop before the first task, also in a preview. A sandbox guest stands for no host of the configuration."""
        def used(name: str) -> bool:
            return any(name in {group.name for group in host.get_groups()} and not host.vars.get("sandbox_guest") for host in everybody.get_hosts())

        if not offline() and (found := settings_files.missing(config, used)):
            raise AnsibleParserError(f"{'; '.join(found)}. Nothing was changed.")

    def get_vars(self, loader, path, entities):
        """`path` is the folder of an inventory or a playbook; the settings are the same for each."""
        super().get_vars(loader, path, entities)
        data: dict = {}
        for entity in entities if isinstance(entities, list) else [entities]:
            if not isinstance(entity, (Host, Group)):
                raise AnsibleParserError(f"grumpylab_settings: a host or a group, not {type(entity).__name__}")
            for file in self._settings_files(self.get_option("scope"), entity):
                data = combine_vars(data, loader.load_from_file(str(file), cache="all", unsafe=True, trusted_as_template=True) or {})
        return data
