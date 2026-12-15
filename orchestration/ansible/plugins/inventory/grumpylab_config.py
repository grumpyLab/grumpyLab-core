"""Inventory plugin: the YAML inventory of the configuration tree.

orchestration/ansible/inventory.yml names it, and ansible.cfg and the Makefile
use that file, so the inventory follows GRUMPYLAB_CONFIG_DIR (this checkout when
unset). A wrong value stops the run; ansible.cfg makes an unparsed inventory fatal.
"""

from __future__ import annotations

DOCUMENTATION = """
name: grumpylab_config
short_description: The inventory of the grumpyLab configuration tree
description: Reads a YAML inventory from the folder that GRUMPYLAB_CONFIG_DIR names.
options:
  plugin:
    description: The name of this plugin.
    required: true
    choices: [grumpylab_config]
  source:
    description: The inventory's path inside the configuration tree.
    required: true
    type: str
"""

from pathlib import Path  # noqa: E402
import sys  # noqa: E402

from ansible.errors import AnsibleParserError  # noqa: E402
from ansible.plugins.inventory import BaseInventoryPlugin  # noqa: E402
from ansible.plugins.loader import inventory_loader  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from grumpylab_paths import path as repository_path  # noqa: E402


class InventoryModule(BaseInventoryPlugin):
    NAME = "grumpylab_config"

    def verify_file(self, path):
        return super().verify_file(path) and Path(path).name == "inventory.yml"

    def parse(self, inventory, loader, path, cache=True):
        super().parse(inventory, loader, path, cache)
        self._read_config_data(path)
        source = Path(repository_path(self.get_option("source")))
        if not source.is_file():
            raise AnsibleParserError(f"{path}: no inventory at {source}")
        inventory_loader.get("ansible.builtin.yaml").parse(inventory, loader, str(source), cache=False)
