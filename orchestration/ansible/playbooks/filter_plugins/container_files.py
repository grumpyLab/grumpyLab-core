"""Where a container's files may lie on a Podman host (docs/specifications/technical-specification.md#the-pod-layout).

One judgment for three places: the core's own quadlets (tests/test_container_files.py), a configuration's settings
(scripts/pod_layout_config.py) and the containers on a host (validate-podman-services.yml).
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path, PurePosixPath
import re
import shlex
from typing import NamedTuple


def _rules():
    """The role's own rules: they know the base folders."""
    path = Path(__file__).resolve().parents[2] / "roles/pod_layout/filter_plugins/pod_layout.py"
    spec = importlib.util.spec_from_file_location("pod_layout_rules", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pod_folders = _rules().pod_folders
# Each part, and in which base folder it may be. export/ isn't here: a service's own container never mounts it.
PLACES = {"config": ("local", "pods"), "secrets": ("local",), "data": ("local", "pods"), "cache": ("scratch",), "tmp": ("local",)}
# What the core's own containers need besides their parts, with the reason. A service's entry names the same.
NEEDS = {
    "cert-get-put": {"makes_secrets": "certbot makes the private keys"},
    "mail-hub": {"host_files": {"/etc/ssl/certs": "it checks the provider's certificate against the host's CAs"}},
}
# Where files of the core's containers still lie, and the ticket that moves them. This list only gets shorter: a test
# fails for a line that nothing uses any more. "/" stands for any path, where a setting chooses it.
OLD_PLACES = ()

# Whose own ticket is done, but whose files may still be there on a host where nobody has moved them (make pod-move-in).
MOVED = (
    ("cert-get-put", "/etc/cert_get_put"),
    *(("cert-get-put", f"/var/lib/cert_get_put/{name}") for name in ("timer", "staging", "custom", "production")),
    ("lab-watcher", "/etc/lab-watcher"),
    ("lab-watcher", "/var/lib/lab-watcher"),
    ("mail-hub", "/etc/mail-hub"),
    ("mail-hub", "/var/lib/mail-hub"),
    # Only what its container gets: the folders themselves hold files of its program on the host, too.
    *(("playbook-runner", path) for path in ("/etc/playbook-runner/key", "/var/lib/playbook-runner/core", "/var/lib/playbook-runner/config")),
)
# What podman's options and a quadlet's keys do to files. One that isn't here is refused, because nobody has looked at it.
HARMLESS_VALUES = set("""name network net user workdir entrypoint env hostname label cap-add cap-drop security-opt pull log-driver log-opt memory
    memory-swap cpus cpu-shares pids-limit tmpfs shm-size stop-timeout stop-signal restart publish add-host dns dns-search dns-option group-add annotation
    ulimit sysctl health-cmd health-interval health-retries health-start-period health-timeout health-on-failure arch platform timeout tz umask expose ip ip6
    mac-address cgroups sdnotify userns uidmap gidmap device""".split())
HARMLESS_FLAGS = set("rm init read-only read-only-tmpfs tty interactive detach replace quiet no-healthcheck no-hosts no-hostname publish-all tls-verify".split())
SHORT = {"e": "env", "h": "hostname", "l": "label", "m": "memory", "p": "publish", "u": "user", "w": "workdir", "v": "volume",
         "d": "detach", "i": "interactive", "t": "tty", "q": "quiet", "P": "publish-all"}
HARMLESS_KEYS = set("""ContainerName Image Exec Entrypoint Network NetworkAlias User Group WorkingDir Environment EnvironmentHost HostName Label Annotation AddCapability
    DropCapability NoNewPrivileges ReadOnly ReadOnlyTmpfs PublishPort ExposeHostPort AddHost DNS DNSOption DNSSearch IP IP6 LogDriver LogOpt Memory PidsLimit Pull Notify
    RunInit StopSignal StopTimeout Timezone Tmpfs ShmSize Ulimit Sysctl UserNS UIDMap GIDMap SubUIDMap SubGIDMap GroupAdd AutoUpdate CgroupsMode StartWithPod
    SecurityLabelDisable SecurityLabelType SecurityLabelLevel SecurityLabelFileType SecurityLabelNested AddDevice ServiceName
    HealthCmd HealthInterval HealthRetries HealthStartPeriod HealthTimeout HealthOnFailure
    HealthStartupCmd HealthStartupInterval HealthStartupRetries HealthStartupSuccess HealthStartupTimeout""".split())
# Podman's own options that take the next word, before the command: podman --log-level error run ...
GLOBAL_VALUES = set("""--cgroup-manager --config --conmon --connection -c --events-backend --hooks-dir --identity --imagestore --log-level --module --network-cmd-path
    --network-config-dir --out --root --runroot --runtime --runtime-flag --ssh --storage-driver --storage-opt --tmpdir --url --volumepath""".split())
SECRETS = ("the key Secret", "the option --secret")
STARTS = {"run": None, "create": None, "container": {"run", "create", "clone"}, "pod": {"create"}, "kube": {"play"}, "play": {"kube"}, "compose": {"up", "run", "create", "start"}}


class Mount(NamedTuple):
    source: str               # on the host; not a path for a volume of Podman's own
    target: str
    read_only: bool
    options: tuple = ()
    environment: bool = False  # a file that Podman reads, not a mount
    unknown: str = ""          # not a mount but something that this check can't judge


def inside(path: str, folder: str) -> bool:
    """Whether a path is the folder or below it, as the text says it."""
    return PurePosixPath(path) == PurePosixPath(folder) or PurePosixPath(folder) in PurePosixPath(path).parents


def problem(service: str, mount: Mount, needs: dict | None = None, given: dict | None = None) -> str:
    """Why this place isn't one for a file of this service's container; empty when it is. `given` are the installation's base folders."""
    folders = pod_folders(given)
    needs = NEEDS.get(service, {}) if needs is None else needs
    source = mount.source
    if mount.unknown:
        return f"{mount.unknown}: " + ("a secret is a file in secrets/, not one of Podman's own" if mount.unknown in SECRETS else "this check doesn't know what that does to files")
    if not source.startswith("/"):
        return f"{source or 'an unnamed volume'} for {mount.target} is a volume of Podman's own"
    path = PurePosixPath(source)
    if ".." in path.parts or "%" in source or "$" in source:
        return f"{source} isn't a plain path"
    if source in (needs.get("host_files") or {}):
        return "" if mount.read_only else f"{source} is the host's, and the container may write there"
    place = next((place for place, folder in folders.items() if inside(source, folder)), "")
    parts = path.relative_to(folders[place]).parts if place else ()
    if not place or not parts or parts[0] != service:
        return f"{source} is outside this service's folders"
    if len(parts) == 1:
        return f"{source} is the service's whole folder"
    part = parts[1]
    if place not in PLACES.get(part, ()):
        return f"{source}: {part} has no place in {folders[place]}/{service}" if part != "export" else f"{source}: a service's own container doesn't get export/"
    if mount.environment:
        return "" if part == "secrets" else f"{source}: an environment file is in secrets/"
    if place != "local" and "Z" in mount.options:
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


def option_mounts(words: list[str]) -> tuple[list[Mount], int]:
    """What podman's options mount, and the environment files they name, up to the first word that is no option; and where that is."""
    found, index = [], 0

    def take(name: str, value: str | None) -> None:
        """One option by its long name; None where the value is the next word."""
        nonlocal index
        if name in HARMLESS_FLAGS:
            return
        if value is None:
            index += 1
            value = words[index] if index < len(words) else ""
        if name == "volume":
            found.append(_volume(value))
        elif name == "mount":
            found.append(_mount(value))
        elif name == "env-file":
            found.append(Mount(value, "", True, environment=True))
        elif name not in HARMLESS_VALUES:
            found.append(Mount("", "", False, unknown=f"the option {name if name.startswith('-') else '--' + name}"))

    while index < len(words) and words[index].startswith("-") and words[index] not in ("-", "--"):
        word = words[index]
        if word.startswith("--"):
            name, equals, value = word[2:].partition("=")
            known = name in HARMLESS_FLAGS | HARMLESS_VALUES | {"volume", "mount", "env-file"}
            take(name, value if equals or not known else None)
        else:  # -v /a:/b, -v/a:/b and -tv /a:/b
            for position, letter in enumerate(word[1:], 2):
                name = SHORT.get(letter)
                if name in HARMLESS_FLAGS:
                    continue
                take(name or f"-{letter}", word[position:].removeprefix("=") or None if name else "")
                break
        index += 1
    return [mount for mount in found if mount], index


def command_mounts(words: list[str]) -> list[Mount]:
    """The same for a whole command that starts a container; what comes after the image is the container's."""
    start = next((index for index, word in enumerate(words) if word in ("run", "create")), None)
    if start is None:
        return [Mount("", "", False, unknown=f"the command {' '.join(words[:4])}")]
    return option_mounts(words[start + 1:])[0]


def starts_container(text: str) -> bool:
    """Whether a file's text starts a container with podman: in a line, in quotes, as a list, or with one of Ansible's modules.

    It doesn't see docker, podman-compose, or a command whose words come from variables."""
    text = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    if re.search(r"\bcontainers\.podman\.|^\s*(?:-\s+)?podman_(?:container|containers|pod|play)\s*:", text, re.M):
        return True
    words = [word for word in re.findall(r"[^\s'\",\[\](){}`]+", text) if word not in ("-", "\\")]
    for index, word in enumerate(words):
        if PurePosixPath(word).name != "podman":
            continue
        rest = words[index + 1:index + 24]
        while rest and rest[0].startswith("-"):
            rest = rest[2 if rest[0] in GLOBAL_VALUES else 1:]
        if rest and rest[0] in STARTS and (STARTS[rest[0]] is None or set(rest[1:2]) & STARTS[rest[0]]):
            return True
    return False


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
        if key == "Volume":
            found.append(_volume(value))
        elif key == "Mount":
            found.append(_mount(value))
        elif key == "EnvironmentFile":
            found.append(Mount(value.removeprefix("-"), "", True, environment=True))
        elif key == "PodmanArgs":
            words = shlex.split(value)
            mounts, end = option_mounts(words)
            found += mounts + ([Mount("", "", False, unknown=f"{words[end]} in PodmanArgs")] if end < len(words) else [])
        elif key not in HARMLESS_KEYS:
            found.append(Mount("", "", False, unknown=f"the key {key}"))
    return name, [mount for mount in found if mount]


def container_sources(lines: list[str]) -> list[str]:
    """Every path of the host that a container mounts, for the host to follow its links."""
    return sorted({mount["Source"] for line in lines for mount in json.loads(line).get("Mounts") or [] if mount.get("Type") == "bind"})


def container_files(lines: list[str], services: list | None = None, resolved: list | None = None, given: dict | None = None) -> dict:
    """What `podman inspect` says of each container, one JSON object with Name and Mounts in a line, judged.

    `resolved` is where container_sources really lead, in the same order. A path has to be right as it is written and where it
    leads. `wrong` is outside the layout; `old` is in a place from before it, whose ticket is named."""
    sources = container_sources(lines)
    if resolved is not None and len(resolved) != len(sources):
        raise ValueError("the host didn't follow every path")
    leads = dict(zip(sources, resolved or sources))
    entries = {entry.get("name"): entry for entry in services or [] if isinstance(entry, dict)}
    wrong, old = [], []
    for line in lines:
        container = json.loads(line)
        service = container["Name"]
        needs = {key: entries[service].get(key) for key in ("makes_secrets", "host_files")} if service in entries else None
        for found in container.get("Mounts") or []:
            source = found.get("Source", "") if found.get("Type") == "bind" else ""
            mount = Mount(source, found.get("Destination", ""), not found.get("RW", True))
            why = problem(service, mount, needs, given)
            if not why and (end := leads.get(source, source)) != source and (further := problem(service, mount._replace(source=end), needs, given)):
                why = f"{source} is a link, and {further}"
            if why and (ticket := old_place(service, source)):
                old.append(f"{service}: {source} moves with {ticket}")
            elif why and any(name == service and inside(source, folder) for name, folder in MOVED):
                old.append(f"{service}: {source} is to be moved: make pod-move-in SERVICE={service}")
            elif why:
                wrong.append(f"{service}: {why}")
    return {"wrong": sorted(set(wrong)), "old": sorted(set(old))}


def old_folders(_=None) -> list[str]:
    """The folders of OLD_PLACES that have a name of their own, and the one where all containers' secrets lay together."""
    return sorted({"/etc/grumpylab/podman"} | {folder for _, folder, _ in OLD_PLACES if folder != "/"} | {folder for _, folder in MOVED})


class FilterModule:
    def filters(self):
        return {"container_files": container_files, "container_sources": container_sources, "container_old_folders": old_folders,
                "pod_folders": pod_folders}
