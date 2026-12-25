#!/usr/bin/env python3
"""List every container image that the core and the configuration name, and whether a newer one exists.

  python3 scripts/pinned_images.py [FOLDER ...]     without a folder: this core and its configuration

It only reads: the tracked files, and the images' own registries, without a login. A new version stays a pull
request, after reading its release notes. An image pinned by digest needs its version in a comment behind it:

  some_image: ghcr.io/owner/name@sha256:<digest>  # v5.38.0

An image that is left at an older version on purpose says so in the line above it, with the reason:

  # stays: <why>

What it says of an image:
  current   no newer version, and the same build
  newer     a version with a higher number exists. Only versions written the same way are compared: v5.38.0 with
            v5.39.0, never with 5.39.0-rc1 or latest
  stays     a newer version exists, and the line above says why this one is kept
  rebuilt   the same version was built again, often for a security fix in what is below the program
  unknown   it can't tell, and says why

"stays" is silent about every newer version, also one in the same line, such as 3.13.5 for 3.13.4.
A registry's answer is another person's text. It can't send this command to an address inside a private network
(unless the image's registry is there itself) or to anything but https, and nothing in it steers the terminal.

The date is that of the newest version's build: a long silence may mean that the project has ended.
Ends with 0 if all are current or stay, 1 if one is newer or rebuilt, 2 if one is unknown.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import http.client
import ipaddress
import json
from pathlib import Path
import re
import socket
import subprocess
import sys
import unicodedata
from urllib import error, parse, request

import checkout_paths

SUFFIXES = {".yml", ".yaml", ".container", ".j2"}
NAMES = {"Containerfile", "Dockerfile"}
# docs and tests hold examples and invented images.
LEFT_OUT = ("docs/", "tests/")
IMAGE = re.compile(
    r"""(?:^\s*FROM\s+|\bImage=|\b(?:[a-z0-9_]+_)?image["']?:\s*["']?)      # where an image is named
        (?P<name>[a-z0-9-]+(?:\.[a-z0-9-]+)+(?::\d+)?/[a-z0-9._/-]+)        # with its registry
        (?::(?P<tag>[\w.-]+))?(?:@(?P<digest>sha256:[0-9a-f]{64}))?
        (?:["']?\s+\#\s*(?P<version>[\w.-]*\d[\w.-]*))?""", re.X)
STAYS = re.compile(r"^\s*#\s*stays:\s*(\S.*?)\s*$")
MANIFESTS = ", ".join(f"application/vnd.{kind}+json" for kind in (
    "oci.image.index.v1", "docker.distribution.manifest.list.v2", "oci.image.manifest.v1", "docker.distribution.manifest.v2"))
LIMIT = 16 * 1024 * 1024
PAGES = 100


class Unknown(Exception):
    pass


@dataclass
class Image:
    name: str
    version: str | None
    digest: str | None
    stays: str | None = None
    places: list[str] = field(default_factory=list)


def find(folder: Path) -> list[Image]:
    """The images in a checkout's tracked files, each once, with every place."""
    listed = subprocess.run(["git", "-c", f"safe.directory={folder}", "-C", str(folder), "ls-files", "-z"], capture_output=True, text=True)
    if listed.returncode:
        raise SystemExit(f"{folder}: {listed.stderr.strip()}")
    found: dict[tuple, Image] = {}
    for name in listed.stdout.split("\0"):
        path = folder / name
        if name.startswith(LEFT_OUT) or not (path.suffix in SUFFIXES or path.name in NAMES) or path.is_symlink() or not path.is_file():
            continue
        lines = path.read_text(errors="replace").splitlines()
        for number, line in enumerate(lines, 1):
            match = None if line.lstrip().startswith("#") else IMAGE.search(line)
            if match:
                stays = STAYS.match(lines[number - 2]) if number > 1 else None
                image = Image(match["name"], match["tag"] or match["version"], match["digest"], stays[1] if stays else None)
                found.setdefault((image.name, image.version, image.digest, image.stays), image).places.append(f"{name}:{number}")
    return list(found.values())


def shape(tag: str) -> str:
    return re.sub(r"[0-9]+", "#", tag)


def numbers(tag: str) -> tuple[int, ...]:
    return tuple(map(int, re.findall(r"[0-9]+", tag)))


def clean(text: str) -> str:
    """The text without control and format characters, which could steer the terminal."""
    return "".join("?" if unicodedata.category(char)[0] == "C" else char for char in text)


def addresses(host: str, port: int = 443) -> list[tuple]:
    """What the name leads to, as (family, address) for a connection."""
    return [(family, address) for family, _, _, _, address in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]


def is_inside(address: tuple) -> bool:
    """A private, loopback, link-local or other address that isn't out on the internet."""
    found = ipaddress.ip_address(address[0])
    found = getattr(found, "ipv4_mapped", None) or found
    return not found.is_global or found.is_multicast


class Connection(http.client.HTTPSConnection):
    """https to an address that was looked at first, and to that very one, so a name can't change in between."""

    def __init__(self, *args, may_go_inside: bool = False, **kwargs):
        super().__init__(*args, **kwargs)
        self.may_go_inside = may_go_inside
        self._create_connection = self._dial

    def _dial(self, target, timeout=None, source_address=None):
        found = addresses(*target)
        if not self.may_go_inside and any(is_inside(address) for _, address in found):
            raise Unknown(f"refusing {target[0]}: it leads to an address inside a private network")
        problem = OSError(f"{target[0]} has no address")
        for family, address in found:
            line = socket.socket(family, socket.SOCK_STREAM)
            try:
                line.settimeout(timeout)
                line.connect(address)
                return line
            except OSError as failed:
                line.close()
                problem = failed
        raise problem


class Https(request.HTTPSHandler):
    def __init__(self, may_go_inside: bool):
        super().__init__()
        self.may_go_inside = may_go_inside

    def https_open(self, asked):
        return self.do_open(Connection, asked, may_go_inside=self.may_go_inside)


class Redirects(request.HTTPRedirectHandler):
    """Only to https. The token isn't sent on: it is no header that a redirect takes over."""

    def redirect_request(self, asked, answer, code, message, headers, url):
        if parse.urlsplit(url).scheme != "https":
            raise Unknown(f"refusing a redirect to {url}: not https")
        return super().redirect_request(asked, answer, code, message, headers, url)


class Registry:
    """One image at its registry, read without a login."""

    def __init__(self, name: str, opener=None):
        host, self.path = name.split("/", 1)
        self.host = {"docker.io": "registry-1.docker.io"}.get(host, host)
        self.opener, self.token = opener, None

    def _direct(self):
        """Without a proxy, which would look the names up itself. A registry inside may stay inside."""
        name, _, port = self.host.partition(":")
        inside = any(is_inside(address) for _, address in addresses(name, int(port or 443)))
        return request.build_opener(request.ProxyHandler({}), Https(inside), Redirects()).open

    def _open(self, url: str, token: str | None = None):
        if not url.startswith("https://"):
            raise Unknown(f"refusing {url}: not https")
        asked = request.Request(url, headers={"Accept": MANIFESTS, "User-Agent": "pinned-images"})
        if token:
            asked.add_unredirected_header("Authorization", f"Bearer {token}")
        if self.opener is None:
            self.opener = self._direct()
        with self.opener(asked, timeout=30) as answer:
            data = answer.read(LIMIT + 1)
            if len(data) > LIMIT:
                raise Unknown(f"{url}: the answer is too long")
            return data, answer.headers

    def get(self, path: str):
        """The answer's bytes and headers. A registry says itself where it gives out its tokens."""
        url = parse.urljoin(f"https://{self.host}/v2/{self.path}/", path)
        if parse.urlsplit(url).netloc != self.host:
            raise Unknown(f"{self.host} leads to another host")
        try:
            try:
                return self._open(url, self.token)
            except error.HTTPError as refused:
                told = dict(re.findall(r'(\w+)="([^"]*)"', refused.headers.get("WWW-Authenticate") or ""))
                if refused.code != 401 or self.token or not told.get("realm"):
                    raise
            query = parse.urlencode({"service": told.get("service", ""), "scope": f"repository:{self.path}:pull"})
            given = json.loads(self._open(f"{told['realm']}?{query}")[0])
            self.token = given.get("token") or given.get("access_token")
            return self._open(url, self.token)
        except error.HTTPError as refused:
            raise Unknown(f"{self.host}: HTTP {refused.code}") from None
        except (OSError, ValueError, http.client.HTTPException) as problem:
            raise Unknown(f"{self.host}: {problem or type(problem).__name__}") from None

    def tags(self) -> list[str]:
        found, path = [], "tags/list?n=1000"
        for _ in range(PAGES):
            data, headers = self.get(path)
            found += json.loads(data).get("tags") or []
            more = re.search(r'<([^>]+)>;\s*rel="?next', headers.get("Link") or "")
            if not more:
                return found
            path = more[1]
        raise Unknown(f"{self.host}: more than {PAGES} pages of versions")

    def digest(self, tag: str) -> str:
        return "sha256:" + hashlib.sha256(self.get(f"manifests/{tag}")[0]).hexdigest()

    def built(self, tag: str) -> str:
        """The day the version was built, or nothing: some builds hide it."""
        manifest = json.loads(self.get(f"manifests/{tag}")[0])
        if "manifests" in manifest:
            one = next((m for m in manifest["manifests"] if (m.get("platform") or {}).get("architecture") == "amd64"), None)
            if one is None:
                return ""
            manifest = json.loads(self.get(f"manifests/{one['digest']}")[0])
        day = str(json.loads(self.get(f"blobs/{manifest['config']['digest']}")[0]).get("created") or "")[:10]
        return day if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day) and day > "1980-01-02" else ""

    def when(self, tag: str) -> str:
        day = self.built(tag)
        return f", built {day}" if day else ""


def judge(image: Image, registry: Registry) -> tuple[str, str]:
    """What there is to say of an image: the word, and the rest of the line."""
    if not image.version:
        return "unknown", "no version behind the digest; add it as a comment"
    if not numbers(image.version):
        return "unknown", f"{image.version} is no version number"
    try:
        same = [tag for tag in registry.tags() if shape(tag) == shape(image.version)]
        if image.version not in same:
            return "unknown", f"the registry has no version {image.version}"
        newest = max(same, key=numbers)
        when = registry.when(newest)
        newer = numbers(newest) > numbers(image.version)
        if newer and not image.stays:
            return "newer", f"{image.version} -> {newest}{when}"
        # Before "stays": that keeps the version, not an old build of it.
        build = registry.digest(image.version) if image.digest else None
        if build != image.digest:
            return "rebuilt", f"{image.version} has another build{registry.when(image.version)}: {build}"
        if newer:
            return "stays", f"{image.version} -> {newest}{when}; {image.stays}"
        return "current", f"{image.version}{when}" + ("" if image.digest else ", not pinned by digest")
    except Unknown as problem:
        return "unknown", str(problem)
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError) as problem:
        return "unknown", f"{registry.host} gave an unexpected answer ({type(problem).__name__})"


def main(arguments: list[str], registry=Registry) -> int:
    if arguments and arguments[0].startswith("-"):
        print(__doc__)
        return 0 if arguments[0] in ("-h", "--help") else 2
    if arguments:
        folders = [Path(folder).resolve() for folder in arguments]
    else:
        folders = list(dict.fromkeys((checkout_paths.CORE, checkout_paths.config_dir())))
    words = []
    for folder in folders:
        for image in find(folder):
            word, more = judge(image, registry(image.name))
            words.append(word)
            print(clean(f"{word:8} {image.name}  {more}") + "\n" + clean(f"         {', '.join(image.places)}"))
    if not words:
        print("no image found")
    return 2 if "unknown" in words else 1 if {"newer", "rebuilt"} & set(words) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
