#!/usr/bin/env python3
"""What the toolbox's certificate store holds: names and dates, never a key (grumpyLab-core#262).

make certificates-store runs it in the toolbox with CERTIFICATES_STORE
(docs/specifications/toolbox-structure-specification.md#first-case-the-certificate-store). It reads only each
certificate's cert.pem under <store>/<environment>/live/, and lists a killed run's
credentials.* folders by name only.
"""

from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

ENVIRONMENTS = ("staging", "production")


def describe(store: Path, now: dt.datetime | None = None) -> list[str]:
    from cryptography import x509

    now = now or dt.datetime.now(dt.timezone.utc)
    if not store.is_dir():
        return [f"{store}: no store yet"]
    lines = [f"store: {store}"]
    for environment in ENVIRONMENTS:
        live = store / environment / "live"
        if not live.is_dir():
            lines.append(f"{environment}: none")
            continue
        names = sorted(path.name for path in live.iterdir() if (path / "cert.pem").is_file())
        lines.append(f"{environment}: {len(names)} certificate(s)")
        for name in names:
            certificate = x509.load_pem_x509_certificate((live / name / "cert.pem").read_bytes())
            try:
                dns = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
                subjects = dns.get_values_for_type(x509.DNSName)
            except x509.ExtensionNotFound:
                subjects = []
            ends = certificate.not_valid_after_utc
            left = (ends - now).days
            lines.append(f"  {name}: {', '.join(subjects) or '-'}; until {ends:%Y-%m-%d}, {left} days left")
    left_over = sorted(path.name for path in store.glob("credentials.*"))
    if left_over:
        lines.append(f"left by a killed run (the next run removes them): {', '.join(left_over)}")
    return lines


def main(argv: list[str]) -> int:
    if len(argv) != 1 or not argv[0]:
        print("usage: certificates_store.py <store>", file=sys.stderr)
        return 2
    print("\n".join(describe(Path(argv[0]))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
