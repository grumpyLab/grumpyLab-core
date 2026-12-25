"""scripts/pinned_images.py: which images it finds, and what it says of them. The registry is invented; none is asked."""

import contextlib
from email.message import Message
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from urllib import error

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import pinned_images  # noqa: E402
from pinned_images import Image, Registry, judge  # noqa: E402

NAME = "registry.example.net/owner/tool"


def digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


class Answer(io.BytesIO):
    def __init__(self, data: bytes, headers: dict[str, str]):
        super().__init__(data)
        self.headers = Message()
        for name, value in headers.items():
            self.headers[name] = value


class Server:
    """Answers like a registry that wants a token, two versions to a page."""

    def __init__(self, tags: list[str]):
        self.tags, self.asked, self.next = tags, [], None
        self.blob = json.dumps({"created": "2026-05-04T03:02:01Z"}).encode()
        self.one = json.dumps({"config": {"digest": digest(self.blob)}}).encode()

    def manifest(self, tag: str) -> bytes:
        return json.dumps({"tag": tag, "manifests": [{"digest": "arm", "platform": {"architecture": "arm64"}},
                                                     {"digest": digest(self.one), "platform": {"architecture": "amd64"}}]}).encode()

    def __call__(self, asked, timeout):
        url, token = asked.full_url, asked.get_header("Authorization")
        self.asked.append((url, token))
        if url.startswith("https://tokens.example.net/"):
            return Answer(b'{"token": "invented"}', {})
        if token != "Bearer invented":
            headers = Message()
            headers["WWW-Authenticate"] = 'Bearer realm="https://tokens.example.net/token",service="registry"'
            raise error.HTTPError(url, 401, "no", headers, None)
        path = url.removeprefix("https://registry.example.net/v2/owner/tool/")
        if path.startswith("tags/list"):
            start = int(path.partition("from=")[2] or 0)
            more = {"Link": self.next or f'</v2/owner/tool/tags/list?from={start + 2}>; rel="next"'} if start + 2 < len(self.tags) else {}
            return Answer(json.dumps({"tags": self.tags[start:start + 2]}).encode(), more)
        kind, _, what = path.partition("/")
        if kind == "blobs":
            return Answer(self.blob, {})
        if what == digest(self.one):
            return Answer(self.one, {})
        if what in self.tags:
            return Answer(self.manifest(what), {})
        raise error.HTTPError(url, 404, "no", Message(), None)


class JudgeTests(unittest.TestCase):
    def setUp(self):
        self.server = Server(["latest", "v1.9.0", "v1.10.0", "v1.11.0-rc1", "2.0.0"])

    def judge(self, version, pinned=None):
        return judge(Image(NAME, version, pinned), Registry(NAME, self.server))

    def test_current(self):
        self.assertEqual(self.judge("v1.10.0", digest(self.server.manifest("v1.10.0"))), ("current", "v1.10.0, built 2026-05-04"))

    def test_newer_by_number_and_only_among_the_same_kind(self):
        self.assertEqual(self.judge("v1.9.0", digest(self.server.manifest("v1.9.0"))), ("newer", "v1.9.0 -> v1.10.0, built 2026-05-04"))

    def test_left_at_a_version_on_purpose(self):
        image = Image(NAME, "v1.9.0", None, "the next one needs a new database")
        self.assertEqual(judge(image, Registry(NAME, self.server)), ("stays", "v1.9.0 -> v1.10.0, built 2026-05-04; the next one needs a new database"))
        # It keeps the version, not an old build of it, and hides nothing that can't be told.
        self.assertEqual(judge(Image(NAME, "v1.10.0", digest(b"old"), "why"), Registry(NAME, self.server))[0], "rebuilt")
        self.assertEqual(judge(Image(NAME, "v7.7.7", None, "why"), Registry(NAME, self.server))[0], "unknown")

    def test_the_same_version_built_again(self):
        word, more = self.judge("v1.10.0", digest(b"an older build"))
        self.assertEqual(word, "rebuilt")
        self.assertIn(digest(self.server.manifest("v1.10.0")), more)

    def test_a_tag_alone_is_named_as_not_pinned(self):
        self.assertEqual(self.judge("v1.10.0"), ("current", "v1.10.0, built 2026-05-04, not pinned by digest"))

    def test_it_says_when_it_cant_tell(self):
        for version, reason in ((None, "no version behind the digest"), ("latest", "is no version number"), ("v7.7.7", "the registry has no version")):
            with self.subTest(version):
                word, more = self.judge(version, digest(b"x"))
                self.assertEqual(word, "unknown")
                self.assertIn(reason, more)

    def test_a_registry_that_fails_is_unknown_never_current(self):
        def down(asked, timeout):
            raise error.URLError("no route")

        def nonsense(asked, timeout):
            return Answer(b"[]", {})

        for opener in (down, nonsense):
            self.assertEqual(judge(Image(NAME, "v1.10.0", None), Registry(NAME, opener))[0], "unknown")

    def test_the_token_goes_to_the_registry_only(self):
        self.judge("v1.10.0")
        self.assertEqual({url.split("/")[2] for url, token in self.server.asked if token}, {"registry.example.net"})
        self.server.next = '<https://elsewhere.example.net/tags>; rel="next"'
        word, more = self.judge("v1.10.0")
        self.assertEqual((word, more), ("unknown", "registry.example.net leads to another host"))
        self.assertFalse([url for url, _ in self.server.asked if "elsewhere" in url])

    def test_only_https(self):
        with self.assertRaises(pinned_images.Unknown):
            Registry(NAME, self.server)._open("http://registry.example.net/")


class FindTests(unittest.TestCase):
    def found(self, files: dict[str, str]) -> dict[str, Image]:
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "init", "-q", str(folder)], check=True)
        for name, text in files.items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text(text)
        subprocess.run(["git", "-C", str(folder), "add", "-A"], check=True)
        return {image.name: image for image in pinned_images.find(folder)}

    def test_each_way_of_naming_an_image(self):
        pin = "sha256:" + "a" * 64
        found = self.found({
            "role/defaults/main.yml": f"tool_image: ghcr.io/owner/one@{pin}  # v5.38.0\n",
            "quadlets/two.container": "[Container]\nImage=docker.io/owner/two:v1.2\n",
            "Containerfile": "FROM docker.io/library/three:3.13-slim\n",
            "services.yaml": f'x:\n  image: "quay.io/owner/four:4.0@{pin}"\n'})
        self.assertEqual({name: (image.version, image.digest) for name, image in found.items()}, {
            "ghcr.io/owner/one": ("v5.38.0", pin), "docker.io/owner/two": ("v1.2", None), "docker.io/library/three": ("3.13-slim", None),
            "quay.io/owner/four": ("4.0", pin)})

    def test_an_image_in_two_places_is_one(self):
        found = self.found({"a.yml": "image: docker.io/owner/two:v1.2\n", "b.yml": "\nimage: docker.io/owner/two:v1.2\n"})
        self.assertEqual(found["docker.io/owner/two"].places, ["a.yml:1", "b.yml:2"])

    def test_the_reason_to_stay_is_in_the_line_above(self):
        found = self.found({"a.yml": "# stays: it is tested with this\nimage: docker.io/owner/one:v1\nimage: docker.io/owner/two:v1\n",
                            "Containerfile": "# stays:\nFROM docker.io/owner/three:v1\n"})
        self.assertEqual({name[-3:]: image.stays for name, image in found.items()}, {"one": "it is tested with this", "two": None, "ree": None})

    def test_what_is_no_pinned_image(self):
        self.assertEqual(self.found({"a.yml": "image: our-own-toolbox:latest\nimage: debian-13\n# image: docker.io/owner/old:v1\nimage: '{{ some_image }}'\n",
                                     "docs/x.yml": "image: docker.io/owner/two:v1\n", "tests/x.yml": "image: docker.io/owner/two:v1\n"}), {})

    def test_the_core_itself_names_every_version(self):
        for image in pinned_images.find(ROOT):
            self.assertTrue(image.version and pinned_images.numbers(image.version), f"{image.places}: write the version behind the digest, # v1.2.3")


class MainTests(unittest.TestCase):
    def test_the_exit_code_tells_what_there_is_to_do(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "init", "-q", str(folder)], check=True)
        server = Server(["v1.0", "v1.1"])
        for version, wanted in (("v1.1", 0), ("v1.0", 1), ("v1.0 stays", 0), ("v9.9", 2)):
            version, _, stays = version.partition(" ")
            (folder / "a.yml").write_text(("# stays: why\n" if stays else "") + f"image: {NAME}:{version}\n")
            subprocess.run(["git", "-C", str(folder), "add", "-A"], check=True)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(pinned_images.main([str(folder)], lambda name: Registry(name, server)), wanted)


if __name__ == "__main__":
    unittest.main()
