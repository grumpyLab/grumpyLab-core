"""Lookup plugin: a repository path in the tree it belongs to.

    "{{ lookup('grumpylab_path', 'metadata/config/private/agent-sandbox.yaml') }}"
    "{{ lookup('grumpylab_path', 'scripts/agent-guard') }}"
    "{{ lookup('grumpylab_path', folder='core') }}"     the core's own folder, for git
    "{{ lookup('grumpylab_path', folder='keys') }}"     the configuration's key folder

Configuration paths come from GRUMPYLAB_CONFIG_DIR (this checkout when unset),
everything else from this core; scripts/checkout_paths.py decides. Playbooks use
it for every such path and pass the result to roles, which look nothing up. A
wrong value stops the play before any task, and so does an example for a run
that may contact a host.
"""

from __future__ import annotations

DOCUMENTATION = """
name: grumpylab_path
short_description: A grumpyLab repository path in the core or the configuration tree
description: Returns the absolute path of each repository path given.
options:
  _terms:
    description: Repository paths, such as metadata/config/private/agent-sandbox.yaml.
  folder:
    description: Instead of paths, the folder of one side, core or config, or the configuration's key folder, keys.
    choices: [core, config, keys]
"""

from pathlib import Path  # noqa: E402
import sys  # noqa: E402

from ansible.plugins.lookup import LookupBase  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ansible.errors import AnsibleError  # noqa: E402
from grumpylab_paths import keys, path, tree  # noqa: E402


class LookupModule(LookupBase):
    def run(self, terms, variables=None, **kwargs):
        self.set_options(var_options=variables, direct=kwargs)
        folder = self.get_option("folder")
        if bool(folder) == bool(terms):
            raise AnsibleError("grumpylab_path takes repository paths, or folder=core|config|keys, not both")
        if folder:
            return [keys() if folder == "keys" else str(getattr(tree(), folder))]
        return [path(str(term)) for term in terms]
