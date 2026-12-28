"""Where a container's files may lie on a Podman host (docs/technical-specification.md#the-pod-layout).

One judgment for three places: the core's own quadlets (tests/test_container_files.py), a configuration's settings
(scripts/pod_layout_config.py) and the containers on a host (validate-podman-services.yml).
"""

from __future__ import annotations

import json
from pathlib import PurePosixPath
import shlex
from typing import NamedTuple

LOCAL, PODS, SCRATCH = "/local/pods", "/vol/pods", "/vol/scratch"
# Each part, and where it may be. export/ isn't here: a service's own container never mounts it.
PLACES = {"config": (LOCAL, PODS), "secrets": (LOCAL,), "data": (LOCAL, PODS), "cache": (SCRATCH,), "tmp": (LOCAL,)}
# What the core's own containers need besides their parts, with the reason. A service's entry names the same.
NEEDS = {
    "cert-get-put": {"makes_secrets": "certbot makes the private keys"},
    "mail-hub": {"host_files": {"/etc/ssl/certs": "it checks the provider's certificate against the host's CAs"}},
}
# Where files of the core's containers still lie, and the ticket that moves them. This list only gets shorter: a test
# fails for a line that nothing uses any more. "/" stands for any path, where a setting chooses it.
OLD_PLACES = (
    ("cert-get-put", "/var/lib/cert_get_put", "#465"),
    ("cert-get-put", "/etc/cert_get_put", "#465"),
    ("lab-watcher", "/etc/lab-watcher", "#462"),
    ("lab-watcher", "/var/lib/lab-watcher", "#462"),
    ("mail-hub", "/etc/mail-hub", "#463"),
    ("mail-hub", "/var/lib/mail-hub", "#463"),
    ("package-cache", "/", "#488"),
    ("playbook-runner", "/etc/playbook-runner", "#532"),
    ("playbook-runner", "/var/lib/playbook-runner", "#532"),
)


class Mount(NamedTuple):
    source: str               # on the host; not a path for a volume of Podman's own
    target: str
    read_only: bool
    options: tuple = ()
    environment: bool = False  # a file that Podman reads, not a mount


def inside(path: str, folder: str) -> bool:
    """Whether a path is the folder or below it, as the text says it."""
    return PurePosixPath(path) == PurePosixPath(folder) or PurePosixPath(folder) in PurePosixPath(path).parents


def problem(service: str, mount: Mount, needs: dict | None = None) -> str:
    """Why this place isn't one for a file of this service's container; empty when it is."""
    needs = NEEDS.get(service, {}) if needs is None else needs
    source = mount.source
    if not source.startswith("/"):
        return f"{source or 'an unnamed volume'} for {mount.target} is a volume of Podman's own"
    path = PurePosixPath(source)
    if ".." in path.parts or "%" in source or "$" in source:
        return f"{source} isn't a plain path"
    if source in (needs.get("host_files") or {}):
        return "" if mount.read_only else f"{source} is the host's, and the container may write there"
    root = next((place for place in (LOCAL, PODS, SCRATCH) if inside(source, place)), None)
    parts = path.relative_to(root).parts if root else ()
    if not root or not parts or parts[0] != service:
        return f"{source} is outside this service's folders"
    if len(parts) == 1:
        return f"{source} is the service's whole folder"
    part = parts[1]
    if root not in PLACES.get(part, ()):
        return f"{source}: {part} has no place in {root}/{service}" if part != "export" else f"{source}: a service's own container doesn't get export/"
    if mount.environment:
        return "" if part == "secrets" else f"{source}: an environment file is in secrets/"
    if root != LOCAL and "Z" in mount.options:
        return f"{source}: the option Z doesn't work on network storage"
    if part in ("config", "secrets") and not mount.read_only:
        store = part == "secrets" and len(parts) > 2 and parts[2] == "store"
        if not (store and needs.get("makes_secrets")):
            return f"{source}: the container may write in {part}/"
    return ""


def old_place(service: str, source: str) -> str:
    """The ticket that moves this file, when it is in a place from before the layout."""
    return next((ticket for name, folder, ticket in OLD_PLACES if name == service and source.startswith("/") and inside(source, folder)), "")


def _volume(text: str) -> Mount:
    """`source:target:options`; with one word only, that is the target of an unnamed volume."""
    words = text.split(":")
    source, target = (words[0], words[1]) if len(words) > 1 else ("", words[0])
    options = tuple(words[2].split(",")) if len(words) > 2 else ()
    return Mount(source, target, "ro" in options, options)


def _mount(text: str) -> Mount | None:
    fields = dict(word.partition("=")[::2] for word in text.split(","))
    if fields.get("type", "volume") in ("tmpfs", "ramfs", "devpts"):
        return None
    names = {"src": "source", "dst": "target", "destination": "target", "readonly": "ro"}
    fields = {names.get(name, name): value for name, value in fields.items()}
    return Mount(fields.get("source", ""), fields.get("target", ""), "ro" in fields and fields["ro"] in ("", "true"),
                 ("Z",) if fields.get("relabel") == "private" else ())


def command_mounts(words: list[str]) -> list[Mount]:
    """What the arguments that start a container mount, and the environment files they name."""
    found, index = [], 0
    while index < len(words):
        option, equals, value = words[index].partition("=")
        if option in ("-v", "--volume", "--mount", "--env-file"):
            if not equals:
                index += 1
                value = words[index] if index < len(words) else ""
            found.append(Mount(value, "", True, environment=True) if option == "--env-file" else _mount(value) if option == "--mount" else _volume(value))
        elif option.startswith("-v") and not option.startswith("--"):
            found.append(_volume(words[index][2:]))
        index += 1
    return [mount for mount in found if mount]


def quadlet(text: str) -> tuple[str, list[Mount]]:
    """The container's name in a quadlet, and what it mounts."""
    name, found, section = "", [], ""
    for line in text.replace("\\\n", " ").splitlines():
        line = line.strip()
        if line.startswith("["):
            section = line
        key, equals, value = line.partition("=")
        if section != "[Container]" or not equals or line.startswith(("#", ";")):
            continue
        key, value = key.strip(), value.strip()
        if key == "ContainerName":
            name = value
        elif key == "Volume":
            found.append(_volume(value))
        elif key == "Mount":
            found.append(_mount(value))
        elif key == "EnvironmentFile":
            found.append(Mount(value.removeprefix("-"), "", True, environment=True))
        elif key in ("PodmanArgs", "GlobalArgs"):
            found += command_mounts(shlex.split(value))
    return name, [mount for mount in found if mount]


def container_files(lines: list[str], services: list | None = None) -> dict:
    """What `podman inspect` says of each container, one JSON object with Name and Mounts in a line, judged.

    `wrong` is outside the layout; `old` is in a place from before it, whose ticket is named."""
    entries = {entry.get("name"): entry for entry in services or [] if isinstance(entry, dict)}
    wrong, old = [], []
    for line in lines:
        container = json.loads(line)
        service = container["Name"]
        needs = {key: entries[service].get(key) for key in ("makes_secrets", "host_files")} if service in entries else None
        for found in container.get("Mounts") or []:
            source = found.get("Source", "") if found.get("Type") == "bind" else ""
            mount = Mount(source, found.get("Destination", ""), not found.get("RW", True))
            why = problem(service, mount, needs)
            if why and (ticket := old_place(service, source)):
                old.append(f"{service}: {source} moves with {ticket}")
            elif why:
                wrong.append(f"{service}: {why}")
    return {"wrong": sorted(set(wrong)), "old": sorted(set(old))}


def old_folders(_=None) -> list[str]:
    """The folders of OLD_PLACES that have a name of their own."""
    return sorted({folder for _, folder, _ in OLD_PLACES if folder != "/"})


class FilterModule:
    def filters(self):
        return {"container_files": container_files, "container_old_folders": old_folders}
