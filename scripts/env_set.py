"""Make operator changes to the root .env (scripts/env-set, make env-set).

  env-set [--env-file PATH] [--dry-run] from-token (--identity NAME NODE... | --file PATH...)
                                        [--token-dir DIR] [--push] [--delete-files]
  env-set [--env-file PATH] [--dry-run] rename (OLD=NEW... | --map FILE) [--keep-old]
  env-set [--env-file PATH] [--dry-run] remove KEY...
  env-set [--env-file PATH] [--dry-run] fill KEY... | --all
  env-set [--env-file PATH] push KEY... [--force]
  env-set [--env-file PATH] [--dry-run] agent-keys new | switch | back
  env-set [--env-file PATH] [--dry-run] ansible-key [new | switch | back]
  env-set [--env-file PATH] [--dry-run] read-token

from-token  Copy each new Proxmox token secret, written by the proxmox_access
            role to the configuration's secrets/runtime/proxmox-tokens/<node>-<identity>.json,
            into the key the file names (its secret_env). With --push, push
            those keys to Secrets Manager, and fail when none of the files is
            there; with --delete-files as well, delete the token files once
            the push has succeeded.
rename      Rename keys in place, keeping each line's form. A key already
            renamed is left alone; an old and new key with the same value
            collapse to the new one; different values stop the run. With
            --keep-old the new key is added and the old one kept.
remove      Remove keys the repository no longer uses. A key that .env.example
            or the Secrets Manager catalog still lists is refused, and nothing
            is removed. Only .env changes, not Secrets Manager.
fill        Fill keys that are missing or empty in .env from Secrets Manager,
            through scripts/secrets-manager-env.py --write-env. Populated keys
            are never overwritten. Both Bitwarden projects are searched.
push        Push named keys from .env to Secrets Manager, through
            scripts/push-secrets-manager.py, each to the project its catalog
            entry names. A key the other project holds is refused. Every push
            asks for the write token at a hidden prompt; the stored
            BWS_ACCESS_TOKEN is never used for writing.
agent-keys  Renew the agents' SSH keys.
            `new` creates agent-ro.key.new and agent-rw.key.new beside the
            current keys and prints their public lines; nothing uses them yet.
            `switch` puts them in use, keeping the current ones as *.key.old,
            sets the four AGENT_RO/RW_SSH_*_KEY* names in .env, and pushes the
            private ones to Secrets Manager. It refuses a key that the
            repository does not list, because no host would accept it. `back`
            undoes the switch. All three are safe to re-run.
ansible-key Make the key pair for Ansible's login (ed25519) when none exists yet,
            in the key folder, and push it to Secrets Manager. It first looks
            for either half in the key folder, the environment, .env and every
            Secrets Manager project that the token can read. A key it finds is
            never replaced: one in the key folder is kept, and pushed when none
            is stored; one elsewhere is only named. When two keys differ, when
            only a public half is left, or when Secrets Manager doesn't answer,
            it makes and pushes nothing. When it finds none, it says where it
            looked and asks for the word new. A new key waits as *.key.new,
            which nothing uses, until it is stored; when the write token then
            sees another key, the one that this run made is removed. A *.key.new
            that was there before is never removed. .env is not changed. A
            re-run after a failed push is safe.
            With a word it replaces the key. `new` makes *.key.new beside the one
            in use and prints its public line; nothing uses it yet. `switch` pushes
            it over the stored one and only then puts it in use, keeping the one
            before it as *.key.old, and corrects the names in .env that hold the
            key. No host accepts it until make ansible-key-converge has run there.
            `back` undoes the switch. It refuses when a third key is found
            anywhere. All three are safe to re-run.
read-token  Store a new operations-read token as BWS_ACCESS_TOKEN. It is typed
            in at a hidden prompt and first used to fetch every catalog key
            (names only are printed); only if that works is .env backed up and
            the token stored. Then revoke the old token in Bitwarden. The toolbox
            keeps no copy: each command reads the file. A shell in which the old
            token was exported still uses that one.

Rules (docs/specifications/access-specification.md#secrets-manager-integration): .env is
backed up (mode 0600) before every write and written atomically at 0600;
only names and a status are printed, never values; a BWS token is prompted for
with hidden input, and the write token every time; every subcommand is safe to re-run. --dry-run reports what
would change and writes nothing.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Callable

from checkout_paths import on_host, operator_env_file, require_core_commit, require_live, secrets_dir, tree
import login_key
from operator_env import NAME, present, read_env, recipe_environment
from secrets_manager_catalog import UNNAMED, project_ids
import typed_confirmation

ROOT = Path(__file__).resolve().parents[1]
CATALOG = tree() / "metadata/config/shared/secrets-manager-catalog.yaml"
EXAMPLE = ROOT / ".env.example"
# Keys secrets-manager-env.py and push-secrets-manager.py read for themselves.
BWS_KEYS = ("BWS_ACCESS_TOKEN", "BWS_PROJECT_ID", "BWS_PROJECT_ID_AGENTS")
# The field the proxmox_access role writes the token secret to.
TOKEN_FIELD = "secret"

# The key pair for Ansible's login; the file names are operator_env.recipe_environment's defaults.
ANSIBLE_PRIVATE, ANSIBLE_PUBLIC = login_key.PRIVATE, login_key.PUBLIC
OTHER_KEY = 3  # the push helper's exit status with --login-key: another key is stored
ANSIBLE_KEY = "ansible-automation.key"

AGENTS = ("agent-ro", "agent-rw")
AGENT_ACCESS = tree() / "metadata/config/private/agent-access.yaml"


class EnvSetError(RuntimeError):
    """A problem to report by name; never carries a value."""


# ---------------------------------------------------------------- .env lines

def _line_key(line: str) -> str | None:
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return None
    if stripped.startswith("export "):
        stripped = stripped[7:].lstrip()
    name, separator, _ = stripped.partition("=")
    name = name.strip()
    return name if separator and NAME.fullmatch(name) else None


class EnvFile:
    """The .env as lines, so edits keep comments, order, and quoting."""

    def __init__(self, path: Path, backup_dir: Path):
        self.path, self.backup_dir = path, backup_dir
        if not path.exists():
            raise EnvSetError(f"{path} does not exist")
        self.values = read_env(path)  # validates: no duplicates, quoting
        self.lines = path.read_text().splitlines(keepends=True)
        self.changed = False

    def index(self, key: str) -> int | None:
        return next((i for i, line in enumerate(self.lines) if _line_key(line) == key), None)

    def raw(self, key: str) -> str | None:
        """The text after '=' (quoting included), to compare without parsing."""
        i = self.index(key)
        return None if i is None else self.lines[i].split("=", 1)[1].strip()

    def set(self, key: str, value: str) -> str:
        if "\n" in value or "\r" in value:
            raise EnvSetError(f"{key}: multiline values are not supported")
        current = self.values.get(key)
        if current == value:
            return "unchanged"
        line = f"{key}={shlex.quote(value)}\n"
        i = self.index(key)
        if i is None:
            if self.lines and not self.lines[-1].endswith("\n"):
                self.lines[-1] += "\n"
            self.lines.append(line)
            status = "added"
        else:
            prefix = "export " if self.lines[i].lstrip().startswith("export ") else ""
            self.lines[i] = prefix + line
            status = "set" if not present(current or "") else "replaced (the value differed)"
        self.values[key] = value
        self.changed = True
        return status

    def rename(self, old: str, new: str, keep_old: bool) -> str:
        i_old, i_new = self.index(old), self.index(new)
        if i_old is None:
            return "already renamed" if i_new is not None else "absent, nothing to rename"
        if i_new is not None:
            if self.raw(old) != self.raw(new):
                raise EnvSetError(f"{old} and {new} are both set with different values; resolve by hand first")
            if keep_old:
                return "already copied"
            del self.lines[i_old]
            self.values.pop(old, None)
            self.changed = True
            return f"removed {old} (same value as {new})"
        renamed = re.sub(rf"^(\s*(?:export\s+)?){re.escape(old)}(\s*=)",
                         lambda m: f"{m.group(1)}{new}{m.group(2)}", self.lines[i_old], count=1)
        if keep_old:
            self.lines.insert(i_old + 1, renamed if renamed.endswith("\n") else renamed + "\n")
        else:
            self.lines[i_old] = renamed
            self.values.pop(old, None)
        self.values[new] = read_env_line(renamed)
        self.changed = True
        return f"copied from {old}" if keep_old else f"renamed from {old}"

    def remove(self, key: str) -> str:
        i = self.index(key)
        if i is None:
            return "absent, nothing to remove"
        del self.lines[i]
        self.values.pop(key, None)
        self.changed = True
        return "removed"

    def save(self) -> Path | None:
        if not self.changed:
            return None
        backup = backup_env(self.path, self.backup_dir)
        atomic_write(self.path, "".join(self.lines))
        self.changed = False
        return backup


def read_env_line(line: str) -> str:
    raw = line.split("=", 1)[1]
    parts = shlex.split(raw, comments=True, posix=True)
    return parts[0] if parts else ""


def backup_env(path: Path, folder: Path) -> Path:
    """A full copy of the env file, mode 0600, in the key folder's env-backups/.

    Not beside .env: the copy holds every secret, and the key folder is what the
    guard and the agents' settings protect (security review, config-private#327, S7).
    """
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    stamp = time.strftime("%Y%m%dT%H%M%S")
    target, n = folder / f"{path.name}.bak-{stamp}", 1
    while target.exists():
        target, n = folder / f"{path.name}.bak-{stamp}-{n}", n + 1
    atomic_write(target, path.read_text())
    return target


def atomic_write(path: Path, text: str) -> None:
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent, text=True)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(text)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


# ---------------------------------------------------------------- Secrets Manager helpers

def catalog_keys(catalog: Path) -> list[str]:
    from secrets_manager_catalog import catalog_keys as load

    return load(catalog)


def bws_environment(env: EnvFile, keys: list[str], prompt: Callable[[str], str], purpose: str,
                    environ: dict | None = None) -> dict[str, str]:
    """The child environment for a Secrets Manager helper.

    The selected keys are removed, so the helper reads them from .env as it is
    now, not from a stale copy that make loaded before this run. The token is
    prompted for (hidden) unless it is already in the environment; Enter keeps
    the one in .env.
    """
    child = {k: v for k, v in (environ if environ is not None else os.environ).items() if k not in keys}
    if not present(child.get("BWS_ACCESS_TOKEN", "")):
        token = prompt(f"BWS_ACCESS_TOKEN ({purpose}; hidden, Enter to use .env): ")
        if present(token):
            child["BWS_ACCESS_TOKEN"] = token
        elif not present(env.values.get("BWS_ACCESS_TOKEN", "")):
            raise EnvSetError("BWS_ACCESS_TOKEN is not set in the environment or .env")
        else:
            child.pop("BWS_ACCESS_TOKEN", None)
    return child


def hidden_prompt(message: str) -> str:
    if not sys.stdin.isatty():
        raise EnvSetError("this asks for a token at a hidden prompt; run it in a terminal")
    return getpass.getpass(message)


def run_helper(script: str, args: list[str], child_env: dict[str, str]) -> int:
    command = [sys.executable, str(ROOT / "scripts" / script), *args]
    return subprocess.run(command, env=child_env, check=False).returncode


# ---------------------------------------------------------------- subcommands

class Context:
    def __init__(self, args: argparse.Namespace, out: Callable[[str], None],
                 prompt: Callable[[str], str], runner: Callable, environ: dict | None,
                 ask: Callable[[str], str | None] = typed_confirmation.ask):
        self.ask = ask
        self.args, self.out, self.prompt, self.runner, self.environ = args, out, prompt, runner, environ
        self.env = EnvFile(args.env_file, args.backup_dir)

    def save(self) -> None:
        if self.args.dry_run:
            if self.env.changed:
                self.out("DRY RUN: .env not written")
            return
        backup = self.env.save()
        if backup:
            self.out(f".env backup: {backup.name} in the key folder (mode 600; delete it once the change is verified)")
        else:
            self.out(".env unchanged")

    def push(self, keys: list[str], force: bool = False, values: dict[str, str] | None = None,
             options: list[str] | None = None) -> int:
        """values: for keys that are not in .env; the helper gets them in its environment."""
        if self.args.dry_run:
            self.out("DRY RUN: would push " + ", ".join(keys))
            return 0
        # The helper asks for the write token itself; the stored read token is not passed on.
        child = {k: v for k, v in (self.environ if self.environ is not None else os.environ).items()
                 if k not in keys and k != "BWS_ACCESS_TOKEN"}
        child.update(values or {})
        args = ["--env-file", str(self.args.env_file), "--catalog", str(self.args.catalog)]
        args += [arg for key in keys for arg in ("--only", key)] + (["--force"] if force else []) + (options or [])
        return self.runner("push-secrets-manager.py", args, child)


def token_files(args: argparse.Namespace) -> list[Path]:
    if args.file:
        return list(args.file)
    if not args.identity or not args.nodes:
        raise EnvSetError("from-token needs --identity NAME NODE... or --file PATH...")
    return [args.token_dir / f"{node}-{args.identity}.json" for node in args.nodes]


def cmd_from_token(ctx: Context) -> int:
    args, keys = ctx.args, catalog_keys(ctx.args.catalog)
    consumed: list[tuple[Path, str]] = []
    problems = False
    for path in token_files(args):
        if not path.exists():
            ctx.out(f"{path.name}: no token file (already stored, or not created yet)")
            continue
        try:
            data = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            raise EnvSetError(f"{path.name}: not a readable JSON token file") from None
        key, value = data.get("secret_env", ""), data.get(TOKEN_FIELD, "")
        if not NAME.fullmatch(key or "") or key not in keys:
            ctx.out(f"{path.name}: secret_env {key or '(none)'} is not a Secrets Manager catalog key; SKIPPED")
            problems = True
            continue
        if not present(value if isinstance(value, str) else ""):
            ctx.out(f"{path.name}: no '{TOKEN_FIELD}' field; its fields are {', '.join(sorted(data))}; SKIPPED")
            problems = True
            continue
        ctx.out(f"{key}: {ctx.env.set(key, value)} (from {path.name})")
        consumed.append((path, key))
    ctx.save()
    if problems:
        return 1
    if not args.push:
        return 0
    if not consumed:
        ctx.out(f"Nothing was pushed: none of the token files is there{'' if args.file else f', in {on_host(args.token_dir)}'}")
        return 1
    if ctx.push([key for _, key in consumed]) != 0:
        ctx.out("Push failed: the token files are kept")
        return 1
    if args.delete_files and not args.dry_run:
        for path, _ in consumed:
            path.unlink()
            ctx.out(f"{path.name}: deleted")
    return 0


def parse_map(args: argparse.Namespace) -> list[tuple[str, str]]:
    pairs: list[str] = list(args.pairs)
    if args.map:
        text = args.map.read_text()
        if args.map.suffix in {".yaml", ".yml", ".json"}:
            import yaml

            data = yaml.safe_load(text) or {}
            if not isinstance(data, dict):
                raise EnvSetError(f"{args.map}: expected a mapping of OLD: NEW")
            pairs += [f"{old}={new}" for old, new in data.items()]
        else:
            pairs += [line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#")]
    result = []
    for pair in pairs:
        old, sep, new = pair.partition("=")
        old, new = old.strip(), new.strip()
        if not sep or not NAME.fullmatch(old) or not NAME.fullmatch(new) or old == new:
            raise EnvSetError(f"rename: {pair.split('=')[0]!r}: expected OLD=NEW with two different key names")
        result.append((old, new))
    if not result:
        raise EnvSetError("rename needs OLD=NEW pairs or --map FILE")
    news = [new for _, new in result]
    if len(set(news)) != len(news) or set(news) & {old for old, _ in result}:
        raise EnvSetError("rename: the map renames two keys to one name, or chains renames")
    return result


def cmd_rename(ctx: Context) -> int:
    for old, new in parse_map(ctx.args):
        ctx.out(f"{new}: {ctx.env.rename(old, new, ctx.args.keep_old)}")
    ctx.save()
    return 0


def cmd_remove(ctx: Context) -> int:
    # A mistyped argument could hold a value, so it is not echoed.
    if not all(NAME.fullmatch(key) for key in ctx.args.keys):
        raise EnvSetError("remove: expected key names only")
    in_use = set(catalog_keys(ctx.args.catalog)) | set(read_env(EXAMPLE)) | set(BWS_KEYS)
    refused = [key for key in ctx.args.keys if key in in_use]
    if refused:
        raise EnvSetError("still used by the repository, not removed: " + ", ".join(refused))
    for key in ctx.args.keys:
        ctx.out(f"{key}: {ctx.env.remove(key)}")
    ctx.save()
    return 0


def cmd_fill(ctx: Context) -> int:
    keys = catalog_keys(ctx.args.catalog)
    wanted = keys if ctx.args.all else list(ctx.args.keys)
    unknown = [key for key in wanted if key not in keys]
    if unknown:
        raise EnvSetError("not Secrets Manager catalog keys: " + ", ".join(unknown))
    if not wanted:
        raise EnvSetError("fill needs KEY... or --all")
    missing = [key for key in wanted if not present(ctx.env.values.get(key, ""))]
    for key in wanted:
        ctx.out(f"{key}: {'missing, to fill' if key in missing else 'present, left alone'}")
    if not missing:
        return 0
    if ctx.args.dry_run:
        ctx.out("DRY RUN: .env not written")
        return 0
    child = bws_environment(ctx.env, missing, ctx.prompt, "read-only is enough", ctx.environ)
    backup = backup_env(ctx.args.env_file, ctx.args.backup_dir)
    ctx.out(f".env backup: {backup.name} in the key folder (mode 600; delete it once the change is verified)")
    args = ["--env-file", str(ctx.args.env_file), "--catalog", str(ctx.args.catalog),
            "--write-env", str(ctx.args.env_file)] + [arg for key in missing for arg in ("--only", key)]
    code = ctx.runner("secrets-manager-env.py", args, child)
    after = read_env(ctx.args.env_file)
    for key in missing:
        ctx.out(f"{key}: {'filled' if present(after.get(key, '')) else 'STILL MISSING'}")
    return code


def cmd_push(ctx: Context) -> int:
    keys = catalog_keys(ctx.args.catalog)
    unknown = [key for key in ctx.args.keys if key not in keys]
    if unknown:
        raise EnvSetError("not Secrets Manager catalog keys: " + ", ".join(unknown))
    return ctx.push(list(ctx.args.keys), force=ctx.args.force)


def key_pair(path: Path) -> tuple[Path, Path]:
    return path, path.with_name(path.name + ".pub")


def key_body(path: Path) -> str:
    """The public key of a key pair, without its comment."""
    fields = key_pair(path)[1].read_text().split()
    if len(fields) < 2:
        raise EnvSetError(f"{path.name}.pub: not a public key")
    return " ".join(fields[:2])


def listed_keys(config: Path) -> dict[str, set[str]]:
    import yaml

    keys = yaml.safe_load(config.read_text())["agent_access_public_keys"]
    return {user: {" ".join(entry["key"].split()[:2]) for entry in entries} for user, entries in keys.items()}


def cmd_agent_keys(ctx: Context) -> int:
    args = ctx.args
    current = {user: args.key_dir / f"{user}.key" for user in AGENTS}
    if args.action == "new":
        for user, path in current.items():
            new = path.with_name(path.name + ".new")
            if new.exists():
                ctx.out(f"{new.name}: exists, kept")
            elif args.dry_run:
                ctx.out(f"{new.name}: would be created")
                continue
            else:
                subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", f"{user}@grumpylab", "-f", str(new)],
                               check=True, stdin=subprocess.DEVNULL)
                ctx.out(f"{new.name}: created")
            ctx.out(f"  public: {key_pair(new)[1].read_text().strip()}")
        ctx.out("Next: add the public lines to agent_access_public_keys (the runbook's step 2).")
        return 0

    # `switch` takes *.new and leaves *.old; `back` does the reverse.
    take, leave = (".new", ".old") if args.action == "switch" else (".old", ".new")
    source = {user: path.with_name(path.name + take) for user, path in current.items()}
    chosen = {user: source[user] if source[user].exists() else current[user] for user in AGENTS}
    listed = listed_keys(args.agent_access)
    for user, path in chosen.items():
        if key_body(path) not in listed.get(user, set()):
            raise EnvSetError(f"{path.name}: not in agent_access_public_keys, so no host accepts it; nothing changed")
        if path == source[user] and path.with_name(current[user].name + leave).exists():
            raise EnvSetError(f"{current[user].name}{leave} is in the way; remove it and its .pub first; nothing changed")
    if not args.dry_run:
        require_core_commit()  # the push asks too, but then the keys would be in use here and stored nowhere
    for user, path in chosen.items():
        if path == current[user]:
            ctx.out(f"{path.name}: no {take} key, left as it is")
            continue
        ctx.out(f"{current[user].name}: kept as {current[user].name}{leave}, replaced by {path.name}")
        if not args.dry_run:
            moves = zip(key_pair(current[user]), key_pair(current[user].with_name(current[user].name + leave)))
            for old, kept in [*moves, *zip(key_pair(path), key_pair(current[user]))]:
                old.rename(kept)
    secret_names = []
    for user, path in chosen.items():
        path = path if args.dry_run else current[user]
        prefix = user.upper().replace("-", "_") + "_SSH"
        public, private = f"{prefix}_PUBLIC_KEY", f"{prefix}_PRIVATE_KEY_B64"
        ctx.out(f"{public}: {ctx.env.set(public, key_pair(path)[1].read_text().strip())}")
        ctx.out(f"{private}: {ctx.env.set(private, base64.b64encode(path.read_bytes()).decode())}")
        secret_names.append(private)
    # Saved before the push: a re-run finds the keys in place and pushes them.
    ctx.save()
    try:
        code = ctx.push(secret_names, force=True)
    except EnvSetError as exc:
        ctx.out(f"Not pushed: {exc}")
        code = 1
    if code != 0:
        ctx.out("The keys are in use here, but the push did not succeed. Run the same command again to push them.")
    return 1 if code else 0


def stored_copies(keys: list[str], settings: dict[str, str]) -> dict[str, list[tuple[str, str]]]:
    """Every copy of each key in Secrets Manager: (where, value). Raises when that can't be told."""
    from secrets_runtime import _helper

    return _helper().everywhere(keys, settings.get("BWS_ACCESS_TOKEN", "").strip(), project_ids(settings, environ={}))


def make_key(path: Path) -> None:
    """A new ed25519 private key at `path`, complete from the start and never over another file."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".ansible-key.", dir=path.parent))
    try:
        login_key.ssh_keygen("-q", "-t", "ed25519", "-N", "", "-C", "ansible@grumpylab", "-f", str(work / "key"))
        os.link(work / "key", path)  # unlike a rename, never replaces a file
    except FileExistsError:
        raise EnvSetError(f"{path.name}: another run has just made it; run this again") from None
    finally:
        shutil.rmtree(work)


class LoginKey:
    """Every trace of the key for Ansible's login, wherever make or Ansible could find one."""

    def __init__(self, ctx: Context):
        args, environ = ctx.args, dict(ctx.environ if ctx.environ is not None else os.environ)
        # The files as make's recipes find them, also when scripts/env-set is started directly.
        if args.key_dir:
            environ["GRUMPYLAB_KEY_DIR"] = str(args.key_dir)
        recipe = recipe_environment(environ, ctx.env.values, ROOT, add_secrets=lambda *_: None)
        self.folder = ROOT / recipe["GRUMPYLAB_KEY_DIR"]
        self.key, self.public = (ROOT / recipe[name] for name in ("ANSIBLE_PRIVATE_KEY_FILE", "ANSIBLE_PUBLIC_KEY_FILE"))
        # A new key waits here until it is stored. Nothing uses this name, so an unstored key is never in use.
        self.new = self.key.with_name(self.key.name + ".new")
        for path in (self.key, self.public, self.new):
            if path.is_symlink() and not path.exists():
                raise EnvSetError(f"{path} is a link to a file that isn't there. Restore the file or remove the link; "
                                  "nothing was made or pushed")

        settings = {**ctx.env.values, **{name: environ[name] for name in BWS_KEYS if present(environ.get(name, ""))}}
        try:
            self.projects = list(project_ids(settings, environ={}))
            self.stored = stored_copies([ANSIBLE_PRIVATE, ANSIBLE_PUBLIC], settings)
        except (ValueError, RuntimeError, ImportError, OSError) as exc:
            raise EnvSetError(f"can't tell whether a key is stored already ({exc}); nothing was made or pushed") from None
        empty = [f"{name} ({where})" for name, copies in self.stored.items() for where, value in copies if not present(value)]
        if empty:
            raise EnvSetError(f"stored without a value: {', '.join(empty)}. Delete the entry in Bitwarden, or give it its "
                              "value back; nothing was made or pushed")

        self.found: list[tuple[str, str, str]] = []  # (which half, where, the public key behind it)
        for name in (ANSIBLE_PRIVATE, ANSIBLE_PUBLIC, TF_PUBLIC):
            # The caller's environment wins over .env, as in a recipe, but both are looked at.
            for where, values in (("the environment", environ), (".env", ctx.env.values)):
                self._add(name, f"{name} in {where}", values.get(name, ""))
            for where, value in self.stored.get(name, []):
                self._add(name, f"{name} in Secrets Manager ({where})", value)
        if self.public.exists():
            try:
                text = self.public.read_text()
            except (OSError, ValueError):
                text = "?"
            self._add(ANSIBLE_PUBLIC, self.public.name, text)

    def _add(self, name: str, where: str, value: str) -> None:
        if not present(value):
            return
        try:
            self.found.append((name, where, login_key.body(name, value)))
        except ValueError as exc:
            raise EnvSetError(f"{where}: {exc}; nothing was made or pushed") from None

    def places(self, private: bool) -> list[str]:
        return [where for name, where, _ in self.found if (name == ANSIBLE_PRIVATE) == private]


TF_PUBLIC = "TF_VAR_ssh_public_key"
TWO_KEYS = "Find out which one the hosts accept before you change either; nothing was made or pushed"


def new_login_key(ctx: Context, seen: LoginKey) -> bool:
    """Make a new key at seen.new, if there is no trace of another and a person says so. False: nothing to go on with."""
    privates, publics = seen.places(private=True), seen.places(private=False)
    if len({body for _, _, body in seen.found}) > 1:
        raise EnvSetError(f"there are different keys: {', '.join(privates + publics)}. {TWO_KEYS}")
    if privates:
        if all(UNNAMED in where for where in privates):
            raise EnvSetError(f"there is a key already, but make can't fetch it: {', '.join(privates)}. Name that project "
                              "in .env, or move the key to a project that is named; nothing was made")
        ctx.out(f"There is a key already: {', '.join(privates)}. Nothing made.")
        ctx.out("make ansible-keys-prepare writes its files. Then run this again: it stores what isn't stored yet.")
        return False
    # A public half alone means that there was a key, and hosts may still accept it.
    if publics:
        raise EnvSetError(f"only a public half is left ({', '.join(publics)}): hosts may still accept that key. "
                          "Find its private half, or remove these first; nothing was made")
    if seen.key != seen.folder / ANSIBLE_KEY:
        raise EnvSetError(f"ANSIBLE_PRIVATE_KEY_FILE names {seen.key}, which isn't there. It may be a file that the toolbox "
                          "doesn't see. Clear the setting if there is no such key; nothing was made")
    if not seen.folder.is_dir() and seen.folder.resolve() != secrets_dir(ROOT).resolve():
        raise EnvSetError(f"the key folder {seen.folder} isn't there, and it isn't the default. Correct GRUMPYLAB_KEY_DIR, "
                          "or make the folder yourself; nothing was made")

    ctx.out("No key was found. Looked in:")
    ctx.out(f"  - the key folder, {seen.folder}")
    ctx.out("  - the environment and .env")
    ctx.out(f"  - Secrets Manager, every project that the read token can see; named in .env: {', '.join(seen.projects)}")
    ctx.out("A key in a project that this token can't read would NOT show here.")
    ctx.out("A new key opens no host that exists: only VMs that are built after this accept it.")
    if ctx.args.dry_run:
        ctx.out("DRY RUN: it would ask for the word new here, then make the key and push it.")
        return False
    answer = ctx.ask("Type new to make a new key, anything else stops: ")
    if answer is None:
        raise EnvSetError("this asks a question; run it in a terminal; nothing was made")
    if answer.strip() != "new":
        raise EnvSetError("stopped; nothing was made")
    make_key(seen.new)
    return True


def replace_login_key(ctx: Context, seen: LoginKey, catalog: set[str]) -> int:
    """`new`, `switch`, and `back`. The key is stored before it is in use, and the one before it is never lost."""
    def beside(ending: str) -> Path:
        return seen.key.with_name(seen.key.name + ending)

    if not seen.key.exists():
        raise EnvSetError(f"{seen.key.name} isn't in the key folder, so there is nothing to replace: "
                          "make ansible-keys-prepare writes it; nothing changed")
    bodies = {}
    for path in (seen.key, beside(".new"), beside(".old")):
        if path.exists():
            try:
                bodies[path] = login_key.private_body(base64.b64encode(path.read_bytes()).decode())
            except ValueError as exc:
                raise EnvSetError(f"{path.name}: {exc}; nothing changed") from None
    others = [where for _, where, body in seen.found if body not in bodies.values()]
    if others:
        raise EnvSetError(f"another key than those in the key folder is in {', '.join(others)}. {TWO_KEYS}")

    if ctx.args.action == "new":
        if seen.new.exists():
            ctx.out(f"{seen.new.name}: exists, kept")
        elif ctx.args.dry_run:
            ctx.out(f"{seen.new.name}: would be created")
            return 0
        else:
            make_key(seen.new)
            bodies[seen.new] = login_key.private_body(base64.b64encode(seen.new.read_bytes()).decode())
            ctx.out(f"{seen.new.name}: created")
        ctx.out(f"  public: {bodies[seen.new]}")
        ctx.out("Nothing uses it yet. Next: ansible-key switch.")
        return 0

    # `switch` takes *.new and leaves *.old; `back` does the reverse.
    take, leave = map(beside, (".new", ".old") if ctx.args.action == "switch" else (".old", ".new"))
    if take not in bodies and leave not in bodies:
        raise EnvSetError(f"there is no {take.name}; nothing changed")
    chosen = take if take in bodies else seen.key
    # The same key under both names is a run that stopped between the two steps below.
    if chosen == take and bodies.get(leave, bodies[seen.key]) != bodies[seen.key]:
        raise EnvSetError(f"{leave.name} is in the way. Remove it once every host refuses that key; nothing changed")
    if not ctx.args.dry_run:
        require_core_commit()
    ctx.out(f"{seen.key.name}: kept as {leave.name}, replaced by {take.name}" if chosen == take
            else f"{take.name}: not there, so {seen.key.name} is left as it is")
    ctx.out(f"  public: {bodies[chosen]}")
    values = {ANSIBLE_PRIVATE: base64.b64encode(chosen.read_bytes()).decode(), ANSIBLE_PUBLIC: f"{bodies[chosen]} ansible@grumpylab"}
    try:
        code = ctx.push([name for name in values if name in catalog], force=True, values=values)
    except EnvSetError as exc:
        ctx.out(f"Not pushed: {exc}")
        code = 1
    if code != 0:
        ctx.out(f"Not everything is stored, and {seen.key.name} is unchanged. Run the same command again.")
        return 1
    if not ctx.args.dry_run:
        if chosen == take:
            if not leave.exists():
                os.link(seen.key, leave)
            os.replace(take, seen.key)  # the name is never without a key
        seen.public.write_text(values[ANSIBLE_PUBLIC] + "\n")
        seen.public.chmod(0o644)
    for name in (ANSIBLE_PRIVATE, ANSIBLE_PUBLIC, TF_PUBLIC):
        if present(ctx.env.values.get(name, "")):
            ctx.out(f"{name}: {ctx.env.set(name, values.get(name, values[ANSIBLE_PUBLIC]))}")
    ctx.save()
    ctx.out(f"Next: make ansible-key-converge for every host. Keep {leave.name} until each of them refuses it.")
    return 0


def cmd_ansible_key(ctx: Context) -> int:
    """First every trace of a key; then the decision; then the work. A new key gets its name once it is stored."""
    require_live()  # an example configuration has no hosts that this key could open
    catalog = catalog_keys(ctx.args.catalog)
    if ANSIBLE_PRIVATE not in catalog:
        raise EnvSetError(f"not a Secrets Manager catalog key: {ANSIBLE_PRIVATE}; nothing was made")
    seen, made_now = LoginKey(ctx), False
    if ctx.args.action:
        return replace_login_key(ctx, seen, catalog)
    if seen.key.exists():
        local = seen.key
        ctx.out(f"{local.name}: exists, kept")
    else:
        local = seen.new
        if local.exists():
            ctx.out(f"{local.name}: there already, from an earlier run or put there by hand, and not in use; going on with it")
        elif not new_login_key(ctx, seen):
            return 0
        else:
            made_now = True
    is_new = local == seen.new

    encoded = base64.b64encode(local.read_bytes()).decode()
    try:
        line = login_key.private_body(encoded)
    except ValueError as exc:
        raise EnvSetError(f"{local.name}: {exc}; nothing was pushed") from None
    others = [where for _, where, body in seen.found if body != line]
    if others:
        raise EnvSetError(f"{local.name} is not the only key: another one is in {', '.join(others)}. {TWO_KEYS}")
    public_line = f"{line} ansible@grumpylab"
    if seen.public.exists():
        public_line = seen.public.read_text().strip()
    elif not is_new and not ctx.args.dry_run:
        seen.public.write_text(public_line + "\n")
        seen.public.chmod(0o644)
        ctx.out(f"{seen.public.name}: written")
    ctx.out(f"  public: {line}")

    values = {ANSIBLE_PRIVATE: encoded, ANSIBLE_PUBLIC: public_line}
    push = [name for name in values if name in catalog and not seen.stored[name]]
    for name, copies in seen.stored.items():
        for where, _ in copies:
            ctx.out(f"{name}: stored already ({where})")
    code = 0
    if push:
        # Without --force, and only when the write token sees no other key: it may see more than the read token.
        try:
            code = ctx.push(push, values=values, options=["--login-key"])
        except EnvSetError as exc:
            ctx.out(f"Not pushed: {exc}")
            code = 1
    if code == OTHER_KEY:
        why = "another key is stored where only the write token sees it (named above)."
        if made_now:
            # Only a key that this very run made: any other may be in use, or its public half on hosts already.
            local.unlink(missing_ok=True)
            raise EnvSetError(f"{why} The key that this run made was removed again; nothing used it")
        raise EnvSetError(f"{why} The other one is {local}. {TWO_KEYS}")
    if code != 0:
        ctx.out(f"Not everything is stored. The key is in the key folder as {local.name}"
                + (", and nothing uses it yet" if is_new else "") + ". Run the same command again.")
        return 1
    if is_new and not ctx.args.dry_run:
        try:
            os.link(local, seen.key)
            local.unlink()
        except (FileExistsError, FileNotFoundError):
            raise EnvSetError("another run has just finished with this key; run this again to check") from None
        seen.public.write_text(public_line + "\n")
        seen.public.chmod(0o644)
        ctx.out(f"{seen.key.name} and {seen.public.name}: made, stored and ready (ed25519)")
    return 0


# ---------------------------------------------------------------- main

def cmd_read_token(ctx: Context) -> int:
    if ctx.args.dry_run:
        ctx.out("DRY RUN: would ask for the new read token, test it and store it as BWS_ACCESS_TOKEN")
        return 0
    token = ctx.prompt("New operations-read token (hidden): ")
    if not present(token):
        raise EnvSetError("no token given; .env unchanged")
    if token == ctx.env.values.get("BWS_ACCESS_TOKEN"):
        ctx.out("BWS_ACCESS_TOKEN: unchanged (this token is already stored)")
        return 0
    child = {k: v for k, v in (ctx.environ if ctx.environ is not None else os.environ).items()
             if k != "BWS_ACCESS_TOKEN"}
    child["BWS_ACCESS_TOKEN"] = token
    args = ["--env-file", str(ctx.args.env_file), "--catalog", str(ctx.args.catalog), "--check"]
    if ctx.runner("secrets-manager-env.py", args, child) != 0:
        ctx.out("The new token could not fetch every catalog key: .env unchanged")
        return 1
    status = ctx.env.set("BWS_ACCESS_TOKEN", token)
    ctx.save()  # first: whoever reads the next line revokes the old token
    ctx.out(f"BWS_ACCESS_TOKEN: {status}")
    ctx.out("Next: revoke the old token in Bitwarden. Every command uses the new one from now on, except in a shell "
            "where BWS_ACCESS_TOKEN is exported: unset it there.")
    return 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="env-set", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--env-file", type=Path, default=None, help="default: the file that make reads")
    parser.add_argument("--catalog", type=Path, default=CATALOG)
    parser.add_argument("--backup-dir", type=Path, default=None,
                        help="where the copies of .env go (default: the key folder's env-backups/)")
    parser.add_argument("--dry-run", action="store_true", help="report what would change; write nothing")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("from-token", help="copy Proxmox token secrets from their JSON files")
    p.add_argument("--identity", help="identity name in proxmox-access.yaml, e.g. agent-ro")
    p.add_argument("nodes", nargs="*", help="nodes, e.g. node01 node02")
    p.add_argument("--file", type=Path, action="append", help="a token file (instead of --identity and nodes)")
    p.add_argument("--token-dir", type=Path, default=None, help="default: proxmox-tokens/ in the configuration's key folder")
    p.add_argument("--push", action="store_true", help="push the keys set to Secrets Manager")
    p.add_argument("--delete-files", action="store_true", help="delete the token files after a successful push")

    p = sub.add_parser("rename", help="rename keys")
    p.add_argument("pairs", nargs="*", metavar="OLD=NEW")
    p.add_argument("--map", type=Path, help="a YAML/JSON mapping, or OLD=NEW lines")
    p.add_argument("--keep-old", action="store_true", help="copy to the new name and keep the old one")

    p = sub.add_parser("remove", help="remove keys the repository no longer uses")
    p.add_argument("keys", nargs="+", metavar="KEY")

    p = sub.add_parser("fill", help="fill missing keys from Secrets Manager")
    p.add_argument("keys", nargs="*", metavar="KEY")
    p.add_argument("--all", action="store_true", help="every catalog key")

    p = sub.add_parser("push", help="push named keys to Secrets Manager")
    p.add_argument("keys", nargs="+", metavar="KEY")
    p.add_argument("--force", action="store_true", help="overwrite a different value in Secrets Manager")

    p = sub.add_parser("agent-keys", help="renew the agents' SSH keys")
    p.add_argument("action", choices=("new", "switch", "back"))
    p.add_argument("--key-dir", type=Path, default=None, help="default: the configuration's key folder")
    p.add_argument("--agent-access", type=Path, default=AGENT_ACCESS, help="the file that lists the public keys")

    p = sub.add_parser("ansible-key", help="make the key for Ansible's login when none exists, or replace it, and push it")
    p.add_argument("action", nargs="?", choices=("new", "switch", "back"), help="replace the key; without a word: make the first one")
    p.add_argument("--key-dir", type=Path, help="default: GRUMPYLAB_KEY_DIR, or the configuration's key folder")

    sub.add_parser("read-token", help="store a new operations-read token in .env")

    args = parser.parse_args(argv)
    args.env_file = args.env_file or operator_env_file(ROOT)
    if args.command == "from-token" and args.delete_files and not args.push:
        parser.error("--delete-files needs --push: token files are deleted only after they are stored")
    # Asked for only here, so that --help works everywhere. Without a configuration this stops (KeyFolderError).
    args.backup_dir = args.backup_dir or secrets_dir(ROOT) / "env-backups"
    if args.command == "from-token":
        args.token_dir = args.token_dir or secrets_dir(ROOT) / "proxmox-tokens"
    if args.command == "agent-keys":
        args.key_dir = args.key_dir or secrets_dir(ROOT)
    return args


COMMANDS = {"from-token": cmd_from_token, "rename": cmd_rename, "remove": cmd_remove,
            "fill": cmd_fill, "push": cmd_push, "agent-keys": cmd_agent_keys,
            "ansible-key": cmd_ansible_key, "read-token": cmd_read_token}


def main(argv: list[str], out: Callable[[str], None] = print, prompt: Callable[[str], str] = hidden_prompt,
         runner: Callable = run_helper, environ: dict | None = None,
         ask: Callable[[str], str | None] = typed_confirmation.ask) -> int:
    args = parse_args(argv)
    if args.dry_run:
        out("DRY RUN: nothing is written or pushed.")
    try:
        return COMMANDS[args.command](Context(args, out, prompt, runner, environ, ask))
    except (EnvSetError, ValueError, OSError) as exc:
        # read_env and our own errors name keys and line numbers, never values.
        print(f"env-set: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nenv-set: interrupted. Run the same command again; it goes on where it can.", file=sys.stderr)
        return 130
