# Vendor signing keys

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2026-12-24

Public keys used to verify vendor checksum files before a template build trusts their digests. The image catalog ([`../cloud-images.yaml`](../cloud-images.yaml)) names the keyring file and the full fingerprints accepted for each image (`signature.keyring`, `signature.fingerprints`).

Adding or rotating a key is a reviewed change:

1. Obtain the key from the vendor's documented source.
2. Verify its full fingerprint out of band against at least one independent published source.
3. Commit the armored public key here and its fingerprint in the catalog, citing both sources in the commit message.

A signature that does not verify, or that was made by a key whose fingerprint is not listed, stops the build.

| Keyring | Image | Fingerprint | Verified |
|---|---|---|---|
| `rocky-9-release.asc` | `rocky-9` | `21CB 256A E16F C54C 6E65 2949 702D 426D 350D 275D` (Rocky Enterprise Software Foundation - Release key 2022) | 2026-12-08: key from dl.rockylinux.org/pub/rocky/RPM-GPG-KEY-Rocky-9; same fingerprint from keyserver.ubuntu.com and listed on rockylinux.org/resources/gpg-key-info |
| `ubuntu-cloud-image.asc` | `ubuntu-24.04`, `ubuntu-26.04` | `D2EB 4462 6FDD C30B 513D 5BB7 1A5D 6C4C 7DB8 7C81` (UEC Image Automatic Signing Key) | 2026-12-09: issuer of `noble/release-20261017/SHA256SUMS.gpg` on cloud-images.ubuntu.com; the same key material from keyserver.ubuntu.com and keys.openpgp.org. 2026-12-24: the same key signs `resolute/release-20261212/SHA256SUMS.gpg` (26.04) |

The sandbox's test firewall image ([`../opnsense-image.yaml`](../opnsense-image.yaml), `public_key`) is signed with an RSA key without a fingerprint. Its key file is pinned whole, and the image's signature is checked with it on the sandbox host.

| Public key | Image | SHA-256 of the file | Verified |
|---|---|---|---|
| `opnsense-26.7.pub` | OPNsense 26.7 nano (RSA 4096) | `9f3b76ffef38fb6405595038b324b61043c9a2c375ae5c151d628508e9a845ce` | 2026-12-24: from pkg.opnsense.org/releases/26.7/; the same lines in community/26.7/26.7 of github.com/opnsense/changelog (compared by reading, not byte for byte) |
