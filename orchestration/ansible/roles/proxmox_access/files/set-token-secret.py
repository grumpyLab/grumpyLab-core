"""Give a Proxmox API token the secret already stored for it, then check it against the local API.

Run on the node as root, with {"tokenid": "user@realm!name", "secret": "..."} on
standard input, never in an argument. Proxmox makes a new random secret for every
new token and has no command to set one, so this changes the token's line in
/etc/pve/priv/token.cfg ("user@realm!name secret"), which is where pveproxy reads
it. The secret is never printed. Prints "changed" or "unchanged".

Exit 0: the API accepts the stored secret. 2: bad input, the token isn't in the
file once, or the API refuses the secret.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import ssl
import sys
import time
import urllib.error
import urllib.request

TOKEN_FILE = Path("/etc/pve/priv/token.cfg")
API = "https://127.0.0.1:8006/api2/json/version"
TOKENID = re.compile(r"^[A-Za-z0-9._@-]+![A-Za-z][A-Za-z0-9._-]*$")
SECRET = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class TokenError(ValueError):
    pass


def replace(text: str, tokenid: str, secret: str) -> tuple[str, bool]:
    """token.cfg's text with the token's secret replaced, and whether it changed."""
    if not TOKENID.match(tokenid):
        raise TokenError("the token id is malformed")
    if not SECRET.match(secret):
        raise TokenError(f"the stored secret for {tokenid} is not a Proxmox token secret")
    lines = text.splitlines(keepends=True)
    found = [index for index, line in enumerate(lines) if line.split(" ", 1)[0] == tokenid]
    if len(found) != 1:
        raise TokenError(f"{tokenid} is in {TOKEN_FILE} {len(found)} times, not once")
    new = f"{tokenid} {secret}\n"
    if lines[found[0]] == new:
        return text, False
    lines[found[0]] = new
    return "".join(lines), True


def accepted(tokenid: str, secret: str, url: str = API, tries: int = 10, wait: float = 1.0) -> bool:
    """Whether the local API accepts the token. Only loopback is asked, so its certificate isn't checked."""
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    request = urllib.request.Request(url, headers={"Authorization": f"PVEAPIToken={tokenid}={secret}"})
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(request, context=context, timeout=10):
                return True
        except urllib.error.HTTPError as exc:
            if exc.code != 401:
                raise TokenError(f"the local API answered {exc.code}") from None
        except OSError as exc:
            raise TokenError(f"the local API could not be asked: {exc.__class__.__name__}") from None
        if attempt + 1 < tries:
            time.sleep(wait)
    return False


def main(stdin=sys.stdin, path: Path = TOKEN_FILE, check=accepted) -> int:
    try:
        data = json.load(stdin)
        tokenid, secret = str(data["tokenid"]), str(data["secret"]).strip()
        text, changed = replace(path.read_text(), tokenid, secret)
        if changed:
            # In place: /etc/pve is the cluster file system, which allows no new file modes.
            with path.open("r+") as handle:
                handle.write(text)
                handle.truncate()
        if not check(tokenid, secret):
            raise TokenError(f"the local API refuses the stored secret for {tokenid}")
    except (TokenError, OSError, ValueError, KeyError) as exc:
        print(f"set-token-secret: {exc}", file=sys.stderr)
        return 2
    print("changed" if changed else "unchanged")
    return 0


if __name__ == "__main__":
    sys.exit(main())
