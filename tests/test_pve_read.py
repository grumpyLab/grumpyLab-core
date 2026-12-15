"""scripts/pve-read: GET-only reads as the Tier 1 Proxmox identity."""
from pathlib import Path
import json
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from proxmox_config import Config, ConfigError, node_api  # noqa: E402
from pve_api import ApiError  # noqa: E402
import pve_read  # noqa: E402
import checkout_paths  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
# The tests' own invented configuration (tests/config), never this installation's.
CONFIG = ROOT / "tests/config"


class RecordingApi:
    def __init__(self, data=None, error=None):
        self.calls, self.data, self.error = [], data, error

    def get(self, path, params=None):
        self.calls.append((path, params))
        if self.error:
            raise self.error
        return self.data


class PveReadTests(unittest.TestCase):
    def run_read(self, argv, api=None, factory=None):
        out, err = [], []
        code = pve_read.main(argv, config=object(), api_factory=factory or (lambda node: api),
                             out=out.append, err=err.append)
        return code, out, err

    def test_get_with_params_prints_json(self):
        api = RecordingApi(data=[{"vmid": 1017}])
        code, out, _ = self.run_read(["node02", "/cluster/resources", "--param", "type=vm"], api)
        self.assertEqual(code, 0)
        self.assertEqual(api.calls, [("/cluster/resources", {"type": "vm"})])
        self.assertEqual(json.loads(out[0]), [{"vmid": 1017}])

    def test_bad_paths_and_params_are_refused_before_any_request(self):
        api = RecordingApi()
        for argv in (["node01", "nodes"], ["node01", "/nodes/../access"],
                     ["node01", "/nodes", "--param", "novalue"]):
            self.assertEqual(self.run_read(argv, api)[0], 2, argv)
        self.assertEqual(api.calls, [])

    def test_errors_are_reported_not_raised(self):
        api = RecordingApi(error=ApiError("GET", "/nodes", 403, "Permission check failed"))
        code, _, err = self.run_read(["node01", "/nodes"], api)
        self.assertEqual(code, 1)
        self.assertIn("403", err[0])

        def missing(node):
            raise ConfigError("AGENT_RO_TOKEN_SECRET_NODE01 is not set")
        self.assertEqual(self.run_read(["node01", "/nodes"], factory=missing)[0], 1)

    def test_uses_the_agent_ro_identity(self):
        ident = Config(ROOT, CONFIG).identity("node01", pve_read.TIER1_IDENTITY)
        self.assertEqual(ident.token_id, "agent-ro@pam!grumpylab")
        self.assertEqual(ident.secret_env, "AGENT_RO_TOKEN_SECRET_NODE01")
        # The test data is an example: nothing that reaches a node runs with it.
        with self.assertRaises(checkout_paths.ConfigError) as caught:
            node_api(Config(ROOT, CONFIG), "node01", pve_read.TIER1_IDENTITY, environ={})
        self.assertIn("is an example", str(caught.exception.code))

    def test_has_no_write_path(self):
        source = (Path(pve_read.__file__)).read_text()
        for method in (".post(", ".put(", ".delete(", ".request(", ".call("):
            self.assertNotIn(method, source)


if __name__ == "__main__":
    unittest.main()
