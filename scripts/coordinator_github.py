#!/usr/bin/env python3
"""GitHub for the coordinator's sessions: the coordinator's own App, never the operator's login.

  coordinator_github.py gh ARGS...           gh with the App's token (scripts/coordinator-bin/gh)
  coordinator_github.py credential get       Git's credential helper, for the organization only
  coordinator_github.py status               the App, and until when its token is valid
  coordinator_github.py session-env          the lines a session's environment file needs
  coordinator_github.py mint                 a new token (make coordinator-github-token, in the toolbox)
  coordinator_github.py check                the key is the App's and gets a token; writes nothing
                                             (make coordinator-github-check)

The coordinator's sessions run on the operator's workstation (docs/specifications/ai-pdlc-specification.md#identity).
Like an agent host's (orchestration/ansible/roles/agent_host), the App's key
signs a short JWT, GitHub gives an installation token of at most an hour,
narrowed to the agents' permissions, and gh and Git get only that token.

- The key is a file in the configuration's key folder (checkout_paths.secrets_dir,
  gitignored, mode 0600), named by the setting key_file, and nowhere else: a
  lost key is replaced, not restored (docs/specifications/access-specification.md#reissuable-secrets).
  Only `mint` and `check`, in the toolbox, read it.
- The token is kept in the configuration's key folder (checkout_paths.secrets_dir,
  gitignored) under github-coordinator/, mode 0600, with a status file. gh and
  Git ask for a new one through `scripts/toolbox make coordinator-github-token`
  when less than REFRESH_BEFORE is left.
- gh and Git use it only in the coordinator's sessions: their environment puts
  scripts/coordinator-bin first in PATH, names the credential helper, and points
  GH_CONFIG_DIR at an empty folder, so the operator's own gh login and Git
  credentials aren't used there (`session-env`; the operator's terminal keeps them).
  Without a configuration, or with a value that names none, there is no key folder.
  `session-env` prints its lines all the same, so that the session doesn't fall back
  to the operator's login; gh and Git then refuse there, and say what is wrong.

The parts on the workstation use the standard library only; `mint` and `check`
need PyYAML and cryptography, which the toolbox has. This stops accidents, not
intent: a session can read the token, as on an agent host. Nothing here prints
a token or a key.
"""

from __future__ import annotations

import datetime as dt
import email.utils
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
from urllib import error as urlerror, request as urlrequest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from checkout_paths import ConfigError, path as config_path, secrets_dir  # noqa: E402

SHIMS = ROOT / "scripts/coordinator-bin"
ROLES = ROOT / "orchestration/ansible/roles"
SETTINGS = "metadata/config/private/agent-hosts.yaml"
KEY_FILE = "github-app-coordinator.pem"  # in the key folder, unless the setting key_file names another
API_URL = "https://api.github.com"
FOLDER = "github-coordinator"
NO_FOLDER = Path("/nonexistent") / FOLDER  # for gh's settings where there is no key folder: never the operator's
HOST = "github.com"
# A token is renewed when less than this is left: a long gh or Git run must not outlast it.
REFRESH_BEFORE = dt.timedelta(minutes=10)
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
# GitHub refuses a signed request whose token is not yet valid or already expired, and calls it
# bad credentials. The token script makes it valid from JWT_BACKDATE before this clock's now to
# JWT_LIFETIME after, so only a clock more than JWT_BACKDATE ahead of GitHub's, or more than
# JWT_LIFETIME behind, is to blame; within that, the key is.
CLOCK_FIX = ("set the clock first; on a Mac the toolbox runs in Podman's VM, whose clock falls behind "
             "after sleep: `podman machine ssh sudo chronyc -a makestep`, or when chrony is not "
             "synchronised and that changes nothing, set it from the Mac's: "
             "`podman machine ssh \"sudo date -u -s @$(date -u +%s)\"` (both act on the default machine)")
TOOLBOX_HINT = "it needs PyYAML and cryptography, which the toolbox has: `scripts/toolbox make coordinator-github-{}`"


class CoordinatorError(Exception):
    pass


def role_module(name: str):
    """One of the hosts' GitHub scripts, for the parts they share with the workstation."""
    role = "agent_host" if name == "gh-grumpylab" else "github_app"
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), str(ROLES / role / "files" / name))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    sys.dont_write_bytecode, before = True, sys.dont_write_bytecode  # nothing compiled next to the role's files
    try:
        loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = before
    return module


def token_dir(root: Path = ROOT) -> Path:
    return secrets_dir(root) / FOLDER


def read_status(folder: Path) -> dict:
    try:
        return json.loads((folder / "status.json").read_text())
    except (OSError, ValueError):
        return {}


def needs_token(folder: Path, now: dt.datetime | None = None) -> bool:
    """Whether there is no token, or less than REFRESH_BEFORE is left of it."""
    status = read_status(folder)
    try:
        expires = dt.datetime.strptime(status["expires_at"], TIME_FORMAT).replace(tzinfo=dt.timezone.utc)
    except (KeyError, TypeError, ValueError):
        return True
    now = now or dt.datetime.now(dt.timezone.utc)
    return not (folder / "token").is_file() or expires - REFRESH_BEFORE <= now


def refresh(root: Path = ROOT, run=subprocess.run) -> None:
    """A new token through the toolbox, which reads the key file; its output goes to stderr."""
    result = run([str(root / "scripts/toolbox"), "make", "coordinator-github-token"], cwd=root,
                 stdout=sys.stderr, stdin=subprocess.DEVNULL, check=False)
    if result.returncode:
        raise CoordinatorError("no new token: `scripts/toolbox make coordinator-github-token` failed "
                               f"({result.returncode}); `make coordinator-github-check` says why")


def ensure_token(folder: Path, root: Path = ROOT, run=subprocess.run) -> dict:
    """The status of a token that is good for at least REFRESH_BEFORE, renewing it first if needed."""
    if needs_token(folder):
        refresh(root, run)
        if needs_token(folder):
            raise CoordinatorError(f"still no usable token in {folder} after a renewal")
    return read_status(folder)


# --- On the workstation: gh, Git and the session's environment (standard library only) ---

WRAPPER_MARKER = b"grumpylab-coordinator-gh-wrapper"


def is_wrapper(candidate: Path) -> bool:
    """Whether this gh is a coordinator wrapper, from this checkout or another one."""
    try:
        with candidate.open("rb") as handle:
            return WRAPPER_MARKER in handle.read(4096)
    except OSError:
        return False


def real_gh(environ: dict) -> str:
    """The installed gh: the first in PATH that isn't a coordinator wrapper of any checkout."""
    for folder in environ.get("PATH", "").split(os.pathsep):
        candidate = Path(folder or ".") / "gh"
        if folder and Path(folder).resolve() != SHIMS.resolve() and os.access(candidate, os.X_OK) \
                and candidate.is_file() and not is_wrapper(candidate):
            return str(candidate)
    raise CoordinatorError("gh is not installed (no gh in PATH besides coordinator wrappers in scripts/coordinator-bin)")


def status_text(folder: Path) -> str:
    status = read_status(folder)
    if not status.get("expires_at"):
        return f"github.com\n  No token yet for the coordinator's App; the next gh or git command makes one.\n"
    return (f"github.com\n  App: {status.get('app')}, for the organization {status.get('org')}\n"
            f"  Token: valid until {status['expires_at']}, renewed on demand (make coordinator-github-token)\n"
            "  Read from the coordinator's settings; GitHub was not asked.\n")


def gh_environment(environ: dict, folder: Path, token: str | None, wrapper) -> dict:
    env = {key: value for key, value in environ.items()
           if key not in wrapper.TOKEN_VARIABLES + wrapper.DROPPED_VARIABLES}
    gh_config = folder / "gh-config"  # empty: the operator's login and aliases aren't read
    gh_config.mkdir(parents=True, exist_ok=True)
    env.update(GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1", GH_CONFIG_DIR=str(gh_config))
    if token is not None:
        env["GH_TOKEN"] = token
    return env


def run_gh(argv: list[str], environ: dict, folder: Path, root: Path = ROOT, run=subprocess.run,
           execute=os.execve) -> int:
    wrapper = role_module("gh-grumpylab")
    reason = wrapper.refusal(argv)
    if reason:
        print(f"gh: {reason.replace('on this host', 'in the coordinator’s sessions')}", file=sys.stderr)
        return 2
    if wrapper.subcommand(argv, "auth") == "status":
        print(status_text(folder), end="")
        return 0
    try:
        gh = real_gh(environ)
        token = None
        if argv and set(argv) not in wrapper.NO_TOKEN_NEEDED:
            ensure_token(folder, root, run)
            token = role_module("git-credential-grumpylab").usable_token({"token_dir": str(folder)})
    except CoordinatorError as exc:
        print(f"gh: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # the helper's Refused
        if type(exc).__name__ != "Refused":
            raise
        print(f"gh: {exc}", file=sys.stderr)
        return 1
    execute(gh, [gh, *argv], gh_environment(environ, folder, token, wrapper))
    return 1


def credential(argv: list[str], stdin, stdout, folder: Path, root: Path = ROOT, run=subprocess.run) -> int:
    """Git's credential helper. Whenever it can't help it says why and answers quit=1, so Git never prompts."""
    helper = role_module("git-credential-grumpylab")
    fields = helper.read_request(stdin)
    if (argv[:1] or [""])[0] != "get":
        return 0  # store and erase: the token is the coordinator's, renewed here
    try:
        if fields.get("protocol") != "https" or fields.get("host") != HOST:
            raise helper.Refused(f"only https://{HOST}/ is served, not "
                                 f"{fields.get('protocol', '?')}://{fields.get('host', '?')}")
        status = ensure_token(folder, root, run)
        stdout.write(helper.answer(fields, {"org": status["org"], "token_dir": str(folder)}))
    except (helper.Refused, CoordinatorError, KeyError) as exc:
        print(f"git-credential-grumpylab-coordinator: {exc}", file=sys.stderr)
        stdout.write("quit=1\n")
    return 0


def session_env(folder: Path) -> str:
    """Lines for a session's environment file: gh and Git use the App there, and only there."""
    helper = SHIMS / "git-credential-grumpylab-coordinator"
    settings = [
        ("credential.https://github.com.helper", ""),  # forget the operator's helpers for GitHub
        ("credential.https://github.com.helper", shlex.quote(str(helper))),
        ("credential.https://github.com.useHttpPath", "true"),
    ]
    lines = [f'export PATH={shlex.quote(str(SHIMS))}:"$PATH"',
             f"export GH_CONFIG_DIR={shlex.quote(str(folder / 'gh-config'))}",
             "unset GH_TOKEN GITHUB_TOKEN GH_ENTERPRISE_TOKEN GITHUB_ENTERPRISE_TOKEN",
             f"export GIT_CONFIG_COUNT={len(settings)}"]
    for index, (key, value) in enumerate(settings):
        lines += [f"export GIT_CONFIG_KEY_{index}={shlex.quote(key)}",
                  f"export GIT_CONFIG_VALUE_{index}={shlex.quote(value)}"]
    return "\n".join(lines) + "\n"


# --- In the toolbox: the token from the key (PyYAML, cryptography) ---

def app_settings(path: Path | None = None) -> dict:
    """The App, the organization and the permissions, from the agent hosts' settings."""
    import yaml

    path = path or config_path(SETTINGS)
    try:
        doc = yaml.safe_load(path.read_text()) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise CoordinatorError(f"cannot read {SETTINGS}: {exc}") from None
    app = doc.get("coordinator_github_app") or {}
    missing = [f"coordinator_github_app.{key}" for key in ("name", "app_id", "installation_id")
               if not str(app.get(key) or "").strip()]
    missing += [key for key in ("agent_host_github_org", "agent_host_github_permissions") if not doc.get(key)]
    if missing:
        raise CoordinatorError(f"{SETTINGS}: not set: {', '.join(missing)}")
    key_file = str(app.get("key_file") or KEY_FILE)
    if Path(key_file).name != key_file:
        raise CoordinatorError(f"{SETTINGS}: coordinator_github_app.key_file is a file name in the key folder, "
                               f"not a path: {key_file}")
    return {"app": app["name"], "app_id": str(app["app_id"]), "installation_id": str(app["installation_id"]),
            "org": doc["agent_host_github_org"], "permissions": dict(doc["agent_host_github_permissions"]),
            "key_file": key_file}


def key_from(key_file: Path) -> bytes:
    """The App's key, from its file in the key folder, which must be the owner's alone."""
    try:
        if key_file.stat().st_mode & 0o077:
            raise CoordinatorError(f"{key_file} can be read by others; `chmod 600` it")
        key = key_file.read_bytes()
    except FileNotFoundError:
        raise CoordinatorError(f"no key at {key_file} "
                               "(docs/specifications/bootstrap-order-specification.md#path-1-build-from-scratch, step 4)") from None
    except OSError as exc:
        raise CoordinatorError(f"cannot read {key_file}: {type(exc).__name__}") from None
    if b"PRIVATE KEY" not in key:
        raise CoordinatorError(f"{key_file} holds no PEM private key")
    return key


def _write(path: Path, text: str) -> None:
    """Replace a file as a whole, mode 0600, never leaving a partly written one."""
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "w") as stream:
            stream.write(text)
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def clock_skew(api_url: str, opener=urlrequest.urlopen) -> float | None:
    """Seconds this clock is ahead of GitHub's (negative: behind), from its Date header; None if unknown."""
    try:
        with opener(urlrequest.Request(api_url.rstrip("/") + "/", headers={"User-Agent": "coordinator-github"}),
                    timeout=10) as response:
            date = response.headers.get("Date")
    except urlerror.HTTPError as exc:  # an answer is an answer: it has a Date too
        date = exc.headers.get("Date")
    except (urlerror.URLError, OSError, ValueError):
        return None
    try:
        theirs = email.utils.parsedate_to_datetime(date)
    except (TypeError, ValueError):
        return None
    return (utc_now() - theirs).total_seconds()


def _with_github(api_url: str, call):
    """Run a request to GitHub; when it fails, blame a wrong clock rather than the key if that is the cause."""
    tokens = role_module("grumpylab-github-token")
    try:
        return call(tokens)
    except tokens.TokenError as exc:
        skew = clock_skew(api_url)
        if skew is not None and not -tokens.JWT_LIFETIME < skew < tokens.JWT_BACKDATE:
            where = "behind" if skew < 0 else "ahead of"
            raise CoordinatorError(f"this clock is {abs(skew):.0f} seconds {where} GitHub's, so GitHub refuses the "
                                   f"App's signed request; the key may well be fine ({exc}). {CLOCK_FIX[0].upper()}"
                                   f"{CLOCK_FIX[1:]}") from None
        raise CoordinatorError(str(exc)) from None


def mint(settings: dict, key: bytes, folder: Path, api_url: str | None = None) -> str:
    """A new token in `folder`; returns its expiry. The key must be the App's own."""
    config = {**settings, "api_url": api_url or API_URL}

    def request(tokens):
        tokens.check_app(config, key)
        return tokens.request_token(config, key)

    token, expires = _with_github(config["api_url"], request)
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    _write(folder / "token", token)
    now = dt.datetime.now(dt.timezone.utc).strftime(TIME_FORMAT)
    _write(folder / "status.json", json.dumps({"app": settings["app"], "org": settings["org"],
                                               "expires_at": expires, "last_success": now}, indent=2) + "\n")
    return expires


def check(settings: dict, key: bytes, api_url: str | None = None) -> str:
    """The bootstrap's check: the key is the App's and gets a token. Writes nothing."""
    tokens = role_module("grumpylab-github-token")
    config = {**settings, "api_url": api_url or API_URL}

    def request(tokens):
        tokens.check_app(config, key)
        return tokens.request_token(config, key)

    _, expires = _with_github(config["api_url"], request)
    return (f"the key of {settings['app']} works ({tokens.fingerprint(key)}); "
            f"a token for {settings['org']} would be valid until {expires}")


def main(argv: list[str], environ=os.environ, stdin=sys.stdin, stdout=sys.stdout) -> int:
    command, rest = (argv[0], argv[1:]) if argv else ("", [])
    try:
        try:
            folder = token_dir()
        except ConfigError as exc:  # no configuration, or a value that names none
            if command == "session-env":
                stdout.write(session_env(NO_FOLDER))
                print(f"coordinator_github: {exc}\n  Until then gh and Git refuse in this session.", file=sys.stderr)
                return 0
            if command == "credential" and rest[:1] == ["get"]:
                stdout.write("quit=1\n")  # or Git would ask for a login
            raise CoordinatorError(str(exc)) from None
        if command == "gh":
            return run_gh(rest, dict(environ), folder)
        if command == "credential":
            return credential(rest, stdin, stdout, folder)
        if command == "status":
            print(status_text(folder), end="")
            return 0
        if command == "session-env":
            stdout.write(session_env(folder))
            return 0
        if command in ("mint", "check"):
            try:
                import cryptography  # noqa: F401
                import yaml  # noqa: F401
            except ModuleNotFoundError as exc:
                target = "token" if command == "mint" else "check"
                raise CoordinatorError(f"{exc.name} is not installed here; {TOOLBOX_HINT.format(target)}") from None
            settings = app_settings()
            key = key_from(folder.parent / settings["key_file"])
            if command == "mint":
                print(f"coordinator_github: new token, valid until {mint(settings, key, folder)}")
            else:
                print(f"coordinator_github: {check(settings, key)}")
            return 0
    except CoordinatorError as exc:
        print(f"coordinator_github: {exc}", file=sys.stderr)
        return 1
    print(__doc__.split("\n\n")[1], file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
