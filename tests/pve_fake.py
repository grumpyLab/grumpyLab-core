"""In-memory stand-in for the subset of the Proxmox API used by the template and sandbox tools."""

from __future__ import annotations

import copy
import re

from pve_api import ApiError


class FakePve:
    def __init__(self, node: str, backups: dict | None = None):
        self.node = node
        # Dumps on shared storage, keyed by volid: pass the same dict to two
        # fakes to model the NFS store both nodes mount.
        self.backups: dict[str, dict] = {} if backups is None else backups
        self.vms: dict[int, dict] = {}
        self.storage: dict[str, list[str]] = {}
        self.files: dict[tuple[int, str], str] = {}
        self.interfaces: dict[int, list] = {}
        self.snapshots: dict[int, list[str]] = {}
        self.time = 1765400000  # the node's own clock
        self.calls: list[tuple[str, str, dict]] = []
        self.fail_on: str | None = None
        self.active_tasks: list[dict] = []
        self.storage_status = {"content": "images,backup,iso", "avail": 200 * 1024 ** 3}

    # Helpers for tests -------------------------------------------------------

    def add_vm(self, vmid: int, name: str, tags=(), template=False, status="stopped", memory=2048, **config):
        self.vms[vmid] = {
            "name": name,
            "template": template,
            "status": status,
            "config": {"name": name, "tags": ";".join(tags), "memory": memory, "scsi0": "local:vm-disk,size=3G",
                       **config},
        }

    def tags(self, vmid: int) -> set[str]:
        return {t for t in self.vms[vmid]["config"].get("tags", "").split(";") if t}

    def paths(self, method: str | None = None) -> list[str]:
        return [p for m, p, _ in self.calls if method is None or m == method]

    # API surface -------------------------------------------------------------

    def get(self, path, params=None):
        return self.request("GET", path, params)

    def post(self, path, params=None):
        return self.request("POST", path, params)

    def put(self, path, params=None):
        return self.request("PUT", path, params)

    def delete(self, path, params=None):
        return self.request("DELETE", path, params)

    def wait_task(self, node, upid, timeout=0, poll=0):
        return None

    def call(self, method, node, path, params=None, timeout=0):
        return self.request(method, path, params)

    def request(self, method, path, params=None):
        params = dict(params or {})
        self.calls.append((method, path, params))
        if self.fail_on and re.search(self.fail_on, f"{method} {path}"):
            raise ApiError(method, path, 500, "injected failure")
        prefix = f"/nodes/{self.node}"
        if not path.startswith(prefix):
            raise ApiError(method, path, 404, "unknown node")
        rest = path[len(prefix):]
        for pattern, handler in self.routes():
            m = re.fullmatch(pattern, f"{method} {rest}")
            if m:
                return handler(params, *[int(g) if g.isdigit() else g for g in m.groups()])
        raise ApiError(method, path, 501, "not implemented in fake")

    def routes(self):
        return [
            (r"GET /qemu", self._list),
            (r"POST /qemu", self._create),
            (r"GET /qemu/(\d+)/config", self._get_config),
            (r"POST /qemu/(\d+)/config", self._config),
            (r"PUT /qemu/(\d+)/config", self._config),
            (r"POST /qemu/(\d+)/clone", self._clone),
            (r"PUT /qemu/(\d+)/resize", self._resize),
            (r"POST /qemu/(\d+)/status/(start|stop|shutdown)", self._power),
            (r"GET /qemu/(\d+)/status/current", lambda p, v: {"status": self._vm(v)["status"]}),
            (r"POST /qemu/(\d+)/template", self._template),
            (r"DELETE /qemu/(\d+)", self._delete),
            (r"POST /qemu/(\d+)/agent/ping", self._ping),
            (r"GET /qemu/(\d+)/agent/file-read", self._file_read),
            (r"GET /qemu/(\d+)/agent/network-get-interfaces", lambda p, v: {"result": self.interfaces.get(v, [])}),
            (r"GET /qemu/(\d+)/snapshot", lambda p, v: [{"name": n} for n in self.snapshots.get(v, [])] + [{"name": "current"}]),
            (r"POST /qemu/(\d+)/snapshot/([\w-]+)/rollback", lambda p, v, s: "UPID:rollback"),
            (r"POST /qemu/(\d+)/snapshot", self._snapshot),
            (r"DELETE /qemu/(\d+)/snapshot/([\w-]+)", self._snapshot_delete),
            (r"GET /storage/([\w-]+)/content", self._content),
            (r"GET /storage/([\w-]+)/content/(.+)", self._content_one),
            (r"GET /storage/([\w-]+)/status", lambda p, s: self.storage_status),
            (r"GET /tasks", lambda p: self.active_tasks),
            (r"GET /time", lambda p: {"time": self.time}),
            (r"DELETE /storage/([\w-]+)/content/(.+)", self._content_delete),
            (r"POST /vzdump", self._vzdump),
            (r"POST /storage/([\w-]+)/download-url", self._download),
        ]

    def _vm(self, vmid):
        if vmid not in self.vms:
            raise ApiError("GET", str(vmid), 500, f"VM {vmid} does not exist")
        return self.vms[vmid]

    def _list(self, params):
        out = []
        for vmid, vm in self.vms.items():
            out.append({"vmid": vmid, "name": vm["name"], "template": 1 if vm["template"] else 0,
                        "status": vm["status"], "tags": vm["config"].get("tags", ""),
                        **({"lock": vm["config"]["lock"]} if vm["config"].get("lock") else {}),
                        "maxmem": int(vm["config"].get("memory", 0)) * 1024 * 1024,
                        "maxdisk": 20 * 1024 ** 3})
        return out

    def _create(self, params):
        vmid = int(params["vmid"])
        if vmid in self.vms:
            raise ApiError("POST", "/qemu", 500, f"VM {vmid} already exists")
        if params.get("archive"):
            return self._restore(vmid, params)
        if params.get("tags") and params.get("pool"):
            # PVE checks tags on create against /vms/<vmid>, before pool membership.
            raise ApiError("POST", "/qemu", 403, f"Permission check failed (/vms/{vmid}, VM.Config.Options)")
        config = {k: v for k, v in params.items() if k != "vmid"}
        config["scsi0"] = config.get("scsi0", "") + ",size=3G"
        self.vms[vmid] = {"name": params.get("name", ""), "template": False, "status": "stopped", "config": config}
        return "UPID:create"

    def _get_config(self, params, vmid):
        vm = self._vm(vmid)
        return {**copy.deepcopy(vm["config"]), **({"template": 1} if vm["template"] else {})}

    def _config(self, params, vmid):
        vm = self._vm(vmid)
        for key in (params.pop("delete", "") or "").split(","):
            vm["config"].pop(key, None)
        vm["config"].update(params)
        if "name" in params:
            vm["name"] = params["name"]
        return None

    def _clone(self, params, vmid):
        source = self._vm(vmid)
        newid = int(params["newid"])
        if newid in self.vms:
            raise ApiError("POST", "/clone", 500, f"VM {newid} already exists")
        config = copy.deepcopy(source["config"])
        config["name"] = params["name"]
        self.vms[newid] = {"name": params["name"], "template": False, "status": "stopped", "config": config}
        return "UPID:clone"

    def _resize(self, params, vmid):
        vm = self._vm(vmid)
        vm["config"]["scsi0"] = re.sub(r"size=[^,]+", f"size={params['size']}", vm["config"].get("scsi0", ""))
        return None

    def _power(self, params, vmid, action):
        self._vm(vmid)["status"] = "running" if action == "start" else "stopped"
        return f"UPID:{action}"

    def _template(self, params, vmid):
        vm = self._vm(vmid)
        vm["template"] = True
        return "UPID:template"

    def _delete(self, params, vmid):
        self._vm(vmid)
        del self.vms[vmid]
        return "UPID:delete"

    def _ping(self, params, vmid):
        if self._vm(vmid)["status"] != "running":
            raise ApiError("POST", "ping", 500, "QEMU guest agent is not running")
        return {}

    def _file_read(self, params, vmid):
        return {"content": self.files.get((vmid, params["file"]), "ssh-ed25519 AAAAFAKEKEY0 root@fake\n")}

    def _snapshot(self, params, vmid):
        self.snapshots.setdefault(vmid, []).append(params["snapname"])
        return "UPID:snapshot"

    def _snapshot_delete(self, params, vmid, name):
        self.snapshots[vmid].remove(name)
        return "UPID:delsnapshot"

    def _content(self, params, storage):
        if params.get("content") == "backup":
            return [{"volid": volid, "vmid": dump["owner"], "content": "backup", "notes": dump.get("notes", "").split("\n")[0],
                     **{key: dump[key] for key in ("ctime", "protected") if key in dump}}  # as Proxmox VE: the first line only
                    for volid, dump in self.backups.items() if volid.startswith(f"{storage}:")
                    and ("vmid" not in params or dump["owner"] == int(params["vmid"]))]
        return [{"volid": v} for v in self.storage.get(storage, [])]

    def _content_one(self, params, storage, volid):
        if volid not in self.backups:
            raise ApiError("GET", volid, 500, f"volume {volid} does not exist")
        return {"path": "/x", "size": 1, "used": 1, "format": "vma.zst", "notes": self.backups[volid].get("notes", ""), "protected": self.backups[volid].get("protected", 0)}

    def _content_delete(self, params, storage, volid):
        if volid not in self.backups:
            raise ApiError("DELETE", volid, 500, f"volume {volid} does not exist")
        del self.backups[volid]
        return "UPID:imgdel"

    def _vzdump(self, params):
        vmid = int(params["vmid"])
        volid = f"{params['storage']}:backup/vzdump-qemu-{vmid}-{len(self.backups):04d}.vma.zst"
        self.backups[volid] = {"owner": vmid, "vm": copy.deepcopy(self._vm(vmid)), "notes": params.get("notes-template", ""), "ctime": 1765400000}
        return "UPID:vzdump"

    def _restore(self, vmid, params):
        dump = self.backups.get(params["archive"])
        if not dump:
            raise ApiError("POST", "/qemu", 500, f"archive {params['archive']} does not exist")
        vm = copy.deepcopy(dump["vm"])
        vm["status"] = "stopped"
        if params.get("pool"):
            vm["config"]["pool"] = params["pool"]
        if params.get("name"):  # Proxmox VE takes settings with a restore, in place of the dump's
            vm["name"] = vm["config"]["name"] = params["name"]
        self.vms[vmid] = vm
        return "UPID:qmrestore"

    def _download(self, params, storage):
        self.storage.setdefault(storage, []).append(f"{storage}:import/{params['filename']}")
        return "UPID:download"
