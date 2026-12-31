"""Minimal Proxmox VE API client (standard library only).

Authenticates with an API token, verifies TLS against a pinned CA file, and
never includes the token secret in errors, logs, or repr().
"""

from __future__ import annotations

import contextlib
import http.client
import json
import signal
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


ENDINGS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


class Cut(KeyboardInterrupt):
    """Somebody ended this program while a task ran on a node, and the task has ended since. done: it did its work."""

    def __init__(self, done: bool):
        super().__init__("interrupted")
        self.done = done


class Abandoned(KeyboardInterrupt):
    """Ended a second time, while this waited for the task: the task goes on, and nothing may touch what it works on."""


@contextlib.contextmanager
def endings_as_interrupts():
    """A closed terminal and a plain kill get the same clean-up as Ctrl-C. What was ignored at the start, as with nohup, stays so."""
    def stop(number, frame):
        raise KeyboardInterrupt
    before = {number: signal.signal(number, stop) for number in (signal.SIGTERM, signal.SIGHUP) if signal.getsignal(number) != signal.SIG_IGN}
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


@contextlib.contextmanager
def held():
    """Ctrl-C and its like wait until the end of this block, for steps that belong together."""
    before = signal.pthread_sigmask(signal.SIG_BLOCK, ENDINGS)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, before)


def run_to_end(api, method: str, node: str, path: str, params: dict | None = None, timeout: float = 900,
               log: Callable[[str], None] = print) -> Any:
    """As PveApi.call, for a task that makes or removes something.

    Ctrl-C ends only this program's waiting; the task goes on at the node. What it makes would be there after every
    clean-up. So this waits for its end all the same, and raises Cut then. A second Ctrl-C raises Abandoned.
    """
    started, result = False, None
    try:
        with held():  # between the request and its answer nobody would know the task
            result = api.request(method, path, params)
            started = True
        api.wait_task(node, result, timeout=timeout)
        return result
    except KeyboardInterrupt:
        if not started:
            raise Cut(False) from None
        log(f"interrupted; the task on {node} goes on, so this waits for its end and cleans up then. Ctrl-C again leaves everything as it is")
        try:
            api.wait_task(node, result, timeout=timeout)
        except TaskError as exc:
            log(str(exc))
            raise (Abandoned() if "still running" in str(exc) else Cut(False)) from None
        except KeyboardInterrupt:
            raise Abandoned() from None
        except Exception as exc:  # the node doesn't answer: nobody knows how far it is
            log(f"the task's end is unknown: {exc}")
            raise Abandoned() from None
        raise Cut(True) from None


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
