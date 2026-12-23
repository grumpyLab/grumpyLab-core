import datetime as dt
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import cloud_images as ci  # noqa: E402
from proxmox_config import Config  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DEBIAN_INDEX = """<html><body><a href="../">../</a><a href="20251001-2250/">20251001-2250/</a>
<a href="20251117-2299/">20251117-2299/</a><a href="latest/">latest/</a><a href="daily/">daily/</a></body></html>"""
ROCKY_INDEX = """<a href="Rocky-9-GenericCloud-Base-9.5-20241118.0.x86_64.qcow2">x</a>
<a href="Rocky-9-GenericCloud-Base-9.6-20250531.0.x86_64.qcow2">x</a>
<a href="Rocky-9-GenericCloud-Base-9.6-20250531.0.x86_64.qcow2.CHECKSUM">x</a>
<a href="Rocky-9-GenericCloud-Base-9.10-20260101.0.x86_64.qcow2">x</a>
<a href="Rocky-9-GenericCloud-Base.latest.x86_64.qcow2">x</a>
<a href="https://elsewhere.example/evil.qcow2">x</a>"""
D512 = "ab" * 64
D256 = "cd" * 32


def fake_fetch(pages):
    def fetch(url):
        if url not in pages:
            raise AssertionError(f"unexpected fetch {url}")
        return pages[url].encode() if isinstance(pages[url], str) else pages[url]
    return fetch


class ResolutionTests(unittest.TestCase):
    def setUp(self):
        self.config = Config(ROOT)

    def test_index_entries_drop_parents_and_absolute_links(self):
        entries = ci.index_entries(ROCKY_INDEX + DEBIAN_INDEX)
        self.assertNotIn("../", entries)
        self.assertFalse(any("://" in e for e in entries))

    def test_select_newest_with_natural_sort_and_pin(self):
        entries = ci.index_entries(ROCKY_INDEX)
        source = self.config.image("rocky-9")["source"]
        newest = ci.select_entry(entries, source["match"], source["version_fields"])
        self.assertEqual(newest["version"], "9.10-20260101.0")
        pinned = ci.select_entry(entries, source["match"], source["version_fields"], "9.6-20250531.0")
        self.assertEqual(pinned["match"], "Rocky-9-GenericCloud-Base-9.6-20250531.0.x86_64.qcow2")
        with self.assertRaises(ci.ResolveError):
            ci.select_entry(entries, source["match"], source["version_fields"], "9.9-1")

    def test_parse_checksums_gnu_bsd_and_conflicts(self):
        self.assertEqual(ci.parse_checksums(f"{D512}  disk.qcow2\n{'00' * 64}  other\n", "disk.qcow2", "sha512"), D512)
        self.assertEqual(ci.parse_checksums(f"# comment\nSHA256 (disk.qcow2) = {D256}\n", "disk.qcow2", "sha256"), D256)
        with self.assertRaises(ci.ResolveError):
            ci.parse_checksums(f"{D256}  disk.qcow2\n", "disk.qcow2", "sha512")
        with self.assertRaises(ci.ResolveError):
            ci.parse_checksums(f"{D256}  disk.qcow2\n{'ef' * 32}  disk.qcow2\n", "disk.qcow2", "sha256")

    def test_resolve_debian(self):
        base = "https://cloud.debian.org/images/cloud/trixie/"
        name = "debian-13-genericcloud-amd64-20251117-2299.qcow2"
        resolved = ci.resolve(self.config.image("debian-13"), fake_fetch({
            base: DEBIAN_INDEX,
            base + "20251117-2299/SHA512SUMS": f"{D512}  {name}\n",
        }))
        self.assertEqual(resolved.version, "20251117-2299")
        self.assertEqual(resolved.image_url, base + "20251117-2299/" + name)
        self.assertEqual(resolved.digest, D512)
        self.assertEqual(resolved.signature, "unsigned")
        self.assertEqual(resolved.cache_filename, f"debian-13-{D512[:16]}.qcow2")

    def test_resolve_rocky_bsd_checksum(self):
        base = "https://dl.rockylinux.org/pub/rocky/9/images/x86_64/"
        name = "Rocky-9-GenericCloud-Base-9.10-20260101.0.x86_64.qcow2"
        # Checksum parsing only; signature checks are in SignatureTests.
        image = dict(self.config.image("rocky-9"))
        image["source"] = dict(image["source"], signature={"type": "none", "unsigned_reason": "test"})
        resolved = ci.resolve(image, fake_fetch({
            base: ROCKY_INDEX,
            base + name + ".CHECKSUM": f"SHA256 ({name}) = {D256}\n",
        }))
        self.assertEqual(resolved.digest, D256)
        self.assertEqual(resolved.checksum_algorithm, "sha256")

    def test_fetch_retries_server_errors_but_not_client_errors(self):
        import io
        from urllib import error

        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def opener_for(outcomes):
            def opener(req, timeout):
                outcome = outcomes.pop(0)
                if isinstance(outcome, int):
                    raise error.HTTPError(req.full_url, outcome, "err", {}, None)
                return Response(outcome)
            return opener

        sleeps = []
        data = ci.https_fetch("https://example.invalid/x", opener=opener_for([500, 503, b"ok"]), sleep=sleeps.append)
        self.assertEqual(data, b"ok")
        self.assertEqual(sleeps, [5, 10])
        with self.assertRaisesRegex(ci.ResolveError, "HTTP 404"):
            ci.https_fetch("https://example.invalid/x", opener=opener_for([404]), sleep=sleeps.append)
        with self.assertRaisesRegex(ci.ResolveError, "HTTP 500"):
            ci.https_fetch("https://example.invalid/x", attempts=2, opener=opener_for([500, 500]),
                           sleep=lambda s: None)

    def test_unknown_signature_type_is_refused(self):
        image = dict(self.config.image("debian-13"))
        image["source"] = dict(image["source"], signature={"type": "md5"})
        base = "https://cloud.debian.org/images/cloud/trixie/"
        with self.assertRaises(ci.SignatureError):
            ci.resolve(image, fake_fetch({base: DEBIAN_INDEX, base + "20251117-2299/SHA512SUMS": ""}))


@unittest.skipUnless(shutil.which("gpg") and shutil.which("gpgv"), "gpg and gpgv are needed")
class SignatureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        home = Path(cls.tmp.name) / "gnupg"
        home.mkdir(mode=0o700)
        cls.env = {"GNUPGHOME": str(home), "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}
        subprocess.run(["gpg", "--batch", "--pinentry-mode", "loopback", "--passphrase", "", "--quick-gen-key",
                        "Test Signer <test@example.invalid>", "ed25519", "sign", "1d"], env=cls.env, check=True,
                       capture_output=True)
        listing = subprocess.run(["gpg", "--batch", "--with-colons", "--list-keys"], env=cls.env, check=True,
                                 capture_output=True, text=True).stdout
        cls.fpr = next(line.split(":")[9] for line in listing.splitlines() if line.startswith("fpr:"))
        cls.keyring = Path(cls.tmp.name) / "signer.asc"
        cls.keyring.write_bytes(subprocess.run(["gpg", "--batch", "--armor", "--export", cls.fpr], env=cls.env,
                                               check=True, capture_output=True).stdout)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def sign(self, data: bytes, clear: bool = False) -> bytes:
        args = ["gpg", "--batch", "--pinentry-mode", "loopback", "--passphrase", "",
                "--clearsign" if clear else "--detach-sign"]
        return subprocess.run(args, input=data, env=self.env, check=True, capture_output=True).stdout

    def test_detached_signature_and_wrong_fingerprint(self):
        data = f"{D256}  disk.qcow2\n".encode()
        content, signer = ci.gpgv_verify(data, self.sign(data), self.keyring, [self.fpr])
        self.assertEqual((content, signer), (data, self.fpr))
        with self.assertRaises(ci.SignatureError):
            ci.gpgv_verify(data, self.sign(data), self.keyring, ["0" * 40])
        with self.assertRaises(ci.SignatureError):
            ci.gpgv_verify(data + b"tampered", self.sign(data), self.keyring, [self.fpr])

    def test_clearsigned_returns_signed_content(self):
        data = f"{D256}  disk.qcow2\n".encode()
        content, _ = ci.gpgv_verify(self.sign(data, clear=True), None, self.keyring, [self.fpr])
        self.assertEqual(ci.parse_checksums(content.decode(), "disk.qcow2", "sha256"), D256)

    def rocky(self, pages):
        """Resolve the catalog's rocky-9 entry, signed by the test key."""
        image = dict(Config(ROOT).image("rocky-9"))
        signature = dict(image["source"]["signature"], keyring=self.keyring.name, fingerprints=[self.fpr])
        image["source"] = dict(image["source"], signature=signature)
        return ci.resolve(image, fake_fetch(pages), keys_dir=self.keyring.parent)

    def rocky_pages(self, checksum: bytes, signature: bytes | None):
        base = "https://dl.rockylinux.org/pub/rocky/9/images/x86_64/"
        name = "Rocky-9-GenericCloud-Base-9.10-20260101.0.x86_64.qcow2"
        pages = {base: ROCKY_INDEX, base + name + ".CHECKSUM": checksum}
        if signature is not None:
            pages[base + name + ".CHECKSUM.asc"] = signature
        return name, pages

    def test_resolve_verifies_detached_signature(self):
        name, _ = self.rocky_pages(b"", None)
        checksum = f"SHA256 ({name}) = {D256}\n".encode()
        _, pages = self.rocky_pages(checksum, self.sign(checksum))
        self.assertEqual(self.rocky(pages).digest, D256)

    def test_resolve_refuses_tampered_checksum_file(self):
        name, _ = self.rocky_pages(b"", None)
        signed = f"SHA256 ({name}) = {D256}\n".encode()
        tampered = f"SHA256 ({name}) = {'ef' * 32}\n".encode()
        _, pages = self.rocky_pages(tampered, self.sign(signed))
        with self.assertRaises(ci.SignatureError):
            self.rocky(pages)

    def test_resolve_refuses_tampered_or_foreign_signature(self):
        name, _ = self.rocky_pages(b"", None)
        checksum = f"SHA256 ({name}) = {D256}\n".encode()
        signature = bytearray(self.sign(checksum))
        signature[len(signature) // 2] ^= 0x01
        _, pages = self.rocky_pages(checksum, bytes(signature))
        with self.assertRaises(ci.SignatureError):
            self.rocky(pages)
        # A valid signature from a key that is not listed is refused as well.
        image = dict(Config(ROOT).image("rocky-9"))
        image["source"] = dict(image["source"], signature=dict(
            image["source"]["signature"], keyring=self.keyring.name, fingerprints=["0" * 40]))
        _, pages = self.rocky_pages(checksum, self.sign(checksum))
        with self.assertRaises(ci.SignatureError):
            ci.resolve(image, fake_fetch(pages), keys_dir=self.keyring.parent)


@unittest.skipUnless(shutil.which("gpg"), "gpg is needed")
class PinnedKeyTests(unittest.TestCase):
    def test_catalog_keyrings_hold_their_listed_fingerprints(self):
        config = Config(ROOT)
        keys_dir = ROOT / "metadata/virtual-machines/images/keys"
        checked = 0
        with tempfile.TemporaryDirectory() as home:
            env = {"GNUPGHOME": home, "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}
            for image in config.catalog["images"]:
                signature = (image.get("source") or {}).get("signature") or {}
                # Disabled images may still wait for their key (ubuntu-24.04).
                if not image.get("enabled") or signature.get("type") not in ("gpg-detached", "gpg-clearsigned"):
                    continue
                listing = subprocess.run(["gpg", "--batch", "--with-colons", "--show-keys",
                                          str(keys_dir / signature["keyring"])],
                                         env=env, check=True, capture_output=True, text=True).stdout
                present = {line.split(":")[9] for line in listing.splitlines() if line.startswith("fpr:")}
                for fpr in signature["fingerprints"]:
                    self.assertIn(fpr.replace(" ", "").upper(), present, image["id"])
                checked += 1
        self.assertGreater(checked, 0)


class NamingTests(unittest.TestCase):
    def test_names_and_tags(self):
        image = {"id": "rocky-9", "release": "9"}
        built = dt.date(2026, 12, 8)
        self.assertEqual(ci.template_name("rocky-9", built, D256), "tmpl-rocky-9-20261208-cdcdcdcd")
        tags = ci.template_tags(image, "9.6-20250531.0", D256, built, "candidate")
        self.assertEqual(tags, sorted(["template", "img-rocky-9", "rel-9", "ver-9.6-20250531.0", "built-20261208",
                                       f"sha-{D256[:12]}", "candidate"]))
        parsed = ci.parse_tags(ci.tags_value(tags))
        self.assertEqual(ci.lifecycle_of(parsed), "candidate")
        self.assertEqual(ci.tag_value(parsed, "sha"), D256[:12])
        self.assertIsNone(ci.lifecycle_of(parsed | {"current"}))
        with self.assertRaises(ValueError):
            ci.template_tags(image, "1", D256, built, "golden")
        # A template with its login baked in says so; older ones have no such tag.
        baked = ci.parse_tags(ci.tags_value(ci.template_tags(image, "1", D256, built, "candidate", login="deploy")))
        self.assertEqual(ci.tag_value(baked, "login"), "deploy")
        self.assertIsNone(ci.tag_value(parsed, "login"))

    def test_allocation(self):
        self.assertEqual(ci.allocate_vmid(range(9100, 9103), {9100, 9101}), 9102)
        with self.assertRaises(RuntimeError):
            ci.allocate_vmid(range(9100, 9101), {9100})
        block = type("B", (), {"start": 9100, "end": 9199, "__contains__": lambda s, v: 9100 <= v <= 9199})()
        test_block = type("B", (), {"start": 8100, "end": 8199})()
        self.assertEqual(ci.image_vmids(block, 2), list(range(9120, 9130)))
        ids = ci.image_vmids(block, 0)
        self.assertEqual(ci.allocate_generation(ids, set(), None), 9100)
        self.assertEqual(ci.allocate_generation(ids, {9100, 9101}, 9101), 9102)
        # Round-robin: after the newest (9109) wrap to the first free slot.
        self.assertEqual(ci.allocate_generation(ids, {9108, 9109}, 9109), 9100)
        self.assertEqual(ci.allocate_generation(ids, {9100, 9103}, 9103), 9104)
        with self.assertRaises(RuntimeError):
            ci.allocate_generation(ids, set(ids), 9105)
        self.assertEqual(ci.test_vmid(9113, block, test_block), 8113)
        with self.assertRaises(RuntimeError):
            ci.test_vmid(9213, block, test_block)
        self.assertEqual(ci.allocate_address(["192.0.2.5/24", "192.0.2.6/24"], {"192.0.2.5"}), "192.0.2.6/24")
        self.assertEqual(ci.ipconfig_ip("ip=192.0.2.5/24,gw=192.0.2.1"), "192.0.2.5")
        self.assertIsNone(ci.ipconfig_ip("ip=dhcp"))


if __name__ == "__main__":
    unittest.main()
