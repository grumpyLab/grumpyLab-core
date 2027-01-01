#!/usr/bin/env python3
"""Where a checkout finds its configuration and its keys: the one lookup rule.

Configuration. GRUMPYLAB_CONFIG_DIR names the configuration tree, an absolute
path; unset, it is this checkout, as before the repository split. `side` decides
whether a path belongs to the core or to the configuration, and `tree()` gives
the two folders. It fails closed: a set value that is empty, relative or wrong,
or a tree whose grumpylab-config.yaml is missing or unclear, raises ConfigError,
which is a SystemExit so that no `except Exception` can fall back to another
tree. `require_live` refuses a tree marked `example: true` for anything that
reaches a live system (docs/specifications/data-specification.md#configuration-tree).

The core's commit. `require_core_commit` refuses a core at another commit than the
configuration's core.ref for anything that changes a live system
(docs/specifications/technical-specification.md#the-core-commit). The Makefile asks it for every
target that it doesn't list as free, and so do the scripts that are started without make.

Keys.
They belong to the configuration that GRUMPYLAB_CONFIG_DIR names: its main
checkout's `secrets/runtime`, which is gitignored. A git worktree of it always
uses the main checkout's folder, even when the worktree has a folder of that
name: a leftover one is usually empty, and using it looks like a missing key.
The core has no key folder. Without a configuration, or with the core itself as
the configuration, whoever asks for the folder gets KeyFolderError, which says
what to set. So a script asks only when it needs a key. The Makefile,
scripts/lib/paths.sh, scripts/operator_env.py, scripts/coordinator_github.py,
scripts/proxmox_config.py and scripts/env_set.py all use this file. Explicit settings
(GRUMPYLAB_SECRETS_DIR, GRUMPYLAB_KEY_DIR, the *_KEY_FILE names) still win.

The agent SSH keys (agent-ro.key, agent-rw.key) are the configuration's when its key
folder holds either; otherwise, on an agent host, the fetched set's
(scripts/agent_secrets.py), which the role writes under those names. A set that
is expired or lacks a key is an error, not a fall back to an empty folder.

  checkout_paths.py main-checkout ROOT       the main checkout, or nothing if ROOT is it
  checkout_paths.py secrets-dir ROOT         the key folder for ROOT
  checkout_paths.py agent-keys-dir ROOT      the folder of the agent SSH keys for ROOT
  checkout_paths.py config-dir               the configuration tree
  checkout_paths.py offline-config-dir       the same for goals that need none of an installation
  checkout_paths.py check-config-dir         the configuration make check uses
  checkout_paths.py own-configuration        yes or no: does this checkout hold one
  checkout_paths.py live-config-dir          the same, refused for an example
  checkout_paths.py core-commit change|preview CONFIG [COMMIT]
                                             ok, when this core is at CONFIG's core.ref, or at the
                                             COMMIT that the command names; a preview is only warned
  checkout_paths.py path RELATIVE            a path of the core or the configuration
  checkout_paths.py core-dir-from ROOT       the core, relative to a Terraform root
  checkout_paths.py key-path VALUE ROOT      a key path the operator gives, made absolute

Standard library only: make and the recipe shell run it with the host's python3.
"""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
import sys
from typing import Mapping

WORKTREE_MARKER = "/.claude/worktrees/"
RUNTIME = Path("secrets/runtime")

CORE = Path(__file__).resolve().parents[1]
CONFIG_VARIABLE = "GRUMPYLAB_CONFIG_DIR"
MARKER = "grumpylab-config.yaml"
# The configuration's paths (docs/specifications/data-specification.md#configuration-tree).
# Everything else is the core's.
CONFIG_PATHS = (
    MARKER,
    "hosts",
    "iac/terraform/environments",
    "metadata/config",
    "metadata/inventory",
    "metadata/networks",
    "services/dns/config.yaml",
    "services/dns/zones",
)
CORE_EXCEPTIONS = ("metadata/config/shared/templates",)
EXAMPLE_LINE = re.compile(r"^example:\s*(\S+?)\s*(#.*)?$")


class ConfigError(SystemExit):
    """The configuration can't be used. Raised, never caught to fall back."""

    def __init__(self, message: str):
        super().__init__(f"{CONFIG_VARIABLE}: {message}")
        self.message = message


def _within(path: PurePosixPath, prefixes: tuple[str, ...]) -> bool:
    return any(path == PurePosixPath(prefix) or PurePosixPath(prefix) in path.parents for prefix in prefixes)


def side(relative: str | os.PathLike) -> str:
    """"config" or "core": which tree a repository path belongs to."""
    path = PurePosixPath(relative)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"not a repository path: {relative}")
    if any(path in PurePosixPath(prefix).parents for prefix in CONFIG_PATHS):
        raise ValueError(f"{relative} holds files of both sides; name the file or folder inside it")
    if _within(path, CORE_EXCEPTIONS):
        return "core"
    return "config" if _within(path, CONFIG_PATHS) else "core"


def example(config: Path) -> bool:
    """`example:` from the tree's grumpylab-config.yaml.

    Until the split moves files, a whole checkout (the core's scripts and the
    configuration's private metadata in one folder) has no such file and is the
    real configuration, as before. Any other folder without it is not a
    configuration tree: not a core alone, whose metadata/config holds only the
    core's shared files, and not a stray folder.
    """
    marker = config / MARKER
    if not marker.is_file():
        if (config / "scripts/checkout_paths.py").is_file() and (config / "metadata/config/private").is_dir():
            return False
        raise ConfigError(f"{config} has no {MARKER}, so it is not a configuration tree")
    values = [match.group(1) for match in map(EXAMPLE_LINE.match, marker.read_text().splitlines()) if match]
    if values not in (["true"], ["false"]):
        raise ConfigError(f"{marker} must say `example: true` or `example: false` once")
    return values == ["true"]


def inside(base: Path, value: object, suffixes: tuple[str, ...] = ()) -> Path:
    """The file in the folder `base` that a setting names.

    A setting names a file by its path from `base`. A path from the root, one with `..`, one
    into the key folder and one with another ending than `suffixes` are refused, so a check
    reads only what it is there to check. The rules hold for the path as written and for the
    file it leads to, links followed. The ValueError says which rule was broken, and holds
    nothing from the file.
    """
    path = PurePosixPath(value) if isinstance(value, str) and value.strip() else None
    if path is None or path.is_absolute() or ".." in path.parts:
        raise ValueError(f"{value!r} is not the path of a file inside the configuration")
    found = Path(base) / path
    target = link_target(base, found)
    if target is None:
        raise ValueError(f"{value!r} leads out of the configuration through a link")
    for step in (path, target):
        if PurePosixPath(str(step).casefold()).is_relative_to(PurePosixPath(RUNTIME)):
            raise ValueError(f"{value!r} is in the key folder")
        if suffixes and step.suffix not in suffixes:
            raise ValueError(f"{value!r} must end in {' or '.join(suffixes)}")
    return found


def link_target(base: Path, path: Path) -> PurePosixPath | None:
    """Where `path` leads, links followed, from the folder `base`; None when that is outside it."""
    resolved, top = Path(path).resolve(), Path(base).resolve()
    return PurePosixPath(resolved.relative_to(top)) if resolved.is_relative_to(top) else None


def of_the_configuration(path: str | os.PathLike) -> bool:
    """Whether a path from the top of the tree is one of the configuration's (CONFIG_PATHS)."""
    try:
        return side(path) == "config"
    except ValueError:  # a folder that holds files of both sides
        return False


def named_file(root: Path | Tree, value: object, suffixes: tuple[str, ...] = ()) -> Path:
    """`inside` for a file that must be one of the configuration's own (CONFIG_PATHS)."""
    base = root.config if isinstance(root, Tree) else root
    found = inside(base, value, suffixes)
    if not all(of_the_configuration(step) for step in (str(value), link_target(base, found))):
        raise ValueError(f"{value!r} is not one of the configuration's files")
    return found


def leads_away(config: Path, path: Path) -> bool:
    """Whether a path in the configuration leads to anything but one of its own files with the same ending, links followed."""
    target = link_target(config, path)
    return target is None or not of_the_configuration(target) or target.suffix != path.suffix


def outside_links(config: Path) -> list[str]:
    """Links in the configuration's folders that a check must not follow.

    A link may lead to another of the configuration's files (CONFIG_PATHS) with the same
    ending, and nowhere else. Terraform's own `.terraform` folders are left out; no check
    reads them.
    """
    def leads_out(path: Path) -> bool:
        return path.is_symlink() and leads_away(config, path)

    found: set[Path] = set()
    for prefix in CONFIG_PATHS:
        above = [config / parent for parent in (PurePosixPath(prefix), *PurePosixPath(prefix).parents)]
        if out := {path for path in above if path != Path(config) and leads_out(path)}:
            found |= out
            continue
        for folder, folders, files in os.walk(config / prefix):
            folders[:] = [name for name in folders if name != ".terraform"]
            found |= {path for name in (*folders, *files) if leads_out(path := Path(folder) / name)}
    return sorted(str(path.relative_to(config)) for path in found)


# Valid for Ansible alone: every script here reads the configuration as plain YAML.
ANSIBLE_TAGS = ("!vault", "!vault-encrypted", "!unsafe")


def yaml_problem(error: Exception) -> str:
    """A YAML error without the text it quotes: only the line it is in, and the tag if it is one of Ansible's own."""
    mark = getattr(error, "problem_mark", None) or getattr(error, "context_mark", None)
    line = f" (line {mark.line + 1})" if mark else ""
    for tag in ANSIBLE_TAGS:
        if f"the tag '{tag}'" in (getattr(error, "problem", None) or ""):
            advice = "a secret belongs in the secrets store" if tag.startswith("!vault") else "write the value without it"
            return f"not supported: it uses Ansible's tag {tag}{line}, which only Ansible can read; {advice}"
    return f"not valid YAML{line}"


def own_configuration(core: Path = CORE) -> bool:
    """Whether a checkout holds an installation's configuration of its own.

    The whole checkout before the split has its metadata/config/private; a tree
    with a grumpylab-config.yaml says so with `example: false`. A core alone has
    neither. This is the one place that decides it: checks that need a real
    configuration skip only where this is false, never because a file is missing.
    """
    if (core / MARKER).is_file():
        return not example(core)
    return (core / "metadata/config/private").is_dir()


def check_config_dir(core: Path = CORE) -> Path:
    """The configuration `make check` uses: the checkout's own, or the core's test data.

    It never reads GRUMPYLAB_CONFIG_DIR, so a real configuration can't reach the
    log of a public core's CI.
    """
    return core if own_configuration(core) else core / "tests/config"


def offline_config_dir(environ: Mapping[str, str] | None = None) -> Path:
    """The configuration for goals that need no installation's configuration (help, checks, linting).

    GRUMPYLAB_CONFIG_DIR when set, checked as always; otherwise the checkout's own
    configuration, or the core's test data in a core alone, so a newcomer's
    `make help` works on a fresh clone.
    """
    environ = os.environ if environ is None else environ
    if CONFIG_VARIABLE in environ:
        return config_dir(environ)
    return check_config_dir()


def config_dir(environ: Mapping[str, str] | None = None) -> Path:
    """The configuration tree: GRUMPYLAB_CONFIG_DIR, or this checkout when unset."""
    environ = os.environ if environ is None else environ
    if CONFIG_VARIABLE not in environ:
        example(CORE)  # this checkout must hold a configuration too
        return CORE
    value = environ[CONFIG_VARIABLE]
    if not value:
        raise ConfigError("is set but empty; unset it to use this checkout")
    path = Path(value)
    if not path.is_absolute():
        raise ConfigError(f"{value} is relative; it must be an absolute path")
    if not path.is_dir():
        raise ConfigError(f"{value} is not a folder")
    example(path)
    return path


class Tree:
    """A core and its configuration: `tree / "metadata/..."` picks the side.

    A path on the configuration's side that leads anywhere but to one of its own files stops the program (leads_away)."""

    def __init__(self, core: Path, config: Path):
        self.core, self.config = Path(core), Path(config)

    def __truediv__(self, relative: str | os.PathLike) -> Path:
        if Path(relative).is_absolute():
            return Path(relative)
        if side(relative) == "core":
            return self.core / relative
        if leads_away(self.config, found := self.config / relative):
            raise ConfigError(f"{relative} is a link that doesn't lead to one of the configuration's files")
        return found

    def __repr__(self) -> str:
        return f"Tree(core={self.core}, config={self.config})"


def tree(core: Path | None = None, config: Path | None = None,
         environ: Mapping[str, str] | None = None) -> Tree:
    """This checkout and GRUMPYLAB_CONFIG_DIR, or the folders given.

    Another core (a test fixture) holds its own configuration unless one is given.
    """
    core = CORE if core is None else Path(core)
    if config is None:
        config = config_dir(environ) if core == CORE else core
    return Tree(core, config)


def path(relative: str | os.PathLike, environ: Mapping[str, str] | None = None) -> Path:
    """A repository path in the tree it belongs to."""
    return tree(environ=environ) / relative


def require_live(config: Path | Tree | None = None, environ: Mapping[str, str] | None = None) -> Path:
    """The configuration tree for a step that reaches a live system; an example is refused."""
    config = config.config if isinstance(config, Tree) else config
    config = config_dir(environ) if config is None else Path(config)
    if example(config):
        raise ConfigError(f"{config} is an example (example: true in {MARKER}); "
                          "nothing that reaches a live system runs with it")
    return config


CORE_REF = "core.ref"
COMMIT = re.compile(r"[0-9a-f]{40}")
COMMIT_VARIABLE = "CORE_COMMIT"
HOST_PATHS_VARIABLE = "GRUMPYLAB_HOST_PATHS"  # INSIDE=ON THE HOST, one or two of them with ":" between (scripts/toolbox)


class CoreError(ConfigError):
    """The core isn't the one that this configuration was tested with. Raised, never caught to go on, but for a preview."""

    def __init__(self, message: str):
        SystemExit.__init__(self, f"core.ref: {message}")
        self.message = message


def core_state(core: Path) -> tuple[str, bool]:
    """(commit, whether every file is as that commit has it) of a core.

    Another user may own the checkout (the toolbox runs as root). None of the programs
    that its own settings name is started.
    """
    def git(*words: str) -> str:
        try:
            result = subprocess.run(["git", "-c", f"safe.directory={core}", "-c", "core.fsmonitor=false",
                                     "-c", f"core.hooksPath={os.devnull}", "-C", str(core), *words],
                                    capture_output=True, text=True)
        except OSError as exc:
            raise CoreError(f"the core's commit can't be read: {exc}") from None
        if result.returncode != 0:
            raise CoreError(f"the core's commit can't be read in {core}: {result.stderr.strip()[:300]}")
        return result.stdout.strip()

    commit, above = git("rev-parse", "HEAD"), git("rev-parse", "--show-prefix")
    if above or not COMMIT.fullmatch(commit):
        raise CoreError(f"the core's commit can't be read: {core} is no checkout of its own")
    return commit, not git("status", "--porcelain", "--untracked-files=normal")


def on_host(path: Path) -> str:
    """A path as the host has it, for a command that a person types there: scripts/toolbox says what it mounts where."""
    for pair in os.environ.get(HOST_PATHS_VARIABLE, "").split(":"):
        inside, _, outside = pair.partition("=")
        if outside and path.is_relative_to(inside):
            return str(Path(outside) / path.relative_to(inside))
    return str(path)


def core_commit_problem(config: Path, core: Path, named: str | None) -> str | None:
    """Why this core may not change a live system with this configuration; None if it may.

    `named` is the commit that the command itself names, for a deliberate run at another one.
    """
    if config.resolve() == core.resolve():
        return None  # one checkout holds both, so they can't differ
    reference = config / CORE_REF
    wanted = reference.read_text().strip() if reference.is_file() else ""
    if not COMMIT.fullmatch(wanted):
        return f"{on_host(reference)} doesn't hold the full commit of the core that this configuration was tested with"
    commit, clean = core_state(core)
    git = f"git -C {shlex.quote(on_host(core))}"
    if not clean:
        return (f"the core {on_host(core)} has changed or new files, so it is at no commit at all. Commit them or put them away; "
                f"to see them: {git} status")
    if named and named != commit:
        return f"{COMMIT_VARIABLE} names {named}, but the core is at {commit}. Name the full commit that is checked out"
    if commit in (wanted, named):
        return None
    return (f"the core is at {commit}, but the configuration was tested with {wanted} ({CORE_REF}).\n"
            f"  Use the tested one:    {git} fetch origin\n"
            f"                         {git} checkout --detach {wanted}\n"
            f"  Afterwards, back:      {git} switch main\n"
            f"  Or name this one, for this one command only: {COMMIT_VARIABLE}={commit}")


def require_core_commit(config: Path | Tree | None = None, core: Path | None = None, named: str | None = None) -> None:
    """For a step that changes a live system: the core is at core.ref, or at the commit that the command names.

    Make passes the one from its command line; a script that is started without make takes
    CORE_COMMIT from its environment.
    """
    config = config.config if isinstance(config, Tree) else config
    config = config_dir() if config is None else Path(config)
    named = os.environ.get(COMMIT_VARIABLE) if named is None else named
    problem = core_commit_problem(config, CORE if core is None else Path(core), named)
    if problem:
        raise CoreError(problem)


def core_commit(kind: str, config: str, named: str) -> None:
    """The same for make. A preview changes nothing, so it is warned and goes on."""
    try:
        require_core_commit(Path(config), named=named)
    except CoreError as exc:
        if kind == "change":
            raise CoreError(f"nothing was changed: {exc.message}") from None
        print(f"WARNING: this only previews and goes on; the run itself would stop: {exc.message}", file=sys.stderr)


def core_dir_from(root: str | os.PathLike, core: str | os.PathLike | None = None) -> str:
    """The core checkout relative to the Terraform root `root`, for TF_VAR_core_dir.

    A root's module `source` takes it as "${var.core_dir}/iac/terraform/modules/...".
    Relative, Terraform uses the modules in place; an absolute path would be copied
    into .terraform/modules at init and go stale. Links are resolved in both folders
    first, so the path is the one Terraform follows. The result starts with "../",
    as the roots' validation requires: a core at or inside the root is refused.
    """
    root_path = Path(root).resolve()
    core_path = (CORE if core is None else Path(core)).resolve()
    if not root_path.is_dir():
        raise ConfigError(f"the Terraform root {root} is not a folder")
    relative = os.path.relpath(core_path, root_path)
    if not relative.startswith("../"):
        raise ConfigError(f"the core {core_path} is not outside the Terraform root {root_path}")
    return relative


def main_checkout(root: Path) -> Path | None:
    """The main checkout of the worktree at `root`, or None if `root` is not a worktree."""
    git = root / ".git"
    if git.is_dir():
        return None  # a main checkout, also when it lies inside another repository's worktree
    # By path first: inside the toolbox a worktree's .git file names a host path. Only the worktree itself, not a folder in it.
    if f"{root.parent}/".endswith(WORKTREE_MARKER):
        return root.parents[2]
    if not git.is_file():
        return None
    match = re.search(r"^gitdir: (.+)/\.git/worktrees/[^/]+\s*$", git.read_text(), re.M)
    if not match:
        return None  # a submodule, not a worktree
    named = Path(match.group(1))
    # The named path may not be usable here (the toolbox): look above the worktree.
    return next((path for path in (named, *root.parents) if (path / RUNTIME).is_dir()), named)


class KeyFolderError(ConfigError):
    """There is no key folder, because no configuration is named. Raised, never caught to use the core's."""

    def __init__(self, core: Path, named: bool):
        why = "names a checkout of the core" if named else "is not set"
        message = (f"{why}, and keys lie only in a configuration's key folder ({RUNTIME}/). Name the configuration's checkout, "
                   f"by its full path: export {CONFIG_VARIABLE}=/path/to/the/configuration")
        if left := left_in_core(core):
            message += (f"\n  These still lie in the core's old key folder, {on_host((main_checkout(core) or core) / RUNTIME)}, and nothing "
                        f"reads them any more: {', '.join(left)}. Move what is still needed into the configuration's key folder")
        super().__init__(message)


def left_in_core(core: Path) -> list[str]:
    """The names in the folder that the core once had for keys. Nothing in it is opened."""
    try:
        return sorted(os.listdir((main_checkout(core) or core) / RUNTIME))
    except OSError:
        return []


def secrets_dir(core: Path | None = None, environ: Mapping[str, str] | None = None) -> Path:
    """The key folder of the configuration that GRUMPYLAB_CONFIG_DIR names, where its keys live.

    It is the main checkout's, also when the variable names a worktree; a wrong value is
    refused (ConfigError), never replaced by another tree. Without a configuration, or when
    the variable names a checkout of the core, this one, another one or a worktree, there is
    none: KeyFolderError. `core` is only where the message looks for files that were left there.
    """
    environ = os.environ if environ is None else environ
    core = CORE if core is None else Path(core)
    if CONFIG_VARIABLE not in environ:
        raise KeyFolderError(core, named=False)
    named = Path(environ[CONFIG_VARIABLE] or "/nonexistent")
    if any(map(is_core, (named, main_checkout(named) or named))):
        raise KeyFolderError(core, named=True)
    config = config_dir(environ)
    return (main_checkout(config) or config) / RUNTIME


def is_core(folder: Path) -> bool:
    """Whether a folder is a checkout of the core, by the file that this is."""
    return (folder / "scripts/checkout_paths.py").is_file()


def env_file(root: Path, environ: Mapping[str, str] | None = None) -> Path | None:
    """The operator's env file of a configuration beside the core, or None.

    With GRUMPYLAB_CONFIG_DIR naming another tree than this core, the file in
    that configuration's main checkout, as secrets_dir finds its keys. Otherwise
    None: Make keeps its own rule (this checkout's, or its main checkout's).
    """
    environ = os.environ if environ is None else environ
    if CONFIG_VARIABLE not in environ or Path(environ[CONFIG_VARIABLE]).resolve() == CORE.resolve():
        return None
    config = config_dir(environ)
    if config.resolve() == CORE.resolve():
        return None
    return (main_checkout(config) or config) / ".env"


def operator_env_file(root: Path, environ: Mapping[str, str] | None = None) -> Path:
    """The operator's env file, as the Makefile finds it (OPERATOR_ENV_FILE): for a tool started without make."""
    environ = os.environ if environ is None else environ
    if environ.get("GRUMPYLAB_ENV_FILE"):
        return Path(environ["GRUMPYLAB_ENV_FILE"])
    own, main = root / ".env", main_checkout(root)
    return env_file(root, environ) or (own if own.exists() or main is None else main / ".env")


def agent_keys_dir(root: Path, environ: Mapping[str, str] | None = None) -> Path:
    """The folder of the agent SSH keys: the configuration's key folder, or an agent host's fetched set.

    Raises agent_secrets.SetError (a ValueError) for a set that can't be used, and KeyFolderError
    where there is neither a set nor a configuration.
    """
    from agent_secrets import SSH_KEYS, FetchedSet

    fetched = FetchedSet.here(environ)
    try:
        own = secrets_dir(root, environ)
    except KeyFolderError:
        if fetched.exists():
            return fetched.ssh_keys()
        raise
    if any((own / name).is_file() for name in SSH_KEYS):
        return own
    return fetched.ssh_keys() if fetched.exists() else own


def redirect(value: str, root: Path, environ: Mapping[str, str] | None = None) -> str:
    """A configured key path from .env, made to mean what the configuration means by it.

    `.env` may hold `secrets/runtime` as a relative path, which means the key
    folder of the configuration's main checkout (secrets_dir), and is refused
    without a configuration (KeyFolderError). With GRUMPYLAB_CONFIG_DIR naming
    another tree than this core, every other relative path is taken from that
    configuration's main checkout too, where its .env is, and returned absolute.
    Otherwise it is returned unchanged, as an absolute one always is.
    """
    environ = os.environ if environ is None else environ
    if Path(value).is_absolute():
        return value
    beside = env_file(root, environ)
    try:
        inside = (root / value).relative_to(root / RUNTIME)
    except ValueError:
        return str(beside.parent / value) if beside is not None else value
    return str(secrets_dir(root, environ) / inside)


def key_path(value: str, root: Path, environ: Mapping[str, str] | None = None) -> str:
    """A key path the operator gives on the command line (KEY_FILE), made absolute.

    A relative one means what it means in .env (redirect): the configuration's
    main checkout when GRUMPYLAB_CONFIG_DIR names another tree, otherwise `root`.
    """
    return os.path.abspath(Path(root) / redirect(value, Path(root), environ))


USAGE = ("usage: checkout_paths.py main-checkout|secrets-dir|agent-keys-dir|env-file|core-dir-from ROOT | config-dir"
         " | core-commit change|preview CONFIG [COMMIT] | live-config-dir | offline-config-dir | check-config-dir | own-configuration | path RELATIVE"
         " | key-path VALUE ROOT")


def main(argv: list[str]) -> int:
    command, args = (argv[0], argv[1:]) if argv else ("", [])
    if command in ("main-checkout", "secrets-dir") and len(args) == 1:
        root = Path(args[0])
        print((main_checkout(root) or "") if command == "main-checkout" else secrets_dir(root))
    elif command == "env-file" and len(args) == 1:
        found = env_file(Path(args[0]))
        print(found or "")
    elif command == "agent-keys-dir" and len(args) == 1:
        try:
            print(agent_keys_dir(Path(args[0])))
        except ValueError as exc:
            print(f"agent keys: {exc}", file=sys.stderr)
            return 1
    elif command == "check-config-dir" and not args:
        print(check_config_dir())
    elif command == "offline-config-dir" and not args:
        print(offline_config_dir())
    elif command == "own-configuration" and not args:
        print("yes" if own_configuration() else "no")
    elif command in ("config-dir", "live-config-dir") and not args:
        print(require_live() if command == "live-config-dir" else config_dir())
    elif command == "core-dir-from" and len(args) == 1:
        print(core_dir_from(args[0]))
    elif command == "core-commit" and len(args) in (2, 3) and args[0] in ("change", "preview") and args[1]:
        core_commit(args[0], args[1], args[2] if len(args) == 3 else "")
        print("ok")  # make reads this: no answer at all is no yes
    elif command == "key-path" and len(args) == 2 and args[0]:
        print(key_path(args[0], Path(args[1])))
    elif command == "path" and len(args) == 1:
        print(path(args[0]))
    else:
        print(USAGE, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
