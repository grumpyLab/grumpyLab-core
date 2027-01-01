"""Run commands and copy files on one agent sandbox guest (Tier 2).

`sandbox exec` and `sandbox copy` run without a prompt, so they refuse
anything that is not plainly a sandbox guest, with the same checks as
`sandbox converge` (sandbox_converge.resolve_guest): an `sbx-*` name in the
generated SSH config, at an address inside the nested NAT subnet, or on the
isolated test network behind such a guest.

Only the address is taken from the generated file, and the guest before it. Every SSH setting is built
here from the repository configuration and given on the command line with no
configuration file, so neither that file nor the caller can change the user,
the key, the jump, the pinned host keys, or the forwarding settings. The
caller's text is one argument after `--`, which ssh never reads as an option.

Local files are limited to this checkout, without secrets or Terraform state.
Files pulled from a guest are untrusted and land only in `.sandbox/<guest>/`.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shlex
import subprocess
from typing import Callable

from checkout_paths import tree
from proxmox_config import Config, ssh_env
from sandbox_converge import AGENT_SSH_CONFIG, ConvergeError, resolve_way

SCRATCH = ".sandbox"
DEFAULT_TIMEOUT = 900
TIMED_OUT = 124
SSH_FAILED = 255


class ExecError(ConvergeError):
    pass


@dataclass
class GuestCommand:
    guest: str
    address: str
    argv: list[str]
    stdin: Path | None = None
    stdout: Path | None = None


def jump_command(root: Path, jump: str) -> str:
    """The only way to a guest: through the sandbox host, with the agent SSH configuration."""
    return f"ssh -F {shlex.quote(str(tree(root) / AGENT_SSH_CONFIG))} -W %h:%p {jump}"


def ssh_argv(config: Config, guest: str, address: str, command: str, root: Path,
             through: tuple[str, str] | None = None) -> list[str]:
    """ssh to the guest; `through` is the name and address of the guest it is behind."""
    proxy = None
    if through:
        # The same connection to that guest, which only passes this one on. Its own % signs are doubled,
        # because the outer ssh replaces them first.
        first = [part.replace("%", "%%") for part in _ssh_options(config, through[1], root)]
        proxy = f"{shlex.join(first)} -W %h:%p -- {shlex.quote(through[0])}"
    return _ssh_options(config, address, root, proxy) + ["--", guest, command]


def _ssh_options(config: Config, address: str, root: Path, proxy: str | None = None) -> list[str]:
    inner = config.sandbox["inner"]
    host = config.sandbox_host_address()
    if not host:
        raise ExecError("sandbox host address is not configured")
    options = {
        "HostName": address,
        "Port": "22",
        "User": inner["guest"]["user"],
        "IdentityFile": '"${GRUMPYLAB_SECRETS_DIR}/agent-rw.key"',
        "IdentitiesOnly": "yes",
        "IdentityAgent": "none",
        "ProxyCommand": proxy or jump_command(root, f"{config.target('sandbox').ssh_user}@{host}"),
        "UserKnownHostsFile": f'"{tree(root) / inner["known_hosts"]}"',
        "GlobalKnownHostsFile": "/dev/null",
        "StrictHostKeyChecking": "yes",
        "UpdateHostKeys": "no",
        "BatchMode": "yes",
        "ForwardAgent": "no",
        "ForwardX11": "no",
        "ClearAllForwardings": "yes",
        "PermitLocalCommand": "no",
        "ControlMaster": "no",
        "ControlPath": "none",
        "ConnectTimeout": "20",
        "ServerAliveInterval": "15",
        "ServerAliveCountMax": "4",
    }
    argv = ["ssh", "-F", "/dev/null", "-T"]
    for name, value in options.items():
        argv += ["-o", f"{name}={value}"]
    return argv


def local_file(root: Path, name: str) -> Path:
    """A file in this checkout that may be sent to a guest."""
    base = root.resolve()
    path = (base / name).resolve()
    try:
        parts = path.relative_to(base).parts
    except ValueError:
        raise ExecError(f"refusing {name!r}: only files inside this checkout can be sent to a guest") from None
    lower = [part.lower() for part in parts]  # macOS file names ignore case
    last = lower[-1] if lower else ""
    if (not lower or lower[0] == "secrets" or ".git" in lower or ("secrets", "runtime") in zip(lower, lower[1:])
            or (last.startswith(".env") and last != ".env.example") or last.startswith("kubeconfig")
            or last.endswith((".tfvars", ".tfplan", ".tfstate", ".key", ".agekey")) or ".tfstate." in last):
        raise ExecError(f"refusing {name!r}: secrets, keys, Terraform state and Git data stay off the sandbox")
    if not path.is_file():
        raise ExecError(f"no file {name!r} in this checkout")
    return path


def interpreter(script: Path) -> str:
    """The script's `#!` line as a command, or bash."""
    with script.open("rb") as handle:
        first = handle.readline(256).decode(errors="replace").strip()
    return shlex.join(first[2:].split()) if first.startswith("#!") and first[2:].strip() else "bash"


def plan_exec(config: Config, guest: str, command: str = "", script: str | None = None, *,
              root: Path | None = None) -> GuestCommand:
    """`command` on the guest, or a local script file with `command` as its arguments.

    The guest's shell reads `command`, so pipes and quotes in it apply there.
    """
    root = root or config.root
    address, through = resolve_way(config, guest, root)
    command = command.strip()
    stdin = None
    if script is not None:
        stdin = local_file(root, script)
        # A file rather than `bash -s`: a command in the script that reads its
        # standard input would otherwise swallow the rest of the script.
        command = ('f=$(mktemp) || exit 125; trap \'rm -f "$f"\' EXIT; cat > "$f" || exit 125; '
                   f'{interpreter(stdin)} "$f" </dev/null {command}').rstrip()
    if not command:
        raise ExecError("nothing to run: give a command after `--`, or --script FILE")
    if command.startswith("-"):
        raise ExecError(f"refusing {command!r}: a command cannot start with a dash")
    return GuestCommand(guest, address, ssh_argv(config, guest, address, command, root, through), stdin=stdin)


def plan_push(config: Config, guest: str, source: str, remote: str, *, root: Path | None = None) -> GuestCommand:
    """Copy one file of this checkout to a path on the guest."""
    root = root or config.root
    address, through = resolve_way(config, guest, root)
    path = local_file(root, source)
    return GuestCommand(guest, address, ssh_argv(config, guest, address, f"cat > {_remote(remote)}", root, through),
                        stdin=path)


def plan_pull(config: Config, guest: str, remote: str, *, root: Path | None = None) -> GuestCommand:
    """Copy one file from the guest to .sandbox/<guest>/ in this checkout."""
    root = root or config.root
    address, through = resolve_way(config, guest, root)
    quoted = _remote(remote)
    name = remote.rsplit("/", 1)[-1]
    if name in ("", ".", ".."):
        raise ExecError(f"refusing {remote!r}: give the path of one file")
    folder = root / SCRATCH / guest
    if folder.resolve() != root.resolve() / SCRATCH / guest:
        raise ExecError(f"refusing to write through a link at {SCRATCH}/{guest}")
    return GuestCommand(guest, address, ssh_argv(config, guest, address, f"cat < {quoted}", root, through),
                        stdout=folder / name)


def _remote(path: str) -> str:
    if not path or "\n" in path or "\0" in path:
        raise ExecError("give a path on the guest")
    return shlex.quote(path)


def run_guest(plan: GuestCommand, runner: Callable[..., object] = subprocess.run, *, root: Path,
              timeout: float = DEFAULT_TIMEOUT, quiet: bool = False, environ: dict | None = None) -> int:
    """Run the planned command; return the guest's exit code (124 on timeout, 255 if ssh failed)."""
    streams: dict = {"stderr": subprocess.DEVNULL} if quiet else {}
    partial = None
    source = plan.stdin.open("rb") if plan.stdin else None
    try:
        if plan.stdout:
            plan.stdout.parent.mkdir(parents=True, exist_ok=True)
            partial = plan.stdout.with_name(plan.stdout.name + ".part")
            partial.unlink(missing_ok=True)
            streams["stdout"] = partial.open("xb")
        try:
            result = runner(plan.argv, env=ssh_env(environ, root), stdin=source or subprocess.DEVNULL,
                            timeout=timeout, check=False, **streams)
            code = int(getattr(result, "returncode", 1))
        except subprocess.TimeoutExpired:
            code = TIMED_OUT
    finally:
        if source:
            source.close()
        if partial and "stdout" in streams:
            streams["stdout"].close()
    if partial:
        if code == 0:
            os.replace(partial, plan.stdout)
        else:
            partial.unlink(missing_ok=True)
    return code
