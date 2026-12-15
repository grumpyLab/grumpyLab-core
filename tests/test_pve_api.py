from pathlib import Path
import json
import sys
import unittest
from urllib import parse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pve_api import ApiError, PveApi, TaskError, encode_params  # noqa: E402

SECRET = "00000000-1111-2222-3333-444444444444"


class Recorder:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, method, url, headers, body):
        self.requests.append((method, url, headers, body))
        status, payload = self.responses.pop(0)
        return status, json.dumps(payload).encode()


def client(responses, **kwargs):
    recorder = Recorder(responses)
    api = PveApi("https://pve.example:8006/api2/json", "builder@pve!grumpylab", SECRET, transport=recorder,
                 sleep=lambda s: None, **kwargs)
    return api, recorder


class PveApiTests(unittest.TestCase):
    def test_get_sends_token_header_and_query(self):
        api, rec = client([(200, {"data": [{"vmid": 100}]})])
        self.assertEqual(api.get("/nodes/n1/qemu", {"full": True}), [{"vmid": 100}])
        method, url, headers, body = rec.requests[0]
        self.assertEqual(method, "GET")
        self.assertTrue(url.endswith("/nodes/n1/qemu?full=1"))
        self.assertEqual(headers["Authorization"], f"PVEAPIToken=builder@pve!grumpylab={SECRET}")
        self.assertIsNone(body)

    def test_post_form_encodes_values(self):
        api, rec = client([(200, {"data": "UPID:x"})])
        api.post("/nodes/n1/qemu", {"vmid": 9100, "agent": "enabled=1", "skip": None, "onboot": False})
        body = parse.parse_qs(rec.requests[0][3].decode())
        self.assertEqual(body, {"vmid": ["9100"], "agent": ["enabled=1"], "onboot": ["0"]})

    def test_errors_never_contain_the_secret(self):
        api, _ = client([(403, {"message": f"permission denied for {SECRET}"})])
        with self.assertRaises(ApiError) as ctx:
            api.get("/version")
        self.assertNotIn(SECRET, str(ctx.exception))
        self.assertEqual(ctx.exception.status, 403)
        self.assertNotIn(SECRET, repr(api))

    def test_rejects_insecure_inputs(self):
        with self.assertRaises(ValueError):
            PveApi("http://pve:8006/api2/json", "a@pve!t", "s", transport=lambda *a: (200, b"{}"))
        with self.assertRaises(ValueError):
            PveApi("https://pve:8006/api2/json", "a@pve!t", "", transport=lambda *a: (200, b"{}"))
        with self.assertRaises(ValueError):
            PveApi("https://pve:8006/api2/json", "a@pve!t", "s")  # no pinned CA

    def test_wait_task(self):
        api, _ = client([(200, {"data": {"status": "running"}}), (200, {"data": {"status": "stopped", "exitstatus": "OK"}})])
        api.wait_task("n1", "UPID:n1:1")
        api, _ = client([(200, {"data": {"status": "stopped", "exitstatus": "command failed"}})])
        with self.assertRaises(TaskError):
            api.wait_task("n1", "UPID:n1:2")
        ticks = iter([0, 0, 100])
        api, _ = client([(200, {"data": {"status": "running"}})] * 3, clock=lambda: next(ticks))
        with self.assertRaises(TaskError):
            api.wait_task("n1", "UPID:n1:3", timeout=10)
        api.wait_task("n1", None)  # synchronous results need no wait

    def test_encode_params_joins_lists(self):
        self.assertEqual(encode_params({"a": ["x", "y"], "b": True}), {"a": "x,y", "b": "1"})


if __name__ == "__main__":
    unittest.main()
