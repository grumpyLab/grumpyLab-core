"""Minimal Proxmox VE API client (standard library only).

Authenticates with an API token, verifies TLS against a pinned CA file, and
never includes the token secret in errors, logs, or repr().
"""

from __future__ import annotations

import http.client
import json
import ssl
import time
from typing import Any, Callable
from urllib import error, parse, request

# transport(method, url, headers, body) -> (status, response bytes)
Transport = Callable[[str, str, dict, "bytes | None"], "tuple[int, bytes]"]


class ApiError(RuntimeError):
    def __init__(self, method: str, path: str, status: int, message: str):
        super().__init__(f"{method} {path} failed ({status}): {message}")
        self.method = method
        self.path = path
        self.status = status
        self.message = message


class TaskError(RuntimeError):
    pass


def encode_params(params: dict | None) -> dict[str, str]:
    """Encode values the way the PVE API expects (booleans as 0/1, None dropped)."""
    encoded: dict[str, str] = {}
    for key, value in (params or {}).items():
        if value is None:
            continue
        if isinstance(value, bool):
            encoded[key] = "1" if value else "0"
        elif isinstance(value, (list, tuple)):
            encoded[key] = ",".join(str(v) for v in value)
        else:
            encoded[key] = str(value)
    return encoded


def _tls_transport(ca_file: str | None, tls_name: str | None, timeout: float) -> Transport:
    """The certificate must chain to `ca_file` and hold the URL's host, or `tls_name` where the URL leads through a tunnel.

    There is no way to turn the name check off: a pin may hold a public CA, which signs for anybody.
    """
    if not ca_file:
        raise ValueError("a pinned CA file is required for Proxmox API TLS verification")
    context = ssl.create_default_context(cafile=ca_file)

    class Connection(http.client.HTTPSConnection):
        def connect(self):
            http.client.HTTPConnection.connect(self)
            self.sock = context.wrap_socket(self.sock, server_hostname=tls_name or self.host)

    class Handler(request.HTTPSHandler):
        def https_open(self, req):
            return self.do_open(Connection, req)

    # No proxy: the token goes to the node itself or into the tunnel.
    opener = request.build_opener(request.ProxyHandler({}), Handler)

    def send(method: str, url: str, headers: dict, body: bytes | None) -> tuple[int, bytes]:
        req = request.Request(url, data=body, method=method, headers=headers)
        try:
            with opener.open(req, timeout=timeout) as response:
                return response.status, response.read()
        except error.HTTPError as exc:
            return exc.code, exc.read() or exc.reason.encode()

    return send


class PveApi:
    """Token-authenticated client for one Proxmox endpoint."""

    def __init__(
        self,
        base_url: str,
        token_id: str,
        token_secret: str,
        *,
        ca_file: str | None = None,
        tls_name: str | None = None,
        timeout: float = 60,
        transport: Transport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        if not base_url.startswith("https://"):
            raise ValueError("Proxmox API URL must use https")
        if "!" not in token_id or "@" not in token_id:
            raise ValueError("token ID must look like user@realm!token")
        if not token_secret:
            raise ValueError(f"no token secret supplied for {token_id}")
        self.base_url = base_url.rstrip("/")
        self.token_id = token_id
        self._auth = f"PVEAPIToken={token_id}={token_secret}"
        self._send = transport or _tls_transport(ca_file, tls_name, timeout)
        self._sleep = sleep
        self._clock = clock

    def __repr__(self) -> str:
        return f"PveApi({self.base_url!r}, token_id={self.token_id!r})"

    def request(self, method: str, path: str, params: dict | None = None) -> Any:
        if not path.startswith("/"):
            raise ValueError("API paths start with /")
        encoded = encode_params(params)
        url = self.base_url + parse.quote(path, safe="/@!:=,-_.~")
        body = None
        headers = {"Authorization": self._auth, "Accept": "application/json"}
        if method in ("GET", "DELETE"):
            if encoded:
                url += "?" + parse.urlencode(encoded)
        else:
            body = parse.urlencode(encoded).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        status, raw = self._send(method, url, headers, body)
        try:
            payload = json.loads(raw.decode() or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = {"message": raw[:200].decode(errors="replace")}
        if status >= 400:
            message = payload.get("message") or ""
            if payload.get("errors"):
                message = f"{message} {json.dumps(payload['errors'], sort_keys=True)}".strip()
            raise ApiError(method, path, status, self._redact(message or "error"))
        return payload.get("data")

    def _redact(self, text: str) -> str:
        secret = self._auth.rsplit("=", 1)[-1]
        return text.replace(secret, "***") if secret else text

    def get(self, path: str, params: dict | None = None) -> Any:
        return self.request("GET", path, params)

    def post(self, path: str, params: dict | None = None) -> Any:
        return self.request("POST", path, params)

    def put(self, path: str, params: dict | None = None) -> Any:
        return self.request("PUT", path, params)

    def delete(self, path: str, params: dict | None = None) -> Any:
        return self.request("DELETE", path, params)

    def wait_task(self, node: str, upid: Any, timeout: float = 900, poll: float = 2) -> None:
        """Wait for a task UPID to finish; raise TaskError unless it ended OK."""
        if not isinstance(upid, str) or not upid.startswith("UPID:"):
            return  # synchronous call: nothing to wait for
        deadline = self._clock() + timeout
        path = f"/nodes/{node}/tasks/{upid}/status"
        while True:
            status = self.get(path)
            if status.get("status") == "stopped":
                if status.get("exitstatus") != "OK":
                    raise TaskError(f"task {upid} ended with {status.get('exitstatus')!r}")
                return
            if self._clock() >= deadline:
                raise TaskError(f"task {upid} still running after {timeout}s")
            self._sleep(poll)

    def call(self, method: str, node: str, path: str, params: dict | None = None, timeout: float = 900) -> Any:
        """Run a call that may start a task and wait for that task."""
        result = self.request(method, path, params)
        self.wait_task(node, result, timeout=timeout)
        return result
